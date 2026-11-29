import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import httpx
import pytest

from leaseintel.bootstrap import build_container
from leaseintel.config import Settings
from leaseintel.llm.client import (
    LLMBudgetExceeded,
    LLMError,
    LLMTimeout,
    OpenAICompatClient,
    parse_json_object,
    retry_after_seconds,
)
from leaseintel.util.concurrency import RateLimiter, run_bounded


async def test_one_hung_job_does_not_block_the_others():
    async def ok(i):
        return i

    async def hang():
        await asyncio.sleep(60)

    jobs: dict[int | str, Callable[[], Awaitable[int | None]]] = {
        i: (lambda i=i: ok(i)) for i in range(5)
    }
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


# --- the dollar budget ----------------------------------------------------------------------------
# $1 per input token and $2 per output token. SYSTEM + USER is 80 characters, so the estimate before
# every attempt is 20 tokens = $20. The reply '{"a": 1}' is 8 characters = 2 tokens = $4.

SYSTEM, USER = "s" * 40, "u" * 40
PRICES: dict = {"price_in_per_mtok": 1_000_000.0, "price_out_per_mtok": 2_000_000.0}


def _priced(handler, budget, **kw):
    return _client(handler, max_budget_usd=budget, **PRICES, **kw)


def _used(prompt=10, completion=5):
    body = {
        "choices": [{"message": {"content": '{"a": 1}'}}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion},
    }
    return httpx.Response(200, json=body)


