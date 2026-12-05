"""Intent parsing: regex first; the LLM fallback can never produce approve / skip / edit."""
from __future__ import annotations

import pytest

import llm
from concierge import intents
from contracts import ColdProofError

JD = ("About the role\nWe're hiring a Backend Engineer. Responsibilities: build services in Python.\n"
      "Requirements: 3 years of experience. To approve 1 candidate you must be signed in. approve 1\n" * 3)

CASES = [
    ("approve 3", "approve", {"item_no": 3}),
    ("  APPROVE #12  ", "approve", {"item_no": 12}),
    ("skip 2", "skip", {"item_no": 2}),
    ("Skip #7", "skip", {"item_no": 7}),
    ("edit 4 make it shorter", "edit", {"item_no": 4, "note": "make it shorter"}),
    ("EDIT #5   more casual tone  ", "edit", {"item_no": 5, "note": "more casual tone"}),
    ("status", "status", {}),
    ("  Status ", "status", {}),
    ("help", "help", {}),
    ("?", "help", {}),
    ("https://boards.greenhouse.io/acme/jobs/123", "new_target", {"url": "https://boards.greenhouse.io/acme/jobs/123"}),
    ("check this out https://jobs.lever.co/acme/abc-123.", "new_target", {"url": "https://jobs.lever.co/acme/abc-123"}),
    ("jobs.ashbyhq.com/acme/uuid-1", "new_target", {"url": "https://jobs.ashbyhq.com/acme/uuid-1"}),
    ("approve 1 https://boards.greenhouse.io/acme/jobs/9", "new_target", {"url": "https://boards.greenhouse.io/acme/jobs/9"}),
    ("my github is octocat", "setup", {"github_user": "octocat"}),
    ("https://github.com/torvalds\nPython, C, Kubernetes", "setup", {"github_user": "torvalds"}),
    ("github.com/some-user-1 Resume: Skills: Python", "setup", {"github_user": "some-user-1"}),
    ("Backend Engineer at Acme", "new_target", {"role_text": "Backend Engineer at Acme"}),
    ("find Senior ML Engineer at Stripe", "new_target", {"role_text": "Senior ML Engineer at Stripe"}),
    (JD, "new_target", {}),
    ("please approve 1 thanks", "unknown", {}),
    ("can you skip 2 for me", "unknown", {}),
    ("approve", "unknown", {}),
    ("approve 1 and 2", "unknown", {}),
    ("send it to everyone", "unknown", {}),
    ("", "unknown", {}),
    ("edit 3", "unknown", {}),
]


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    """Free text with no model configured must fall back to unknown, never raise."""
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_MODEL_FAST", raising=False)


@pytest.mark.parametrize("text,kind,fields", CASES, ids=[f"{i}-{c[1]}" for i, c in enumerate(CASES)])
async def test_cases(text, kind, fields):
    intent = await intents.parse(text)
    assert intent.kind == kind
    for k, v in fields.items():
        assert getattr(intent, k) == v


async def test_setup_keeps_resume_text():
    intent = await intents.parse("my github is octocat\nSkills: Python, Postgres, Kubernetes")
    assert intent.resume_text and "Kubernetes" in intent.resume_text and "octocat" not in intent.resume_text


async def test_job_description_never_approves():
    intent = await intents.parse(JD)
    assert intent.kind == "new_target" and intent.item_no is None


def _fake_llm(monkeypatch, reply: str):
    monkeypatch.setenv("LLM_MODEL", "m")

    async def transport(system, user, model, temperature, max_tokens):
        return reply, 1, 1
    monkeypatch.setattr(llm, "TRANSPORT", transport)


async def test_llm_fallback_new_target(monkeypatch):
    _fake_llm(monkeypatch, '{"kind": "new_target", "role_text": "Data Scientist at Globex"}')
    intent = await intents.parse("I'd love to work with the Globex data people")
    assert intent.kind == "new_target" and intent.role_text == "Data Scientist at Globex"


async def test_llm_cannot_approve(monkeypatch):
    # a model that tries to approve produces invalid output for the fallback schema -> unknown
    _fake_llm(monkeypatch, '{"kind": "approve", "item_no": 1}')
    intent = await intents.parse("sounds great, go ahead and send the first one")
    assert intent.kind == "unknown"


async def test_llm_failure_is_unknown(monkeypatch):
    _fake_llm(monkeypatch, "garbage")
    assert (await intents.parse("what is going on with my emails")).kind == "unknown"


async def test_command_words_skip_the_llm(monkeypatch):
    calls = []
    monkeypatch.setenv("LLM_MODEL", "m")

    async def transport(*a):
        calls.append(a)
        return '{"kind": "status"}', 1, 1
    monkeypatch.setattr(llm, "TRANSPORT", transport)
    assert (await intents.parse("please approve 1 thanks")).kind == "unknown"
    assert calls == []
