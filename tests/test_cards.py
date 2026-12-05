"""Snapshot-style checks for every chat template (owner: Manav)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from concierge import copy, cards
from contracts import (
    ApprovalResult,
    ColdProofError,
    LedgerResult,
    ProgressEvent,
    ReplyClassification,
    ReplyNotice,
    ReviewItem,
    SendOutcome,
    SendResult,
    StatusRow,
)
from tests.fakes import make_ledger

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "review_items_acme.json"
OUTCOME_WORDS = re.compile(r"\b(delivered|read|opened|booked|interview)\b", re.I)
CONTRACT_CODES = [
    "GITHUB_NOT_FOUND", "GITHUB_RATE_LIMIT", "NO_EVIDENCE", "POSTING_NOT_FOUND", "POSTING_CLOSED",
    "LLM_BAD_JSON", "LLM_UNAVAILABLE", "SEARCH_UNAVAILABLE", "NO_PEOPLE", "NO_DOMAIN",
    "VERIFY_UNAVAILABLE", "ADDRESS_RULE_VIOLATION", "ILLEGAL_TRANSITION", "LIMIT_REACHED",
    "NOT_APPROVED", "GMAIL_AUTH", "GMAIL_SEND_FAILED", "CALENDAR_FAILED", "UNKNOWN_ITEM",
]


@pytest.fixture
def item() -> ReviewItem:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return ReviewItem.model_validate(data)


def test_fixture_is_a_valid_review_item(item):
    assert item.item_no == 3
    assert item.draft.removed_claims[0].text == "expert in Kubernetes"


def test_unproven_address_is_hidden(item):
    text = cards.render_review(item)
    assert "dana.lee@acme.com" not in text
    assert "address hidden" in text


def test_review_card_reply_line_and_fixture_tag(item):
    text = cards.render_review(item, fixture=True)
    assert text.startswith("[FIXTURE] ")
    assert "Reply approve 3 to send, edit 3 <what to change>, or skip 3." in text


def _prove_address(item):
    """The guard only shows addresses that were recorded as found on a fetched page or generated."""
    import db
    db.record_provenance(item.email.address, "generated", None)


def test_review_card_masks_address_in_demo_mode(item, monkeypatch):
    _prove_address(item)
    monkeypatch.setenv("DEMO_MODE", "true")
    text = cards.render_review(item)
    assert "dana.lee@acme.com" not in text
    assert "d***@acme.com" in text
    assert "labeled test inbox, not to the real person" in text


def test_review_card_shows_address_when_demo_off(item, monkeypatch):
    _prove_address(item)
    monkeypatch.setenv("DEMO_MODE", "false")
    text = cards.render_review(item)
    assert "dana.lee@acme.com" in text
    assert "labeled test inbox" not in text


def test_review_card_shows_removed_claim_and_unconfirmed_person(item):
    text = cards.render_review(item)
    assert "Removed 1 claim we couldn't prove:" in text
    assert '• "expert in Kubernetes" (no code proof)' in text
    assert "(not confirmed)" in text


def test_low_confidence_adds_warning(item):
    item.email.confidence = "low"
    text = cards.render_review(item)
    assert "Low confidence" in text


def test_every_contract_error_code_has_specific_copy():
    for code in CONTRACT_CODES:
        assert code in copy.ERRORS, code
        assert copy.ERRORS[code] != copy.INTERNAL_ERROR, code


def test_error_card_uses_tailored_text():
    err = ColdProofError("role", "POSTING_CLOSED", "backend text")
    assert cards.render_error(err) == copy.ERRORS["POSTING_CLOSED"]


def test_unknown_code_falls_back_to_backend_message():
    err = ColdProofError("card", "SOMETHING_NEW", "safe backend message")
    assert cards.render_error(err) == "safe backend message"


def test_sent_message_requires_gmail_id():
    no_id = SendOutcome(send=SendResult(status="sent", item_no=3, gmail_message_id=None,
                                        thread_id=None, recipient_actual=None),
                        new_state="approved")
    assert "Sent ✓" not in cards.render_send(no_id)


def test_sent_message_with_id_and_demo_line():
    ok = SendOutcome(send=SendResult(status="sent", item_no=3, gmail_message_id="18f3a9c0deadbeefa1b2c3",
                                     thread_id="t1", recipient_actual="demo@example.test",
                                     demo_redirected=True),
                     new_state="sent")
    text = cards.render_send(ok)
    assert "message ID …a1b2c3" in text
    assert "demo inbox" in text
    assert not OUTCOME_WORDS.search(text)


def test_refused_and_failed_say_not_sent():
    refused = SendOutcome(send=SendResult(status="refused", item_no=3, gmail_message_id=None,
                                          thread_id=None, recipient_actual=None,
                                          error="Daily limit reached: 5 new emails today."),
                          new_state="approved")
    failed = SendOutcome(send=SendResult(status="failed", item_no=3, gmail_message_id=None,
                                         thread_id=None, recipient_actual=None, error="timeout"),
                         new_state="approved")
    assert cards.render_send(refused).startswith("Not sent.")
    assert cards.render_send(failed).startswith("Not sent.")
    assert "approve 3" in cards.render_send(failed)


def test_status_never_says_sent_without_id():
    row = StatusRow(item_no=3, target_id=1, company="Acme", role_title="BE", person="Dana",
                    confidence="high", state="sent", gmail_message_id=None, calendar_event_id=None,
                    updated_at=datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc))
    text = cards.render_status([row])
    assert "| sent" not in text
    assert "approved (no send confirmed)" in text


def test_status_shows_id_only_when_stored():
    row = StatusRow(item_no=3, target_id=1, company="Acme", role_title="BE", person="Dana",
                    confidence="high", state="sent", gmail_message_id="18f3a9c0deadbeefa1b2c3",
                    calendar_event_id=None, updated_at=datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc))
    assert "sent (…a1b2c3)" in cards.render_status([row])


def test_status_empty_is_honest():
    assert "No targets yet" in cards.render_status([])


def test_progress_glyphs_and_fixture_tag():
    ev = ProgressEvent(stage="role", status="done", text="Read the role: 6 requirements")
    assert cards.render_progress(ev) == "✓ Read the role: 6 requirements"
    assert cards.render_progress(ev, fixture=True).startswith("[FIXTURE] ✓")


def test_setup_card_lists_skills_and_unproven_resume_skills():
    ledger: LedgerResult = make_ledger()
    text = cards.render_setup(ledger)
    assert "proven across" in text
    assert "won't claim these" in text.lower() or "unproven" in text.lower() or "resume" in text.lower()


def test_reply_notice_reply_and_stopped():
    reply = ReplyNotice(kind="reply", target_id=1, company="Acme", from_addr="dana@acme.com",
                        excerpt="Thanks, can we chat Tuesday?",
                        classification=ReplyClassification(label="wants_chat", confidence=0.9,
                                                           rationale="asks for a call"),
                        item_no=None, draft=None, state="replied")
    text = cards.render_reply_notice(reply)
    assert "Looks like: wants chat" in text
    stopped = reply.model_copy(update={"state": "stopped", "classification": None})
    assert "stopped this one for good" in cards.render_reply_notice(stopped)


def test_static_copy_has_no_outcome_words():
    for name in ("WELCOME", "HELP", "UNKNOWN", "BUSY", "INTERNAL_ERROR", "APPROVE_NEEDS_NUMBER", "SLOW"):
        assert not OUTCOME_WORDS.search(getattr(copy, name)), name
    for text in copy.ERRORS.values():
        assert not OUTCOME_WORDS.search(text), text


def test_approval_refusal_passes_backend_message():
    res = ApprovalResult(ok=False, item_no=3, state="awaiting_review", message="Daily limit reached.")
    assert cards.render_refusal(res) == "Not sent. Daily limit reached."
