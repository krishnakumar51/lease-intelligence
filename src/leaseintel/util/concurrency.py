"""Bounded, timeout-safe concurrency primitives.

The rule these enforce: *no single slow or hung call may block the rest*.
Every job gets its own deadline; failures are returned as values, not raised.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Generic, TypeVar

K = TypeVar("K")
T = TypeVar("T")


@dataclass(frozen=True)
class Outcome(Generic[T]):
    value: T | None = None
    error: BaseException | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


async def run_bounded(
    jobs: Mapping[K, Callable[[], Awaitable[T]]],
    *,
    limit: int,
    timeout_s: float,
) -> dict[K, Outcome[T]]:
    """Run jobs concurrently with at most `limit` in flight and `timeout_s` per job.

    A job that hangs is cancelled when its deadline passes and reported as a
    TimeoutError outcome. Other jobs are unaffected. Cancellation of the whole
    batch (CancelledError) still propagates normally.
    """
    sem = asyncio.Semaphore(limit)

    async def one(key: K, factory: Callable[[], Awaitable[T]]) -> tuple[K, Outcome[T]]:
        async with sem:
            try:
                async with asyncio.timeout(timeout_s):
                    return key, Outcome(value=await factory())
            except Exception as exc:  # noqa: BLE001 - failures are returned, not raised
                return key, Outcome(error=exc)

    pairs = await asyncio.gather(*(one(k, f) for k, f in jobs.items()))
    return dict(pairs)


class RateLimiter:
    """Spaces calls at least 1/rate seconds apart (async, shared across tasks)."""

    def __init__(self, per_second: float) -> None:
        if per_second <= 0:
            raise ValueError("per_second must be > 0")
        self._interval = 1.0 / per_second
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def wait(self) -> None:
        loop = asyncio.get_running_loop()
        async with self._lock:
            now = loop.time()
            start = max(now, self._next)
            self._next = start + self._interval
            delay = start - now
        if delay > 0:
            await asyncio.sleep(delay)


class SlidingWindowLimiter:
    """At most `limit` events per `window_s` for each key. In memory and per process; 0 = off."""

    def __init__(
        self,
        limit: int,
        *,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 10_000,
    ) -> None:
        self._limit = limit
        self._window = window_s
        self._clock = clock
        self._max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}

    def __len__(self) -> int:
        return len(self._hits)

    def retry_after(self, key: str) -> float | None:
        """Record an event and return None, or return the seconds to wait if it is refused."""
        if self._limit <= 0:
            return None
        now = self._clock()
        hits = self._hits.pop(key, deque())
        while hits and now - hits[0] >= self._window:
            hits.popleft()
        wait = None
        if len(hits) >= self._limit:
            wait = hits[0] + self._window - now
        else:
            hits.append(now)
        self._hits[key] = hits  # re-inserted last, so the first keys are the least recently seen
        while len(self._hits) > self._max_keys:
            del self._hits[next(iter(self._hits))]
        return wait
