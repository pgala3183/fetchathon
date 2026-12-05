"""Flow tests for the chat handler against the real state machine and database (owner: Manav).

Gmail is replaced by a fake that returns a SendOutcome, so no Google call happens.
"""

from __future__ import annotations

import pytest

from concierge import agent, cards, copy, state
from contracts import ColdProofError, SendOutcome, SendResult
from tests.fakes import seed_item


@pytest.fixture(autouse=True)
def quiet_probes(monkeypatch):
    monkeypatch.setattr(agent.probes, "ENABLED", False)


async def _chat(text: str) -> list[str]:
    out: list[str] = []

    async def send(t: str) -> None:
        out.append(t)

    await agent.handle_text(text, "sender-1", send)
    return out


def _fake_send(monkeypatch, status="sent", message_id="18f3a9c0deadbeefa1b2c3", error=None):
    """Stands in for gmail.execute: same honest transition (approved -> sent only with an ID)."""
    async def fake_execute(item_no, **_kwargs):
        import db
        row = db.fetchone("SELECT target_id FROM drafts WHERE id = ?", (item_no,))
        if status == "sent" and message_id:
            state.transition(row["target_id"], "sent", actor="gmail",
                             detail={"item_no": item_no, "gmail_message_id": message_id})
        return SendOutcome(
            send=SendResult(status=status, item_no=item_no, gmail_message_id=message_id,
                            thread_id="t1", recipient_actual="demo@example.test",
                            demo_redirected=True, error=error),
            new_state="sent" if status == "sent" else "approved")

    monkeypatch.setattr(agent.gmail, "execute", fake_execute)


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
async def test_approve_sends_and_shows_gmail_id(monkeypatch):
    _, item_no = seed_item()
    _fake_send(monkeypatch)
    messages = await _chat(f"approve {item_no}")
    assert messages[0] == f"Approved #{item_no}. Sending now."
    assert "Sent ✓" in messages[1] and "message ID …a1b2c3" in messages[1]
    assert state.status_rows()[0].state == "sent"


@pytest.mark.asyncio
async def test_failed_send_never_claims_sent(monkeypatch):
    _, item_no = seed_item()
    _fake_send(monkeypatch, status="failed", message_id=None, error="timeout")
    messages = await _chat(f"approve {item_no}")
    assert "Sent ✓" not in messages[1]
    assert messages[1].startswith("Not sent.")


@pytest.mark.asyncio
async def test_skip_marks_item_and_says_nothing_was_sent():
    _, item_no = seed_item()
    (text,) = await _chat(f"skip {item_no}")
    assert text == f"Skipped #{item_no}. Nothing was sent."


@pytest.mark.asyncio
async def test_status_shows_awaiting_review_without_send_claim():
    seed_item()
    (text,) = await _chat("status")
    assert "awaiting review" in text
    assert "sent" not in text.lower().replace("(no send confirmed)", "")


@pytest.mark.asyncio
async def test_edit_says_not_connected_until_pipeline_exists():
    _, item_no = seed_item()
    (text,) = await _chat(f"edit {item_no} make it shorter")
    assert "not connected yet" in text
    assert "Nothing was changed or sent" in text


@pytest.mark.asyncio
async def test_new_target_says_not_connected_until_pipeline_exists():
    (text,) = await _chat("https://boards.greenhouse.io/acme/jobs/123")
    assert "not connected yet" in text


@pytest.mark.asyncio
async def test_unknown_text_gets_help_hint():
    assert await _chat("tell me a joke") == [cards.render_unknown()]


@pytest.mark.asyncio
async def test_backend_crash_is_reported_not_silent(monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(agent.state, "status_rows", boom)
    messages = await _chat("status")
    assert messages == [copy.INTERNAL_ERROR]


@pytest.mark.asyncio
async def test_colderror_from_backend_becomes_tailored_message(monkeypatch):
    def refuse():
        raise ColdProofError("card", "GMAIL_AUTH", "raw backend text")

    monkeypatch.setattr(agent.state, "status_rows", refuse)
    (text,) = await _chat("status")
    assert text == copy.ERRORS["GMAIL_AUTH"]
