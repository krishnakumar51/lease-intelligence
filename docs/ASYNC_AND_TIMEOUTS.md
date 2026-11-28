# Async, timeouts and bounded concurrency

**Scenario:** 50 LLM calls run concurrently from async code and one hangs. How do you notice and cope?

## Answer in one paragraph

Every call gets its own hard deadline (`asyncio.timeout`) so a hung call is cancelled and fails *alone*;
transient failures are retried a bounded number of times with exponential backoff and jitter; a semaphore
caps how many calls are in flight and a rate limiter protects provider quotas; results come back as values
(success or error per call) so the other 49 are unaffected. A dollar or call cap is a *different* guard: it
limits spend, but it does nothing for a call that never returns.

## Why a read timeout is not enough

`httpx`'s read timeout restarts whenever bytes arrive, so a server that trickles data can keep a request
alive indefinitely. An outer `asyncio.timeout(...)` bounds total wall-clock time. This repo uses both.

## Where it lives

| Concern | Code |
|---|---|
| per-call deadline, retry on timeout / 429 / 5xx, backoff + jitter, honour `Retry-After` | `llm/client.py` |
| concurrency limit + request-per-minute limit | `llm/client.py` (`Semaphore`, `RateLimiter`) |
| run many jobs, each with a deadline, collect failures as values | `util/concurrency.py: run_bounded` |
| overall budget for one user question | `agent/graph.py: LeaseAgent.ask` (`asyncio.timeout`), API deadline |
| spend / quota guard | `LLM_MAX_TOTAL_CALLS` -> `LLMBudgetExceeded` |

## Design rules

1. **Never `await` without a deadline** on anything that crosses a network boundary.
2. **Release the semaphore before sleeping for a retry**, so waiting tasks don't hold slots.
3. **Don't retry non-transient errors** (401, 400): fail fast.
4. **Partial failure is data**: `run_bounded` returns `{key: Outcome}`; the pipeline marks a document
   incomplete rather than caching half an extraction.
5. **Cancellation must propagate**: `CancelledError` is not swallowed (`except Exception`, not bare).
6. **Observability**: log every retry with the reason; count timeouts; alert when the timeout rate rises.
7. **Prefer `TaskGroup` when failures should cancel siblings; use `gather` / `run_bounded` when they must not.**

## Tests that prove it (`tests/test_concurrency_and_llm.py`)

- one hung job times out while four others complete;
- concurrency never exceeds the limit;
- 429 then success is retried; a hung HTTP call raises `LLMTimeout` and does not block;
- a 401 is not retried; the call cap raises `LLMBudgetExceeded`.

## FastAPI notes

- Use `async def` endpoints only when everything inside is non-blocking; run blocking work in a thread
  (`asyncio.to_thread`) or a process pool.
- Create shared clients (`httpx.AsyncClient`, DB driver) once in the app lifespan, not per request, and close
  them on shutdown.
- Put a deadline on the whole request (here `REQUEST_DEADLINE_S`) and return a clear error, not a hang.
- Long work (adding a document) is a background job with a status endpoint, not a held-open request.
