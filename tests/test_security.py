"""Group C: admin token, rate limit, EDGAR redirects, secret masking."""

import argparse
import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from leaseintel import cli
from leaseintel.api.app import create_app
from leaseintel.bootstrap import Container
from leaseintel.config import Settings
from leaseintel.graph.memory_store import MemoryGraphStore
from leaseintel.ingest.fetcher import BlockedURL, EdgarFetcher, FetchError, is_sec_url
from leaseintel.util.concurrency import SlidingWindowLimiter

TOKEN = "test-admin-token"


class _NoPipeline:
    async def sync_graph(self):
        return None


class _Agent:
    async def ask(self, question, as_of=None, question_id="", **_):
        from leaseintel.domain.models import Answer

        return Answer(answer="ok", status="not_found")


def _app(tmp_path, store, **options):
    settings = Settings(
        data_dir=tmp_path,
        graph_backend="memory",
        sec_user_agent="",
        **{"admin_token": "", "ask_rate_limit_per_minute": 30, **options},
    )
    return create_app(
        Container(settings, store, MemoryGraphStore(), None, _NoPipeline(), _Agent())  # type: ignore[arg-type]
    )


# --- POST /documents ------------------------------------------------------------------------------

GOOD = {"url": "https://www.sec.gov/Archives/x.htm"}


def test_adding_documents_is_disabled_without_an_admin_token(tmp_path, store):
    with TestClient(_app(tmp_path, store)) as c:
        for headers in ({}, {"X-Admin-Token": ""}, {"X-Admin-Token": "anything"}):
            r = c.post("/documents", json=GOOD, headers=headers)
            assert r.status_code == 403 and "ADMIN_TOKEN is not set" in r.json()["detail"]


def test_adding_documents_needs_the_right_token(tmp_path, store):
    with TestClient(_app(tmp_path, store, admin_token=TOKEN)) as c:
        for headers in ({}, {"X-Admin-Token": "wrong"}, {"X-Admin-Token": TOKEN + "x"}):
            r = c.post("/documents", json=GOOD, headers=headers)
            assert r.status_code == 401 and TOKEN not in r.text
        # the right token gets past the check, to the next one (no SEC_USER_AGENT here)
        r = c.post("/documents", json=GOOD, headers={"X-Admin-Token": TOKEN})
        assert r.status_code == 503
        # the other routes need no token
        assert c.get("/health").status_code == 200


def test_check_config_never_prints_the_admin_token(monkeypatch, capsys):
    settings = Settings(admin_token="super-secret-admin-value")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    asyncio.run(cli._check_config(argparse.Namespace()))
    out = capsys.readouterr().out
    assert "ADMIN_TOKEN: length=24" in out and "super-secret-admin-value" not in out


# --- /ask rate limit ------------------------------------------------------------------------------


def test_ask_is_limited_per_address(tmp_path, store):
    app = _app(tmp_path, store, ask_rate_limit_per_minute=3)
    question = {"question": "What is the rent?"}
    with TestClient(app, client=("10.0.0.1", 1000)) as first:
        assert [first.post("/ask", json=question).status_code for _ in range(4)] == [
            200,
            200,
            200,
            429,
        ]
        r = first.post("/ask", json=question)
        assert 1 <= int(r.headers["retry-after"]) <= 60 and "try again" in r.json()["detail"]
        # a forged forwarding header does not buy a new allowance
        spoof = first.post("/ask", json=question, headers={"X-Forwarded-For": "10.9.9.9"})
        assert spoof.status_code == 429
        assert first.get("/health").status_code == 200
    with TestClient(app, client=("10.0.0.2", 1000)) as second:
        assert second.post("/ask", json=question).status_code == 200


def test_rate_limit_zero_switches_it_off(tmp_path, store):
    with TestClient(_app(tmp_path, store, ask_rate_limit_per_minute=0)) as c:
        codes = {c.post("/ask", json={"question": "rent?"}).status_code for _ in range(50)}
        assert codes == {200}


