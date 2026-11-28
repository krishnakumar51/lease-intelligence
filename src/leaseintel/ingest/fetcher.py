"""Polite EDGAR downloader: required User-Agent, rate limit, retries, hard deadline."""

from __future__ import annotations

import asyncio
import logging

import httpx

from leaseintel.util.concurrency import RateLimiter

log = logging.getLogger(__name__)


class FetchError(RuntimeError):
    pass


class ConfigError(RuntimeError):
    pass


class EdgarFetcher:
    def __init__(
        self,
        *,
        user_agent: str,
        max_rps: float = 5.0,
        timeout_s: float = 30.0,
        max_retries: int = 3,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        # SEC blocks anonymous clients. Fail early with an actionable message.
        if "@" not in user_agent:
            raise ConfigError(
                "SEC_USER_AGENT must include a contact email, e.g. 'Your Name you@example.com'. "
                "Set it in .env (see .env.example)."
            )
        self._timeout_s = timeout_s
        self._max_retries = max_retries
        self._limiter = RateLimiter(max_rps)
        self._http = client or httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            follow_redirects=True,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch(self, url: str) -> bytes:
        last: Exception | None = None
        for attempt in range(self._max_retries + 1):
            await self._limiter.wait()
            try:
                async with asyncio.timeout(self._timeout_s):
                    resp = await self._http.get(url)
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise FetchError(f"HTTP {resp.status_code}")
                resp.raise_for_status()
                return resp.content
            except (TimeoutError, httpx.TransportError, FetchError) as exc:
                last = exc
                log.warning("fetch %s failed (%s), attempt %d", url, exc, attempt + 1)
                await asyncio.sleep(min(10.0, 1.5**attempt))
            except httpx.HTTPStatusError as exc:
                raise FetchError(f"{url}: HTTP {exc.response.status_code}") from exc
        raise FetchError(f"{url}: giving up after retries ({last})")
