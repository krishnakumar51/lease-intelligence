"""LLM access behind one small interface.

Works with any OpenAI-compatible endpoint (Groq, Gemini's compat endpoint, Ollama).

Reliability rules (see docs/ASYNC_AND_TIMEOUTS.md):
  * every call has a hard wall-clock deadline (`asyncio.timeout`), because an HTTP read
    timeout alone does not stop a connection that trickles bytes forever;
  * retries only for transient failures (timeout, 429, 5xx), with backoff + jitter;
  * a concurrency semaphore and a request-rate limiter protect free-tier quotas;
  * an optional dollar budget and an optional cap on total calls guard spending, a different job
    from timeouts. The budget is checked before every attempt (see `_Spend`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import httpx

from leaseintel.util.concurrency import RateLimiter

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
MAX_RETRY_DELAY_S = 30.0  # whatever the server or the backoff asks for
CHARS_PER_TOKEN = 4  # a rough estimate, used before a call and where usage is not reported


class LLMError(RuntimeError):
    """Non-recoverable LLM failure."""


class LLMTimeout(LLMError):
    """The call (after retries) did not finish in time."""


class LLMBudgetExceeded(LLMError):
    """The dollar budget would be exceeded, or the cap on total calls was reached."""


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


def retry_after_seconds(header: str | None, *, now: datetime | None = None) -> float | None:
    """A `Retry-After` header (seconds or an HTTP date) as a delay from 0 to the maximum.

    None if there is no header or it cannot be read, so that the usual backoff applies.
    """
    if not header:
        return None
    try:
        seconds = float(header)
    except ValueError:
        try:
            when = parsedate_to_datetime(header)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:  # "-0000" parses without a zone; HTTP dates are in GMT
            when = when.replace(tzinfo=UTC)
        seconds = (when - (now or datetime.now(UTC))).total_seconds()
    if math.isnan(seconds):
        return None
    return min(MAX_RETRY_DELAY_S, max(0.0, seconds))


def estimate_tokens(chars: int) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


def _token_count(usage: Any, key: str) -> int | None:
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if type(value) is int and value >= 0 else None


class _Spend:
    """Dollars used by one client, which is one per process (see bootstrap).

    Before an attempt, its estimated input cost is checked and reserved, so that calls running at
    the same time cannot all spend the same remainder. When the attempt ends, the reservation is
    replaced by its cost. Nothing awaits between a check and its reservation.
    """

    def __init__(
        self, budget: float | None, price_in: float | None, price_out: float | None
    ) -> None:
        for name, value in (("budget", budget), ("input", price_in), ("output", price_out)):
            if value is not None and not (math.isfinite(value) and value >= 0):
                raise ValueError(f"the LLM {name} price or budget must be 0 or more, not {value}")
        if budget is not None and (price_in is None or price_out is None):
            # without prices every call would cost 0 and the budget would never be reached
            raise ValueError(
                "LLM_MAX_BUDGET_USD needs LLM_PRICE_IN_PER_MTOK and LLM_PRICE_OUT_PER_MTOK"
            )
        self.budget = budget
        self.priced = price_in is not None and price_out is not None
        self._price_in = price_in or 0.0
        self._price_out = price_out or 0.0
        self.total = 0.0
        self._reserved = 0.0

    def cost(self, tokens_in: int, tokens_out: int) -> float:
        return (tokens_in * self._price_in + tokens_out * self._price_out) / 1_000_000

    def reserve(self, estimate: float) -> None:
        committed = self.total + self._reserved
        if self.budget is not None and committed + estimate > self.budget:
            raise LLMBudgetExceeded(
                f"budget of ${self.budget:.6f} would be exceeded: spent ${self.total:.6f}, "
                f"in flight ${self._reserved:.6f}, next call at least ${estimate:.6f}"
            )
        self._reserved += estimate

    def release(self, estimate: float) -> None:
        """For an attempt that was never sent."""
        self._reserved = max(0.0, self._reserved - estimate)

    def settle(self, estimate: float, *, input_chars: int, usage: Any, reply: str) -> None:
        """Charge a sent attempt: reported tokens, and for each missing figure its estimate."""
        self.release(estimate)
        reported_in = _token_count(usage, "prompt_tokens")
        reported_out = _token_count(usage, "completion_tokens")
        cost = self.cost(
            estimate_tokens(input_chars) if reported_in is None else reported_in,
            estimate_tokens(len(reply)) if reported_out is None else reported_out,
        )
        self.total += cost
        if not self.priced:
            return
        basis = (
            "reported usage"
            if reported_in is not None and reported_out is not None
            else "estimated, wholly or partly"
        )
        limit = "" if self.budget is None else f" of ${self.budget:.6f}"
        log.info("LLM spend: +$%.6f (%s); total $%.6f%s", cost, basis, self.total, limit)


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
        max_budget_usd: float | None = None,
        price_in_per_mtok: float | None = None,
        price_out_per_mtok: float | None = None,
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
        self._spend = _Spend(max_budget_usd, price_in_per_mtok, price_out_per_mtok)
        self._http = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=10.0))
        self._sleep = sleep

    @property
    def calls_made(self) -> int:
        """HTTP requests sent so far, retries included."""
        return self._calls

    @property
    def spent_usd(self) -> float:
        """Cost of the attempts that have ended; 0 unless both prices are set."""
        return self._spend.total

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
        input_chars = sum(len(m["content"]) for m in messages)
        estimate = self._spend.cost(estimate_tokens(input_chars), 0)
        last: Exception | None = None
        for attempt in range(self._max_retries + 1):
            if self._max_total_calls is not None and self._calls >= self._max_total_calls:
                raise LLMBudgetExceeded(f"call cap of {self._max_total_calls} reached")
            self._spend.reserve(estimate)  # raises before anything is sent
            self._calls += 1
            retry_after: float | None = None
            sent = False
            usage: Any = None
            reply = ""
            try:
                async with self._sem:  # released before any backoff sleep
                    await self._limiter.wait()
                    async with asyncio.timeout(self._timeout_s):
                        sent = True
                        resp = await self._http.post(self._url, json=payload, headers=self._headers)
                usage = _usage_of(resp)  # read first: a rejected reply may still have been billed
                if resp.status_code in RETRYABLE_STATUS:
                    header = resp.headers.get("retry-after")
                    raise _Retry(f"HTTP {resp.status_code}", retry_after_seconds(header))
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise LLMError(f"response has no text content: {type(content).__name__}")
                reply = content
                return content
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
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise LLMError(f"unexpected response shape: {exc}") from exc
            finally:
                # also when cancelled from outside: a request already sent may be billed
                if sent:
                    self._spend.settle(estimate, input_chars=input_chars, usage=usage, reply=reply)
                else:
                    self._spend.release(estimate)
            if attempt < self._max_retries:
                delay = retry_after if retry_after is not None else self._backoff(attempt)
                log.warning("LLM call failed (%s); retry %d in %.1fs", last, attempt + 1, delay)
                await self._sleep(delay)
        assert last is not None
        raise last

    @staticmethod
    def _backoff(attempt: int) -> float:
        return min(MAX_RETRY_DELAY_S, 1.0 * 2**attempt + random.uniform(0, 0.5))


def _usage_of(resp: httpx.Response) -> Any:
    try:
        body = resp.json()
    except ValueError:
        return None
    return body.get("usage") if isinstance(body, dict) else None