def test_sliding_window_frees_slots_as_time_passes_and_bounds_memory():
    now = [0.0]
    limiter = SlidingWindowLimiter(2, window_s=60, clock=lambda: now[0], max_keys=3)
    assert limiter.retry_after("a") is None and limiter.retry_after("a") is None
    assert limiter.retry_after("a") == 60
    now[0] = 59.0
    assert limiter.retry_after("a") == pytest.approx(1.0)  # refused calls are not counted
    now[0] = 60.0
    assert limiter.retry_after("a") is None
    for key in "bcdefgh":
        limiter.retry_after(key)
    assert len(limiter) <= 3


# --- EDGAR redirects ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://www.sec.gov/a.htm", True),
        ("https://sec.gov/a.htm", True),
        ("http://www.sec.gov/a.htm", False),
        ("https://evil.example/a.htm", False),
        ("https://www.sec.gov.evil.example/a", False),
        ("https://evilsec.gov/a", False),
        ("https://www.sec.gov@evil.example/a", False),
        ("https://user@www.sec.gov/a", False),
        ("https://evil.example\\@www.sec.gov/a", False),
        ("not a url", False),
    ],
)
def test_sec_allowlist(url, ok):
    assert is_sec_url(url) is ok


def _fetcher(routes):
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        status, location = routes.get(str(request.url), (200, None))
        headers = {"location": location} if location else {}
        return httpx.Response(
            status, headers=headers, content=b"body of " + request.url.path.encode()
        )

    # even a client that would follow redirects by itself must not do so
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    return EdgarFetcher(user_agent="t t@example.com", max_rps=1000, client=client), seen


START = "https://www.sec.gov/start"


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example/x",
        "http://www.sec.gov/x",
        "https://169.254.169.254/meta",
        "//evil.example/x",
    ],
)
async def test_redirect_off_the_allowlist_is_never_requested(target):
    fetcher, seen = _fetcher({START: (302, target)})
    with pytest.raises(BlockedURL):
        await fetcher.fetch(START)
    assert seen == [START]  # not followed, and not retried


@pytest.mark.parametrize(
    "target", ["https://www.sec.gov/moved", "/moved", "https://data.sec.gov/moved"]
)
async def test_redirect_within_sec_is_followed(target):
    fetcher, seen = _fetcher({START: (301, target)})
    assert await fetcher.fetch(START) == b"body of /moved"
    assert len(seen) == 2


async def test_redirect_loop_stops():
    fetcher, seen = _fetcher({START: (302, START)})
    with pytest.raises(BlockedURL, match="too many redirects"):
        await fetcher.fetch(START)
    assert len(seen) == 6


async def test_first_url_must_be_on_the_allowlist_too():
    fetcher, seen = _fetcher({})
    with pytest.raises(FetchError):
        await fetcher.fetch("https://evil.example/x")  # the CLI path has no other check
    assert seen == []


# --- CORS ---------------------------------------------------------------------------------------

OTHER = "https://other.example"


def _preflight(client, origin):
    return client.options(
        "/ask", headers={"Origin": origin, "Access-Control-Request-Method": "POST"}
    )


def test_cors_default_is_same_origin_only(tmp_path, store):
    assert Settings.model_fields["cors_origins"].default == ""
    with TestClient(_app(tmp_path, store, cors_origins="")) as c:
        assert "access-control-allow-origin" not in _preflight(c, OTHER).headers
        r = c.get("/health", headers={"Origin": OTHER})
        assert r.status_code == 200 and "access-control-allow-origin" not in r.headers


def test_cors_origins_can_be_listed(tmp_path, store):
    app = _app(tmp_path, store, cors_origins="https://ui.example, http://localhost:5173")
    with TestClient(app) as c:
        for allowed in ("https://ui.example", "http://localhost:5173"):
            assert _preflight(c, allowed).headers["access-control-allow-origin"] == allowed
        assert "access-control-allow-origin" not in _preflight(c, OTHER).headers