def _recording(*replies):
    """A handler that gives the replies in turn (the last one repeats), and the requests it saw."""
    seen = []

    def handler(request):
        seen.append(request)
        reply = replies[min(len(seen), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply

    return handler, seen


async def _ask(client):
    return await asyncio.wait_for(client.complete_json(system=SYSTEM, user=USER), timeout=5)


async def test_reported_usage_is_priced_into_a_running_total():
    handler, _ = _recording(_used(10, 5))
    client = _priced(handler, 1000)
    await _ask(client)
    assert client.spent_usd == pytest.approx(20)  # 10 in at $1 and 5 out at $2
    await _ask(client)
    assert client.spent_usd == pytest.approx(40)


async def test_budget_reached_stops_the_call_before_it_is_sent():
    handler, seen = _recording(_used(10, 5))
    client = _priced(handler, 45)
    await _ask(client)  # 0 + 20 <= 45
    await _ask(client)  # 20 + 20 <= 45
    with pytest.raises(LLMBudgetExceeded, match="would be exceeded"):
        await _ask(client)  # 40 + 20 > 45
    assert len(seen) == 2 and client.calls_made == 2
    assert client.spent_usd == pytest.approx(40)


@pytest.mark.parametrize("budget, sent", [(20, 1), (19.999, 0), (0, 0)])
async def test_a_call_may_reach_the_budget_but_not_pass_it(budget, sent):
    handler, seen = _recording(_used())
    client = _priced(handler, budget)
    if sent:
        await _ask(client)
    else:
        with pytest.raises(LLMBudgetExceeded):
            await _ask(client)
    assert len(seen) == sent and client.calls_made == sent


@pytest.mark.parametrize(
    "usage, cost",
    [
        (None, 24),  # estimated: 20 in, and 2 out from the reply
        ({}, 24),
        ({"prompt_tokens": 7}, 11),  # 7 reported in, 2 estimated out
        ({"completion_tokens": 3}, 26),  # 20 estimated in, 3 reported out
        ({"prompt_tokens": "7", "completion_tokens": -1}, 24),  # unusable figures
        ({"prompt_tokens": True, "completion_tokens": 1.5}, 24),
        ("lots", 24),
    ],
)
async def test_missing_usage_falls_back_to_the_estimate(usage, cost):
    body: dict = {"choices": [{"message": {"content": '{"a": 1}'}}]}
    if usage is not None:
        body["usage"] = usage
    client = _priced(lambda r: httpx.Response(200, json=body), 1000)
    await _ask(client)
    assert client.spent_usd == pytest.approx(cost)


async def test_a_429_retry_counts_both_attempts():
    handler, seen = _recording(httpx.Response(429, headers={"retry-after": "0"}), _used(10, 5))
    client = _priced(handler, 1000)
    assert await _ask(client) == {"a": 1}
    assert len(seen) == 2 and client.calls_made == 2
    assert client.spent_usd == pytest.approx(20 + 20)  # the estimate for the 429, then the usage


async def test_the_budget_can_refuse_a_retry():
    handler, seen = _recording(httpx.Response(429, headers={"retry-after": "0"}), _used())
    client = _priced(handler, 30)  # enough for one attempt only
    with pytest.raises(LLMBudgetExceeded):
        await _ask(client)
    assert len(seen) == 1 and client.spent_usd == pytest.approx(20)


@pytest.mark.parametrize(
    "reply, attempts",
    [
        (httpx.Response(401, text="bad key"), 1),
        (httpx.Response(503), 3),
        (httpx.ConnectError("refused"), 3),
        (httpx.Response(200, text="not json"), 1),
    ],
)
async def test_failed_attempts_count_too(reply, attempts):
    handler, seen = _recording(reply)
    client = _priced(handler, 1000, max_retries=2)
    with pytest.raises(LLMError):
        await _ask(client)
    assert len(seen) == attempts and client.spent_usd == pytest.approx(20 * attempts)


async def _hang(request):
    await asyncio.sleep(30)
    return _used()


async def test_the_timeout_fires_when_the_budget_has_room():
    client = _priced(_hang, 1000, timeout_s=0.05, max_retries=1)
    with pytest.raises(LLMTimeout):
        await _ask(client)
    assert client.spent_usd == pytest.approx(40)  # both attempts that timed out


async def test_the_budget_fires_without_waiting_for_any_timeout():
    client = _priced(_hang, 10, timeout_s=30)  # the estimate alone is $20
    with pytest.raises(LLMBudgetExceeded):
        await asyncio.wait_for(client.complete_json(system=SYSTEM, user=USER), timeout=1)
    assert client.calls_made == 0 and client.spent_usd == 0


async def test_a_timed_out_attempt_can_use_up_the_budget_for_the_retry():
    client = _priced(_hang, 30, timeout_s=0.05, max_retries=3)
    with pytest.raises(LLMBudgetExceeded):
        await _ask(client)
    assert client.calls_made == 1 and client.spent_usd == pytest.approx(20)


async def test_the_timeout_works_with_no_budget_at_all():
    client = _client(_hang, timeout_s=0.05, max_retries=0)
    with pytest.raises(LLMTimeout):
        await _ask(client)
    assert client.spent_usd == 0


async def test_calls_running_together_cannot_spend_the_same_money():
    sent = []

    async def slow(request):
        sent.append(1)
        await asyncio.sleep(0.05)
        return _used(20, 0)

    client = _priced(slow, 50, max_concurrency=4)
    results = await asyncio.gather(*(_ask(client) for _ in range(4)), return_exceptions=True)
    assert len(sent) == 2  # two reservations of $20 fit in $50
    assert sum(isinstance(r, LLMBudgetExceeded) for r in results) == 2
    assert client.spent_usd == pytest.approx(40)


async def test_an_outer_cancellation_charges_only_what_was_sent():
    started = asyncio.Event()

    async def hang(request):
        started.set()
        await asyncio.sleep(30)
        return _used()

    client = _priced(hang, 60, max_concurrency=1, timeout_s=30)
    first = asyncio.create_task(client.complete_json(system=SYSTEM, user=USER))
    await started.wait()
    queued = asyncio.create_task(client.complete_json(system=SYSTEM, user=USER))
    await asyncio.sleep(0.01)  # it holds a reservation but waits for the only slot
    queued.cancel()
    first.cancel()
    await asyncio.gather(first, queued, return_exceptions=True)
    assert client.spent_usd == pytest.approx(20)  # only the request that went out
    client._spend.reserve(40)  # nothing is left reserved: $20 spent + $40 fits in $60


async def test_the_running_total_is_logged_at_info(caplog):
    client = _priced(lambda r: _used(10, 5), 1000)
    with caplog.at_level(logging.INFO, logger="leaseintel.llm.client"):
        await _ask(client)
        await _ask(client)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("LLM spend")]
    assert len(lines) == 2 and all(r.levelno == logging.INFO for r in caplog.records)
    assert "total $40.000000 of $1000.000000" in lines[-1] and "reported usage" in lines[-1]


async def test_the_call_cap_still_stops_calls_under_a_large_budget():
    client = _priced(lambda r: _used(), 1_000_000, max_total_calls=1)
    await _ask(client)
    with pytest.raises(LLMBudgetExceeded, match="call cap"):
        await _ask(client)


@pytest.mark.parametrize(
    "options",
    [
        {"max_budget_usd": 1.0},
        {"max_budget_usd": 1.0, "price_in_per_mtok": 0.1},
        {"max_budget_usd": 1.0, "price_out_per_mtok": 0.1},
        {"max_budget_usd": -1.0, **PRICES},
        {"max_budget_usd": float("nan"), **PRICES},
        {"price_in_per_mtok": float("inf"), "price_out_per_mtok": 1.0},
    ],
)
def test_a_budget_that_could_never_be_reached_is_refused(options):
    with pytest.raises(ValueError):
        _client(lambda r: _used(), **options)


def test_the_settings_reach_the_client(tmp_path):
    settings = Settings(
        data_dir=tmp_path,
        graph_backend="memory",
        llm_api_key="k",
        llm_max_budget_usd=2.5,
        llm_price_in_per_mtok=0.1,
        llm_price_out_per_mtok=0.4,
    )
    llm = build_container(settings).llm
    assert isinstance(llm, OpenAICompatClient)
    assert (llm._spend.budget, llm._spend.cost(1_000_000, 1_000_000)) == (2.5, pytest.approx(0.5))


# --- F02: Retry-After; F03: a reply with no text --------------------------------------------------

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "header, delay",
    [
        ("0", 0),
        ("2.5", 2.5),
        ("3600", 30),
        ("-5", 0),
        ("inf", 30),
        ("Thu, 01 Jan 2026 12:00:10 GMT", 10),
        ("Thu, 01 Jan 2026 13:00:00 GMT", 30),
        ("Thu, 01 Jan 2026 11:00:00 GMT", 0),  # already past
        ("Thu, 01 Jan 2026 12:00:10 -0000", 10),
        (None, None),
        ("", None),
        ("soon", None),
        ("nan", None),
        ("Thu, 99 Foo 2026 99:99:99 GMT", None),
    ],
)
def test_retry_after_is_read_as_seconds_or_a_date_and_capped(header, delay):
    assert retry_after_seconds(header, now=NOW) == delay


