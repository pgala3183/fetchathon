from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import httpx
import pytest

import net
from contracts import ColdProofError
from finder import provenance
from scout import ats

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))["response"]


@pytest.fixture
def mock_http(monkeypatch):
    """Route every net.client() call through a handler; returns the list of requested URLs."""
    seen: list[httpx.Request] = []

    def install(handler: Callable[[httpx.Request], httpx.Response]) -> list[httpx.Request]:
        def wrapped(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)
        monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(wrapped))
        monkeypatch.setattr(net, "BACKOFF", (0.0, 0.0))
        return seen
    return install


# ---------- URL parsing ----------
@pytest.mark.parametrize("url,expected", [
    ("https://boards.greenhouse.io/acme/jobs/4012345", ("greenhouse", "acme", "4012345", False)),
    ("https://job-boards.greenhouse.io/acme/jobs/4012345?utm=x", ("greenhouse", "acme", "4012345", False)),
    ("https://boards.greenhouse.io/embed/job_app?for=acme&token=4012345", ("greenhouse", "acme", "4012345", False)),
    ("https://careers.acme.com/positions/4012345?gh_jid=4012345", ("greenhouse", "acme", "4012345", True)),
    ("https://jobs.lever.co/acme/5ac21346-8e0c-4494-8e7a-3eb92ff77902/apply", ("lever", "acme", "5ac21346-8e0c-4494-8e7a-3eb92ff77902", False)),
    ("https://jobs.ashbyhq.com/acme/1f5d0c2e-0000-4000-8000-000000000001", ("ashby", "acme", "1f5d0c2e-0000-4000-8000-000000000001", False)),
])
def test_parse_ats_url(url, expected):
    ref = ats.parse_ats_url(url)
    assert (ref.provider, ref.board, ref.job_id, ref.guessed) == expected


def test_parse_unknown_url():
    assert ats.parse_ats_url("https://acme.com/careers/backend") is None


def test_html_to_text_unescapes_greenhouse_content():
    text = ats.html_to_text(_fixture("ats_greenhouse_job.json")["content"])
    assert "<" not in text and "&lt;" not in text
    assert "- Build services in Python and PostgreSQL" in text
    assert "jobs@acme.com" in text


def test_role_text_parsing_and_matching():
    assert ats.parse_role_text("Backend Engineer at Acme") == ("Backend Engineer", "Acme")
    assert ats.parse_role_text("Sr. Backend Engineer @ Acme Corp") == ("Sr. Backend Engineer", "Acme Corp")
    assert ats.board_slugs("Acme Corp") == ["acmecorp", "acme-corp"]
    assert ats.title_score("Backend Engineer", "Senior Backend Engineer, Payments")[0] == 1.0
    assert ats.title_score("Backend Engineer", "Frontend Engineer")[0] == 0.5
    assert ats.title_score("Sr SWE", "Senior Software Engineer")[0] == 1.0


# ---------- providers (recorded-shape fixtures) ----------
async def test_greenhouse(mock_http):
    seen = mock_http(lambda r: httpx.Response(200, json=_fixture("ats_greenhouse_job.json")))
    url = "https://boards.greenhouse.io/acme/jobs/4012345"
    p = await ats.fetch_posting(url, None)
    assert str(seen[0].url) == "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4012345?questions=true"
    assert (p.source, p.live, p.company_hint, p.role_title_hint) == ("greenhouse", True, "Acme",
                                                                       "Backend Engineer, Data Platform")
    assert "Location: San Francisco, CA" in p.raw_text and "Kafka" in p.raw_text
    assert provenance.page_contains("jobs@acme.com") == [url]


async def test_lever(mock_http):
    seen = mock_http(lambda r: httpx.Response(200, json=_fixture("ats_lever_posting.json")))
    p = await ats.fetch_posting("https://jobs.lever.co/acme/5ac21346-8e0c-4494-8e7a-3eb92ff77902", None)
    assert seen[0].url.host == "api.lever.co"
    assert (p.source, p.live, p.company_hint) == ("lever", True, "Acme")
    assert "- Own a Kafka-based ingestion pipeline" in p.raw_text and "Benefits" in p.raw_text


async def test_ashby(mock_http):
    mock_http(lambda r: httpx.Response(200, json=_fixture("ats_ashby_board.json")))
    p = await ats.fetch_posting("https://jobs.ashbyhq.com/acme/1f5d0c2e-0000-4000-8000-000000000001", None)
    assert (p.source, p.live, p.role_title_hint) == ("ashby", True, "Backend Engineer, Data Platform")
    assert "Team: Engineering / Data Platform" in p.raw_text


