import asyncio

import httpx
import pytest

from leaseintel.llm.client import (
    LLMBudgetExceeded,
    LLMTimeout,
    OpenAICompatClient,
    parse_json_object,
)
from leaseintel.util.concurrency import RateLimiter, run_bounded


async def test_one_hung_job_does_not_block_the_others():
    async def ok(i):
        return i

    async def hang():
        await asyncio.sleep(60)

    jobs = {i: (lambda i=i: ok(i)) for i in range(5)}
    jobs["hung"] = hang
    outcomes = await asyncio.wait_for(run_bounded(jobs, limit=3, timeout_s=0.2), timeout=5)
    assert isinstance(outcomes["hung"].error, TimeoutError)
    assert [outcomes[i].value for i in range(5)] == [0, 1, 2, 3, 4]


async def test_concurrency_limit_is_respected():
    running = peak = 0

    async def job():
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1

    await run_bounded({i: job for i in range(20)}, limit=4, timeout_s=5)
    assert peak <= 4


async def test_rate_limiter_spaces_calls():
    limiter = RateLimiter(per_second=50)  # 20 ms apart
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await asyncio.gather(*(limiter.wait() for _ in range(5)))
    assert loop.time() - t0 >= 0.07


def _client(handler, **kw):
    transport = httpx.MockTransport(handler)

    async def no_sleep(_):
        return None

    return OpenAICompatClient(
        base_url="http://llm.test/v1",
        api_key="k",
        model="m",
        requests_per_minute=6000,
        client=httpx.AsyncClient(transport=transport),
        sleep=no_sleep,
        **kw,
    )


def _ok(content='{"a": 1}'):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


async def test_retries_429_then_succeeds():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, headers={"retry-after": "0"}) if len(calls) == 1 else _ok()

    assert await _client(handler).complete_json(system="s", user="u") == {"a": 1}
    assert len(calls) == 2


async def test_hung_call_times_out_and_raises():
    async def handler(request):
        await asyncio.sleep(30)
        return _ok()

    client = _client(handler, timeout_s=0.1, max_retries=1)
    with pytest.raises(LLMTimeout):
        await asyncio.wait_for(client.complete_json(system="s", user="u"), timeout=5)


async def test_non_retryable_4xx_fails_fast():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(401, text="bad key")

    with pytest.raises(Exception, match="401"):
        await _client(handler).complete_json(system="s", user="u")
    assert len(calls) == 1


async def test_total_call_cap_is_a_hard_stop():
    client = _client(lambda r: _ok(), max_total_calls=2)
    await client.complete_json(system="s", user="u")
    await client.complete_json(system="s", user="u")
    with pytest.raises(LLMBudgetExceeded):
        await client.complete_json(system="s", user="u")


def test_json_parsing_tolerates_fences():
    assert parse_json_object('```json\n{"x": 2}\n```') == {"x": 2}
    assert parse_json_object('Sure! {"x": 3} done') == {"x": 3}
