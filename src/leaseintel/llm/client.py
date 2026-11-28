"""LLM access behind one small interface.

Works with any OpenAI-compatible endpoint (Groq, Gemini's compat endpoint, Ollama).

Reliability rules (see docs/ASYNC_AND_TIMEOUTS.md):
  * every call has a hard wall-clock deadline (`asyncio.timeout`), because an HTTP read
    timeout alone does not stop a connection that trickles bytes forever;
  * retries only for transient failures (timeout, 429, 5xx), with backoff + jitter;
  * a concurrency semaphore and a request-rate limiter protect free-tier quotas;
  * an optional hard cap on total calls is the spend guard, a different job from timeouts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import httpx

from leaseintel.util.concurrency import RateLimiter

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    """Non-recoverable LLM failure."""


class LLMTimeout(LLMError):
    """The call (after retries) did not finish in time."""


class LLMBudgetExceeded(LLMError):
    """The configured hard cap on total calls was reached."""


class LLM(Protocol):
    async def complete_json(self, *, system: str, user: str) -> dict[str, Any]: ...


def parse_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from model output, tolerating code fences and chatter."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise LLMError(f"model did not return a JSON object: {text[:200]!r}")
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"invalid JSON from model: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LLMError("model returned JSON that is not an object")
    return parsed


class _Retry(Exception):
    def __init__(self, reason: str, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


class OpenAICompatClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 60.0,
        max_retries: int = 3,
        max_concurrency: int = 4,
        requests_per_minute: int = 20,
        max_total_calls: int | None = None,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._model = model
        self._timeout_s = timeout_s
        self._max_retries = max_retries
        self._sem = asyncio.Semaphore(max_concurrency)
        self._limiter = RateLimiter(max(requests_per_minute, 1) / 60.0)
        self._max_total_calls = max_total_calls
        self._calls = 0
        self._http = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=10.0))
        self._sleep = sleep

    @property
    def calls_made(self) -> int:
        """HTTP requests sent so far, retries included."""
        return self._calls

    async def aclose(self) -> None:
        await self._http.aclose()

    async def complete_json(self, *, system: str, user: str) -> dict[str, Any]:
        content = await self._chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}]
        )
        return parse_json_object(content)

    async def _chat(self, messages: list[dict[str, str]]) -> str:
        payload = {
            "model": self._model,
            "messages": messages,
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        last: Exception | None = None
        for attempt in range(self._max_retries + 1):
            if self._max_total_calls is not None and self._calls >= self._max_total_calls:
                raise LLMBudgetExceeded(f"call cap of {self._max_total_calls} reached")
            self._calls += 1
            retry_after: float | None = None
            try:
                async with self._sem:  # released before any backoff sleep
                    await self._limiter.wait()
                    async with asyncio.timeout(self._timeout_s):
                        resp = await self._http.post(self._url, json=payload, headers=self._headers)
                if resp.status_code in RETRYABLE_STATUS:
                    ra = resp.headers.get("retry-after")
                    raise _Retry(f"HTTP {resp.status_code}", float(ra) if ra else None)
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"]
            except TimeoutError as exc:
                last = LLMTimeout(f"no response within {self._timeout_s}s")
                last.__cause__ = exc
            except _Retry as exc:
                last, retry_after = LLMError(str(exc)), exc.retry_after
            except httpx.TransportError as exc:
                last = LLMError(f"transport error: {exc}")
            except httpx.HTTPStatusError as exc:
                raise LLMError(
                    f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"
                ) from exc
            except (KeyError, IndexError, ValueError) as exc:
                raise LLMError(f"unexpected response shape: {exc}") from exc
            if attempt < self._max_retries:
                delay = retry_after if retry_after is not None else self._backoff(attempt)
                log.warning("LLM call failed (%s); retry %d in %.1fs", last, attempt + 1, delay)
                await self._sleep(delay)
        assert last is not None
        raise last

    @staticmethod
    def _backoff(attempt: int) -> float:
        return min(30.0, 1.0 * 2**attempt) + random.uniform(0, 0.5)