@pytest.mark.parametrize(
    "header, lowest, highest",
    [
        ("Fri, 01 Jan 2100 00:00:00 GMT", 30, 30),
        ("3600", 30, 30),
        ("soon", 1, 1.5),  # unreadable: the usual backoff
    ],
)
async def test_a_429_with_any_retry_after_is_retried_within_30_s(header, lowest, highest):
    handler, seen = _recording(httpx.Response(429, headers={"retry-after": header}), _ok())
    waits: list[float] = []

    async def record(seconds):
        waits.append(seconds)

    client = _client(handler)
    client._sleep = record
    assert await client.complete_json(system="s", user="u") == {"a": 1}
    assert len(seen) == 2 and lowest <= waits[0] <= highest


def test_backoff_never_passes_the_cap():
    assert all(OpenAICompatClient._backoff(n) <= 30 for n in range(20))


@pytest.mark.parametrize(
    "body",
    [
        {"choices": [{"message": {"content": None}}]},
        {"choices": [{"message": {"content": [{"type": "text"}]}}]},
        {"choices": None},
        [],
    ],
)
async def test_a_reply_without_text_raises_llm_error(body):
    handler, seen = _recording(httpx.Response(200, json=body))
    with pytest.raises(LLMError):
        await _client(handler).complete_json(system="s", user="u")
    assert len(seen) == 1