async def test_ashby_job_missing_from_board_is_closed(mock_http):
    mock_http(lambda r: httpx.Response(200, json=_fixture("ats_ashby_board.json")))
    with pytest.raises(ColdProofError) as exc:
        await ats.fetch_posting("https://jobs.ashbyhq.com/acme/00000000-dead-beef-0000-000000000000", None)
    assert exc.value.code == "POSTING_CLOSED"


async def test_404_is_posting_closed(mock_http):
    mock_http(lambda r: httpx.Response(404, json={"status": 404, "error": "Job not found"}))
    with pytest.raises(ColdProofError) as exc:
        await ats.fetch_posting("https://boards.greenhouse.io/acme/jobs/1", None)
    assert exc.value.code == "POSTING_CLOSED"
    assert exc.value.user_message == "This posting isn't live anymore on Greenhouse."


async def test_5xx_retries_then_reports_unreachable(mock_http):
    seen = mock_http(lambda r: httpx.Response(503))
    with pytest.raises(ColdProofError) as exc:
        await ats.fetch_posting("https://boards.greenhouse.io/acme/jobs/1", None)
    assert exc.value.code == "POSTING_NOT_FOUND" and exc.value.retryable
    assert len(seen) == 3                       # first try + 2 retries



async def test_raw_tls_error_retries_then_reports_unreachable(mock_http):
    import ssl

    def handler(request):
        raise ssl.SSLError("bad record mac")            # raw OSError, not wrapped by httpx
    seen = mock_http(handler)
    with pytest.raises(ColdProofError) as exc:
        await ats.fetch_posting("https://boards.greenhouse.io/acme/jobs/1", None)
    assert exc.value.code == "POSTING_NOT_FOUND" and exc.value.retryable
    assert exc.value.user_message == "Couldn't reach Greenhouse right now. Try again in a minute."
    assert len(seen) == 3                               # first try + 2 retries

async def test_guessed_board_miss_falls_back_to_page(mock_http):
    page = "<html><body>" + "<p>Backend Engineer at Acme. Build services in Python.</p>" * 10 + "</body></html>"

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "boards-api.greenhouse.io":
            return httpx.Response(404)
        return httpx.Response(200, text=page, headers={"content-type": "text/html"})
    mock_http(handler)
    p = await ats.fetch_posting("https://careers.acme.com/jobs/77?gh_jid=77", None)
    assert (p.source, p.live) == ("page", None)


async def test_tavily_extract_used_for_unknown_pages(mock_http, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")

    def handler(r: httpx.Request) -> httpx.Response:
        assert r.url.host == "api.tavily.com" and r.headers["Authorization"] == "Bearer test-key"
        return httpx.Response(200, json={"results": [{"url": "https://acme.com/careers/backend",
                                                      "raw_content": "Backend Engineer. Contact talent@acme.com"}]})
    mock_http(handler)
    p = await ats.fetch_posting("https://acme.com/careers/backend", None)
    assert (p.source, p.live) == ("page", None) and "talent@acme.com" in p.raw_text
    assert provenance.page_contains("talent@acme.com") == ["https://acme.com/careers/backend"]


async def test_role_text_finds_posting_on_a_board(mock_http):
    board = _fixture("ats_ashby_board.json")

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.host == "api.ashbyhq.com" and r.url.path.endswith("/acme"):
            return httpx.Response(200, json=board)
        return httpx.Response(404)
    mock_http(handler)
    p = await ats.fetch_posting(None, "Backend Engineer at Acme")
    assert p.source == "ashby" and p.role_title_hint == "Backend Engineer, Data Platform"


async def test_role_text_with_nothing_found_is_text(mock_http):
    mock_http(lambda r: httpx.Response(404))
    p = await ats.fetch_posting(None, "Backend Engineer at Nowhere Inc")
    assert (p.source, p.live, p.url, p.company_hint) == ("text", None, None, "Nowhere Inc")


async def test_linkedin_is_never_opened(mock_http):
    seen = mock_http(lambda r: httpx.Response(200))
    with pytest.raises(ColdProofError):
        await ats.fetch_posting("https://www.linkedin.com/jobs/view/123", None)
    assert seen == []


async def test_nothing_given():
    with pytest.raises(ColdProofError) as exc:
        await ats.fetch_posting(None, "  ")
    assert exc.value.code == "POSTING_NOT_FOUND"
