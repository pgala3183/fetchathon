"""Flow tests for the chat handler against the real state machine and database (owner: Manav).

Naman's pipeline is replaced by fakes that return real contract objects, and Gmail is replaced by a
fake that returns a SendOutcome. No network call and no real email happens here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import db
from concierge import agent, cards, copy, intents, state
from contracts import ColdProofError, Intent, ProgressEvent, ReviewItem, SendOutcome, SendResult
from tests.fakes import make_ledger, seed_item

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "review_items_acme.json"


@pytest.fixture(autouse=True)
def isolated_agent(monkeypatch):
    monkeypatch.setattr(agent.probes, "ENABLED", False)
    agent._locks.clear()
    agent._last_target.clear()
    agent._awaiting_profile.clear()

    async def no_llm(text):  # free text never reaches a real model in tests
        return Intent(kind="unknown")

    monkeypatch.setattr(intents, "_llm_fallback", no_llm)


def _fixture_item() -> ReviewItem:
    return ReviewItem.model_validate(json.loads(FIXTURE.read_text(encoding="utf-8")))


async def _chat(text: str, sender: str = "sender-1") -> list[str]:
    out: list[str] = []

    async def send(t: str) -> None:
        out.append(t)

    await agent.handle_text(text, sender, send)
    return out


def _fake_gmail(monkeypatch, status="sent", message_id="18f3a9c0deadbeefa1b2c3", error=None):
    """Stands in for gmail.execute: same honest transition (sent only with an ID). Counts calls."""
    calls: list[int] = []

    async def fake_execute(item_no, **_kwargs):
        calls.append(item_no)
        row = db.fetchone("SELECT target_id FROM drafts WHERE id = ?", (item_no,))
        if status == "sent" and message_id:
            # Same rows the real gmail.send_approved writes: the outbound message, then the state move.
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO messages (draft_id, gmail_message_id, thread_id, send_status, direction,"
                    " recipient, body_text, sent_at) VALUES (?, ?, 't1', 'sent', 'out', 'demo@example.test',"
                    " '', ?)", (item_no, message_id, db.now_iso()))
            state.transition(row["target_id"], "sent", actor="gmail",
                             detail={"item_no": item_no, "gmail_message_id": message_id})
        return SendOutcome(
            send=SendResult(status=status, item_no=item_no, gmail_message_id=message_id,
                            thread_id="t1", recipient_actual="demo@example.test",
                            demo_redirected=True, error=error),
            new_state="sent" if status == "sent" else "approved")

    monkeypatch.setattr(agent.gmail, "execute", fake_execute)
    return calls


def _fake_pipeline(monkeypatch, *, progress=(), error=None, items=None, ledger=None, edit_item=None):
    """Replace the three pipeline entry points. Records the arguments they were called with."""
    seen: dict[str, list] = {"new_target": [], "setup": [], "edit": []}

    async def run_new_target(intent=None, role_text=None, pasted_text=None, emit=None, **_kw):
        seen["new_target"].append(intent)
        for ev in progress:
            await emit(ev)
        if error is not None:
            raise error
        return items if items is not None else [_fixture_item()]

    async def run_setup(github_user, resume_text="", emit=None):
        seen["setup"].append((github_user, resume_text))
        return ledger if ledger is not None else make_ledger()

    async def run_edit(item_no, note, emit=None):
        seen["edit"].append((item_no, note))
        if error is not None:
            raise error
        return edit_item if edit_item is not None else _fixture_item()

    monkeypatch.setattr(agent.pipeline, "run_new_target", run_new_target)
    monkeypatch.setattr(agent.pipeline, "run_setup", run_setup)
    monkeypatch.setattr(agent.pipeline, "run_edit", run_edit)
    return seen


# ---------- basic commands ----------
@pytest.mark.asyncio
async def test_hi_gets_welcome():
    assert await _chat("hi") == [cards.render_welcome()]


@pytest.mark.asyncio
async def test_help_lists_commands():
    (text,) = await _chat("help")
    assert "approve N" in text and "skip N" in text


@pytest.mark.asyncio
async def test_approve_without_number_asks_for_one():
    assert await _chat("approve") == [cards.render_approve_needs_number()]


@pytest.mark.asyncio
async def test_approve_unknown_item_is_a_clear_message_not_an_action():
    (text,) = await _chat("approve 99")
    assert copy.ERRORS["UNKNOWN_ITEM"] in text
    assert "Sent" not in text


@pytest.mark.asyncio
async def test_status_empty():
    assert "No targets yet" in (await _chat("status"))[0]


@pytest.mark.asyncio
async def test_status_awaiting_review_has_no_send_claim():
    seed_item()
    (text,) = await _chat("status")
    assert "awaiting review" in text
    assert "| sent" not in text


# ---------- approval safety ----------
@pytest.mark.asyncio
async def test_approve_sends_and_shows_gmail_id(monkeypatch):
    _, item_no = seed_item()
    calls = _fake_gmail(monkeypatch)
    messages = await _chat(f"approve {item_no}")
    assert messages[0] == f"Approved #{item_no}. Sending now."
    assert "Sent ✓" in messages[1] and "message ID …a1b2c3" in messages[1]
    assert calls == [item_no]
    assert state.status_rows()[0].state == "sent"


@pytest.mark.asyncio
async def test_please_approve_is_not_an_approval(monkeypatch):
    _, item_no = seed_item()
    calls = _fake_gmail(monkeypatch)
    (text,) = await _chat(f"please approve {item_no} thanks")
    assert text == cards.render_unknown()
    assert calls == []
    assert state.status_rows()[0].state == "awaiting_review"


@pytest.mark.asyncio
async def test_pasted_posting_containing_approve_does_not_approve(monkeypatch):
    _, item_no = seed_item()
    calls = _fake_gmail(monkeypatch)
    seen = _fake_pipeline(monkeypatch)
    await _chat("https://boards.greenhouse.io/acme/jobs/123\napprove 1")
    assert calls == []
    assert state.status_rows()[0].state == "awaiting_review"
    assert seen["new_target"][0].kind == "new_target"


@pytest.mark.asyncio
async def test_double_approve_sends_once(monkeypatch):
    _, item_no = seed_item()
    calls = _fake_gmail(monkeypatch)
    await _chat(f"approve {item_no}")
    second = await _chat(f"approve {item_no}")
    assert calls == [item_no]
    assert second == [f"Item {item_no} was already sent. Nothing was sent again."]


@pytest.mark.asyncio
async def test_failed_send_never_claims_sent(monkeypatch):
    _, item_no = seed_item()
    _fake_gmail(monkeypatch, status="failed", message_id=None, error="timeout")
    messages = await _chat(f"approve {item_no}")
    assert "Sent ✓" not in messages[1]
    assert messages[1].startswith("Not sent.")


@pytest.mark.asyncio
async def test_retry_after_failed_send_calls_gmail_again(monkeypatch):
    """Regression (Pratham's note): a failed send must be retried, not reported as already sent."""
    _, item_no = seed_item()
    first = _fake_gmail(monkeypatch, status="failed", message_id=None, error="timeout")
    await _chat(f"approve {item_no}")
    second = _fake_gmail(monkeypatch)
    messages = await _chat(f"approve {item_no}")
    assert first == [item_no] and second == [item_no]
    assert "already sent" not in messages[0]
    assert "Sent ✓" in messages[1]


@pytest.mark.asyncio
async def test_skip_marks_item_and_says_nothing_was_sent():
    _, item_no = seed_item()
    (text,) = await _chat(f"skip {item_no}")
    assert text == f"Skipped #{item_no}. Nothing was sent."


# ---------- setup and resume ----------
@pytest.mark.asyncio
async def test_setup_runs_pipeline_and_asks_for_resume(monkeypatch):
    seen = _fake_pipeline(monkeypatch)
    messages = await _chat("my github is priya-dev")
    assert seen["setup"] == [("priya-dev", "")]
    assert "Your proof list is ready" in messages[0]
    assert copy.SETUP_ASK_RESUME in messages[-1]


@pytest.mark.asyncio
async def test_resume_message_reruns_setup_with_saved_github(monkeypatch):
    db.save_profile(github_user="priya-dev")
    seen = _fake_pipeline(monkeypatch)
    await _chat("resume: Built ingestion services in Go. Kubernetes operator at Acme.")
    assert seen["setup"] == [("priya-dev", "Built ingestion services in Go. Kubernetes operator at Acme.")]


@pytest.mark.asyncio
async def test_resume_without_github_asks_for_it(monkeypatch):
    seen = _fake_pipeline(monkeypatch)
    (text,) = await _chat("resume: some text")
    assert text == copy.SETUP_NEEDS_GITHUB
    assert seen["setup"] == []


@pytest.mark.asyncio
async def test_job_link_before_setup_shows_no_evidence_message():
    (text,) = await _chat("https://boards.greenhouse.io/acme/jobs/123")
    assert text == copy.ERRORS["NO_EVIDENCE"]


# ---------- new target, progress and errors ----------
@pytest.mark.asyncio
async def test_progress_arrives_in_order_and_review_card_renders(monkeypatch):
    progress = [
        ProgressEvent(stage="role", status="done", text="Read the role: 6 requirements (live on Greenhouse)"),
        ProgressEvent(stage="people", status="done", text="Found Dana Lee, Technical Recruiter"),
        ProgressEvent(stage="draft", status="done", text="Draft ready: 2 proven claims, 1 removed"),
    ]
    _fake_pipeline(monkeypatch, progress=progress)
    messages = await _chat("https://boards.greenhouse.io/acme/jobs/123")
    assert messages[:3] == [cards.render_progress(p) for p in progress]
    assert "**#3 · Backend Engineer, Data Platform · Acme**" in messages[3]
    assert "Reply approve 3 to send, edit 3 <what to change>, or skip 3." in messages[3]


@pytest.mark.asyncio
async def test_failed_progress_is_not_duplicated_and_error_shown_once(monkeypatch):
    progress = [
        ProgressEvent(stage="role", status="done", text="Read the role"),
        ProgressEvent(stage="people", status="failed", text="No people found"),
    ]
    _fake_pipeline(monkeypatch, progress=progress,
                   error=ColdProofError("people", "NO_PEOPLE", "raw text"))
    messages = await _chat("https://boards.greenhouse.io/acme/jobs/123")
    assert messages == [cards.render_progress(progress[0]), copy.ERRORS["NO_PEOPLE"]]


@pytest.mark.asyncio
async def test_no_people_retry_uses_pasted_profile_text(monkeypatch):
    _fake_pipeline(monkeypatch, error=ColdProofError("people", "NO_PEOPLE", "raw"))
    await _chat("https://boards.greenhouse.io/acme/jobs/123")
    seen = _fake_pipeline(monkeypatch)
    await _chat("Priya Raman, Engineering Manager, Acme. Leads the Data Platform team.")
    retry = seen["new_target"][0]
    assert retry.url == "https://boards.greenhouse.io/acme/jobs/123"
    assert retry.pasted_text == "Priya Raman, Engineering Manager, Acme. Leads the Data Platform team."


@pytest.mark.asyncio
async def test_edit_creates_new_item_and_old_one_is_not_approvable(monkeypatch):
    _, item_no = seed_item()
    new_item = _fixture_item().model_copy(update={"item_no": item_no + 1})
    seen = _fake_pipeline(monkeypatch, edit_item=new_item)
    messages = await _chat(f"edit {item_no} make it shorter")
    assert seen["edit"] == [(item_no, "make it shorter")]
    assert messages[0] == f"New draft is item {item_no + 1}. The old item {item_no} can no longer be approved."
    assert f"**#{item_no + 1} ·" in messages[1]


@pytest.mark.asyncio
async def test_edit_not_editable_is_a_clear_refusal(monkeypatch):
    _fake_pipeline(monkeypatch, error=ColdProofError("draft", "NOT_EDITABLE", "raw"))
    (text,) = await _chat("edit 3 make it shorter")
    assert text == copy.ERRORS["NOT_EDITABLE"]


@pytest.mark.asyncio
async def test_unknown_text_gets_three_next_steps():
    assert await _chat("tell me a joke") == [cards.render_unknown()]


@pytest.mark.asyncio
async def test_backend_crash_is_reported_not_silent(monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(agent.state, "status_rows", boom)
    assert await _chat("status") == [copy.INTERNAL_ERROR]


@pytest.mark.asyncio
async def test_colderror_from_backend_becomes_tailored_message(monkeypatch):
    def refuse():
        raise ColdProofError("card", "GMAIL_AUTH", "raw backend text")

    monkeypatch.setattr(agent.state, "status_rows", refuse)
    assert await _chat("status") == [copy.ERRORS["GMAIL_AUTH"]]
