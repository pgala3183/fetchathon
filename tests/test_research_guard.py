"""read_role must never guess a role: blank postings, requirement caps, keyword grounding."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

import llm
import net
from contracts import ColdProofError, PostingRaw, RoleInfo
from scout import research


def raw(text: str, company=None, title=None, url="https://boards.greenhouse.io/acme/jobs/1") -> PostingRaw:
    return PostingRaw(source="text", url=url, company_hint=company, role_title_hint=title, raw_text=text,
                      live=None, fetched_at=datetime(2026, 12, 1, tzinfo=timezone.utc))


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_MODEL_FAST", "m")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    monkeypatch.setattr(net, "BACKOFF", (0.0, 0.0))
    monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(404)))
    yield
    monkeypatch.setattr(llm, "TRANSPORT", None)
    monkeypatch.setattr(net, "TRANSPORT", None)


def fake(monkeypatch, out):
    async def transport(system, user, model, temperature, max_tokens):
        if "numbered search results" in system:
            return json.dumps({"index": None, "summary": ""}), 1, 1
        return json.dumps(out), 1, 1
    monkeypatch.setattr(llm, "TRANSPORT", transport)


TEXT = "Acme (acme.com) is hiring a Backend Engineer. You will use Python, PostgreSQL and Kafka daily."


async def test_blank_posting_never_yields_role(monkeypatch):
    fake(monkeypatch, {"company": "", "role_title": "", "domain_guess": "", "requirements": []})
    for text in ("", "   \n\t "):
        with pytest.raises(ColdProofError) as exc:
            await research.read_role(raw(text))
        assert exc.value.code in ("POSTING_NOT_FOUND", "NO_DOMAIN")


async def test_twelve_requirements_capped_at_eight(monkeypatch):
    reqs = [{"text": f"Requirement {i} with Python", "keywords": ["python"]} for i in range(12)]
    fake(monkeypatch, {"company": "Acme", "role_title": "Backend Engineer", "domain_guess": "acme.com",
                       "requirements": reqs})
    role = await research.read_role(raw(TEXT))
    assert isinstance(role, RoleInfo) and 1 <= len(role.requirements) <= 8


async def test_zero_requirements_is_error(monkeypatch):
    fake(monkeypatch, {"company": "Acme", "role_title": "Backend Engineer", "domain_guess": "acme.com",
                       "requirements": []})
    with pytest.raises(ColdProofError):
        await research.read_role(raw(TEXT))


async def test_keyword_not_in_posting_is_dropped(monkeypatch):
    fake(monkeypatch, {"company": "Acme", "role_title": "Backend Engineer", "domain_guess": "acme.com",
                       "requirements": [{"text": "Build data services", "keywords": ["python", "kubernetes"]}]})
    role = await research.read_role(raw(TEXT))
    kws = [k for r in role.requirements for k in r.keywords]
    assert "python" in kws
    assert "kubernetes" not in kws
