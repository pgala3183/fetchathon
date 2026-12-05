"""End to end with controlled fake tools: GitHub, Tavily, Serper, ATS (HTTP mocks), the LLM, and MX/verify.

Real code under test: ledger, research, people, extract, finder pipeline, checker, state machine, db.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

import db
import llm
import net
import pipeline
from concierge import state
from contracts import ColdProofError, ProgressEvent
from finder import guard, provenance, verify
from tests import test_ledger
from tests.fakes import FakeVerifier

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
GH_JOB = json.loads((FIXTURES / "ats_greenhouse_job.json").read_text())["response"]
URL = "https://boards.greenhouse.io/acme/jobs/4012345"
NEWS_URL = "https://acme.com/blog/pipeline"
DANA_PAGE = "https://acme.com/team/dana"
SERPER = {"organic": [
    {"title": "Dana Lee - Technical Recruiter - Acme", "link": DANA_PAGE, "snippet": "Technical Recruiter at Acme, Data Platform."},
    {"title": "Robert Chen - Engineering Manager at Acme", "link": "https://acme.com/team/robert",
     "snippet": "Robert Chen leads Data Platform at Acme."}]}
RECENT = (datetime.now(timezone.utc) - timedelta(days=12)).strftime("%a, %d %b %Y %H:%M:%S GMT")


class World:
    def __init__(self) -> None:
        self.people = SERPER
        self.llm_calls: list[str] = []
        self.draft_sentences = [
            {"text": "Hi Dana, I read that Acme open-sources its event pipeline.", "kind": "context", "source_url": NEWS_URL},
            {"text": "I built a PostgreSQL job queue in Python with row locking.", "kind": "claim", "evidence_ids": ["ev_1"]},
            {"text": "I also run Kubernetes clusters for Kafka ingestion.", "kind": "claim", "evidence_ids": ["ev_2"]},
            {"text": "Would you be open to a 15-minute chat, or the right person?", "kind": "ask"}]

    def http(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        if host == "boards-api.greenhouse.io":
            return httpx.Response(200, json=GH_JOB)
        if host == "api.github.com":
            return test_ledger.github_handler(request)
        if host == "google.serper.dev":
            return httpx.Response(200, json=self.people)
        if host == "api.tavily.com":
            body = json.loads(request.content)
            if path == "/extract":
                return httpx.Response(200, json={"results": [
                    {"url": u, "raw_content": "Dana Lee, Technical Recruiter. Email dana.lee@acme.com or jobs@acme.com"}
                    for u in body["urls"]]})
            if body.get("topic") == "news":
                return httpx.Response(200, json={"results": [{"title": "Acme open-sources its event pipeline",
                                                              "url": NEWS_URL, "content": "Acme released its Kafka pipeline",
                                                              "published_date": RECENT}]})
            return httpx.Response(200, json={"results": [{"title": "Dana Lee at Acme", "url": DANA_PAGE, "content": "Dana Lee dana.lee@acme.com"}]})
        return httpx.Response(404)

    async def llm(self, system, user, model, temperature, max_tokens):
        if "technical skills this resume" in system:
            self.llm_calls.append("resume")
            return json.dumps({"skills": ["python", "kubernetes", "postgresql"]}), 1, 1
        if "proof of engineering skills" in system:
            self.llm_calls.append("evidence")
            return json.dumps({"items": test_ledger.GOOD}), 1, 1
        if "You read one job posting" in system:
            self.llm_calls.append("role")
            return json.dumps({"company": "Acme", "role_title": "Backend Engineer, Data Platform", "domain_guess": "acme.com",
                               "requirements": [{"text": "Build services in Python and PostgreSQL", "keywords": ["python", "postgres"]},
                                                {"text": "Own a Kafka-based ingestion pipeline", "keywords": ["kafka"]},
                                                {"text": "Run services on Kubernetes", "keywords": ["kubernetes"]}]}), 1, 1
        if "numbered search results, pick the ONE" in system:
            self.llm_calls.append("news")
            return json.dumps({"index": 0, "summary": "Acme open-sourced its event pipeline."}), 1, 1
        if "Google search queries" in system:
            self.llm_calls.append("queries")
            return json.dumps({"queries": ['"Acme" technical recruiter', '"Acme" engineering manager']}), 1, 1
        if "best to cold-email" in system:
            self.llm_calls.append("rank")
            return json.dumps({"people": [
                {"index": 0, "full_name": "Dana Lee", "title": "Technical Recruiter", "relevance_note": "recruiter"},
                {"index": 1, "full_name": "Robert Chen", "title": "Engineering Manager", "relevance_note": "manager"}]}), 1, 1
        if "numbered email addresses" in system:
            self.llm_calls.append("pair")
            import re
            pairs = []
            for m in re.finditer(r"^\[(\d+)\] (\S+) ::", user, re.MULTILINE):      # a stand-in "model": reads the list
                shared = m.group(2).startswith("jobs@")
                pairs.append({"index": int(m.group(1)), "is_shared_inbox": shared,
                              "person_name": None if shared else "Dana Lee"})
            return json.dumps({"pairs": pairs}), 1, 1
        if "cold email from a job seeker" in system:
            self.llm_calls.append("draft")
            return json.dumps({"subject": "Backend Engineer, Data Platform", "sentences": self.draft_sentences}), 1, 1
        raise AssertionError(f"unexpected LLM call: {system[:80]}")


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_MODEL_FAST", "m")
    monkeypatch.setenv("TAVILY_API_KEY", "t")
    monkeypatch.setenv("SERPER_API_KEY", "s")
    monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(w.http))
    monkeypatch.setattr(net, "BACKOFF", (0.0, 0.0))
    monkeypatch.setattr(llm, "TRANSPORT", w.llm)

    async def mx(domain):
        return f"mx.{domain}"
    monkeypatch.setattr(verify, "mx_lookup", mx)
    monkeypatch.setattr(verify, "get_backend", lambda: FakeVerifier(default="valid", catch_all=False))
    yield w
    monkeypatch.setattr(net, "TRANSPORT", None)
    monkeypatch.setattr(llm, "TRANSPORT", None)


class Recorder:
    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []

    async def __call__(self, event: ProgressEvent) -> None:
        self.events.append(event)

    @property
    def trail(self) -> list[tuple[str, str]]:
        return [(e.stage, e.status) for e in self.events]


async def setup_user(rec=None):
    return await pipeline.run_setup("demo", "Naman Chheda\nSkills: Python, PostgreSQL, Kubernetes", rec)


async def test_setup_then_new_target_full_flow(world):
    rec = Recorder()
    ledger = await setup_user(rec)
    assert len(ledger.items) == 3 and ledger.unproven_resume_skills == ["kubernetes"]
    assert rec.trail == [("evidence", "started"), ("evidence", "done"), ("evidence", "warning")]

    rec = Recorder()
    items = await pipeline.run_new_target(URL, None, None, rec)
    assert len(items) == 1
    item = items[0]

    # events: only real completed steps, in order, no addresses in chat text
    assert rec.trail == [("role", "started"), ("role", "done"), ("news", "done"), ("people", "started"), ("people", "done"),
                         ("email", "started"), ("email", "done"), ("draft", "started"), ("draft", "done")]
    assert rec.events[1].text == "Read the role: 3 requirements (live on Greenhouse)"
    assert rec.events[6].text == "Found Dana L., Technical Recruiter · email confidence VERY HIGH"
    assert rec.events[-1].text == "Draft ready: 1 proven claim, 1 removed"
    assert not any("@" in e.text for e in rec.events)

    # state and persistence
    assert item.state == "awaiting_review" and db.get_target_state(item.target_id) == "awaiting_review"
    assert item.role.domain == "acme.com" and item.role.team_news.url == NEWS_URL
    assert item.person.full_name == "Dana Lee" and item.person.source_url == DANA_PAGE

    # the address came from a fetched page and passes the guard
    assert item.email.address == "dana.lee@acme.com" and item.email.origin == "found_on_page"
    guard.assert_address_allowed(item.email.address)
    assert provenance.page_contains(item.email.address)

    # claims: the Kubernetes claim (resume-only) was removed, the proven one cites a real ledger id
    kept = [s for s in item.draft.sentences if s.kind == "claim"]
    assert [s.evidence_ids for s in kept] == [["ev_1"]]
    assert any(r.reason == "no code proof for kubernetes" for r in item.draft.removed_claims)
    ids = {i.id: i.url for i in ledger.items}
    assert set(item.draft.citations) <= set(ids) and all(item.draft.citations[k] == ids[k] for k in item.draft.citations)
    assert f"[1]({ids['ev_1']})" in item.draft.body_markdown and "@" not in item.draft.body_plain
    assert item.warnings == []
    assert item.draft.body_plain.rstrip().endswith("Best,\nNaman Chheda")

    # the approval gate still belongs to the user
    assert state.approve(item.item_no).ok


async def test_status_row_after_pipeline(world):
    await setup_user()
    (item,) = await pipeline.run_new_target(URL, None, None, None)
    row = next(r for r in state.status_rows() if r.item_no == item.item_no)
    assert row.state == "awaiting_review" and row.gmail_message_id is None and row.calendar_event_id is None


async def test_run_new_target_accepts_intent_and_emit_positional(world):
    from contracts import Intent
    await setup_user()
    rec = Recorder()
    (item,) = await pipeline.run_new_target(Intent(kind="new_target", url=URL), rec)
    assert item.state == "awaiting_review" and rec.events


async def test_needs_setup_first(world):
    with pytest.raises(ColdProofError) as exc:
        await pipeline.run_new_target(URL, None, None, None)
    assert exc.value.code == "NO_EVIDENCE" and "Run setup first" in exc.value.user_message


async def test_same_url_returns_existing_item(world):
    await setup_user()
    (first,) = await pipeline.run_new_target(URL, None, None, None)
    n_llm = len(world.llm_calls)
    rec = Recorder()
    (again,) = await pipeline.run_new_target(URL, None, None, rec)
    assert again.item_no == first.item_no and len(world.llm_calls) == n_llm      # no new work, no duplicate
    assert len(state.status_rows()) == 1


async def test_no_people_fails_target_and_says_so(world):
    await setup_user()
    world.people = {"organic": []}
    rec = Recorder()
    with pytest.raises(ColdProofError) as exc:
        await pipeline.run_new_target(URL, None, None, rec)
    assert exc.value.code == "NO_PEOPLE"
    assert rec.events[-1].status == "failed" and "Paste a name" in rec.events[-1].text
    (row,) = state.status_rows()
    assert row.state == "failed"


async def test_llm_bad_json_marks_failed(world, monkeypatch):
    await setup_user()

    async def broken(system, user, *a):
        if "cold email from a job seeker" in system:
            return "not json", 1, 1
        return await world.llm(system, user, *a)
    monkeypatch.setattr(llm, "TRANSPORT", broken)
    rec = Recorder()
    with pytest.raises(ColdProofError) as exc:
        await pipeline.run_new_target(URL, None, None, rec)
    assert exc.value.code == "LLM_BAD_JSON" and rec.events[-1].status == "failed"
    assert state.status_rows()[0].state == "failed"


async def test_stage_timeout_becomes_retryable_error(world, monkeypatch):
    await setup_user()
    import asyncio

    async def slow(*a, **k):
        await asyncio.sleep(5)
    monkeypatch.setattr(pipeline, "find_people", slow)
    monkeypatch.setitem(pipeline.BUDGET, "people", 0.05)
    with pytest.raises(ColdProofError) as exc:
        await pipeline.run_new_target(URL, None, None, None)
    assert exc.value.code == "TIMEOUT" and exc.value.retryable
    assert state.status_rows()[0].state == "failed"


async def test_broken_emit_does_not_break_the_pipeline(world):
    await setup_user()

    async def bad_emit(event):
        raise RuntimeError("chat connection lost")
    (item,) = await pipeline.run_new_target(URL, None, None, bad_emit)
    assert item.state == "awaiting_review"


async def test_no_matching_claims_adds_warning_not_text(world):
    await setup_user()
    world.draft_sentences[1]["evidence_ids"] = ["ev_999"]
    world.draft_sentences.pop(2)
    (item,) = await pipeline.run_new_target(URL, None, None, None)
    assert "No proven claims match this role" in item.warnings
    assert not any(s.kind == "claim" for s in item.draft.sentences)


async def test_edit_creates_new_item_and_supersedes_old(world):
    await setup_user()
    (item,) = await pipeline.run_new_target(URL, None, None, None)
    world.draft_sentences[1]["text"] = "I built a PostgreSQL queue, kept short."
    rec = Recorder()
    new = await pipeline.run_edit(item.item_no, "make it shorter", rec)
    assert new.item_no != item.item_no and new.target_id == item.target_id and new.state == "awaiting_review"
    assert new.email.address == item.email.address and "kept short" in new.draft.body_plain
    assert not state.approve(item.item_no).ok                 # old draft can no longer be approved
    assert state.approve(new.item_no).ok
    with pytest.raises(ColdProofError) as exc:
        await pipeline.run_edit(item.item_no, "again", None)
    assert exc.value.code == "NOT_EDITABLE"
    with pytest.raises(ColdProofError) as exc:
        await pipeline.run_edit(9999, "x", None)
    assert exc.value.code == "UNKNOWN_ITEM"


async def test_edit_refused_after_approval(world):
    await setup_user()
    (item,) = await pipeline.run_new_target(URL, None, None, None)
    state.approve(item.item_no)
    with pytest.raises(ColdProofError) as exc:
        await pipeline.run_edit(item.item_no, "x", None)
    assert exc.value.code == "NOT_EDITABLE"


async def test_unknown_github_user_reports_clearly(world):
    rec = Recorder()
    with pytest.raises(ColdProofError) as exc:
        await pipeline.run_setup("ghost", "", rec)
    assert exc.value.code == "GITHUB_NOT_FOUND" and rec.events[-1].status == "failed"


async def test_draft_is_retried_once_when_every_claim_was_removed(monkeypatch):
    from contracts import DraftRaw, DraftSentence
    from tests.fakes import make_ledger, make_role
    ledger, role = make_ledger(), make_role()
    good_id = ledger.items[0].id
    bad = DraftRaw(subject="Hi", sentences=[DraftSentence(kind="claim", text="I built a thing.", evidence_ids=["ev_999"]),
                                            DraftSentence(kind="ask", text="Could we talk?")])
    good = DraftRaw(subject="Hi", sentences=[DraftSentence(kind="claim", text="I built a thing.", evidence_ids=[good_id]),
                                             DraftSentence(kind="ask", text="Could we talk?")])
    replies = [bad, good]
    calls = []

    async def fake_write(role, person, ledger, note=None):
        calls.append(1)
        return replies[len(calls) - 1]

    class FakeRun:
        async def stage(self, name, key, coro):
            return await coro
    monkeypatch.setattr(pipeline, "write_draft", fake_write)
    monkeypatch.setattr(pipeline, "relevant_evidence", lambda r, l: ledger.items)
    from tests.fakes import make_person
    checked = await pipeline._write_checked(FakeRun(), role, make_person(), ledger)
    assert len(calls) == 2 and not pipeline.has_no_claims(checked)
