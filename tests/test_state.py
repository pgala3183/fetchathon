from __future__ import annotations

import threading
from datetime import timedelta

import pytest

import db
from concierge import state
from contracts import ColdProofError
from tests.fakes import make_checked_draft, make_person, make_role, seed_item, utc


def _state(target_id: int) -> str:
    return db.get_target_state(target_id)


# ---------- transitions ----------
def test_happy_path_transitions_and_audit():
    target_id, _ = seed_item()
    assert _state(target_id) == "awaiting_review"
    rows = db.fetchall("SELECT action, detail_json FROM audit WHERE action = 'transition'")
    assert len(rows) == 4


@pytest.mark.parametrize("current", list(state.ALLOWED))
def test_every_illegal_transition_raises(current):
    for new_state in state.ALLOWED:
        if state.can_transition(current, new_state):
            continue
        target_id = state.create_target(make_role())
        with db.transaction() as conn:   # put the target directly into `current` for the check
            conn.execute("UPDATE targets SET state = ? WHERE id = ?", (current, target_id))
        with pytest.raises(ColdProofError) as exc:
            state.transition(target_id, new_state)
        assert exc.value.code == "ILLEGAL_TRANSITION"
        assert _state(target_id) == current


def test_pre_send_states_can_fail_and_terminal_states_are_terminal():
    for s in state.PRE_SEND:
        assert state.can_transition(s, "failed")
    for s in ("chat_booked", "closed", "skipped", "stopped", "failed"):
        assert not state.ALLOWED[s]
    assert state.can_transition("sent", "stopped") and state.can_transition("replied", "stopped")
    assert not state.can_transition("sent", "failed")


def test_unknown_target():
    with pytest.raises(ColdProofError) as exc:
        state.transition(404, "researched")
    assert exc.value.code == "UNKNOWN_ITEM"


# ---------- approval gate ----------
def test_approve_moves_target_and_is_idempotent():
    target_id, item = seed_item()
    first = state.approve(item)
    assert first.ok and first.state == "approved" and _state(target_id) == "approved"
    again = state.approve(item)
    assert again.ok and again.message == f"Item {item} was already approved."
    assert db.fetchone("SELECT COUNT(*) AS n FROM audit WHERE action = 'approve'")["n"] == 1


def test_approve_unknown_item_raises():
    with pytest.raises(ColdProofError) as exc:
        state.approve(7)
    assert exc.value.code == "UNKNOWN_ITEM"
    assert exc.value.user_message == "There's no item 7. Type status to see your items."


def test_superseded_or_skipped_item_cannot_be_approved():
    _, item = seed_item()
    db.supersede_draft(item)
    res = state.approve(item)
    assert not res.ok and res.message == f"There's no item {item}. Type status to see your items."

    target_id, item2 = seed_item(company="Beta", domain="beta.io")
    assert state.skip(item2).ok and _state(target_id) == "skipped"
    assert not state.approve(item2).ok


def test_bs07_limits_sixth_approval_in_a_day_refused():
    items = [seed_item(company=f"Co{i}", domain=f"co{i}.com")[1] for i in range(6)]
    for item in items[:5]:
        assert state.approve(item).ok
    sixth = state.approve(items[5])
    assert not sixth.ok
    assert sixth.message == "Daily limit reached: 5 new emails today. Try again tomorrow."
    assert sixth.state == "awaiting_review"


def test_daily_limit_resets_on_the_next_local_day(monkeypatch):
    monkeypatch.setenv("MAX_EMAILS_PER_DAY", "1")
    day1 = utc(2026, 12, 5, 18, 0)       # 10:00 in Los Angeles
    monkeypatch.setattr(db, "utcnow", lambda: day1)
    a = seed_item(company="A", domain="a.com")[1]
    b = seed_item(company="B", domain="b.com")[1]
    assert state.approve(a).ok
    assert not state.approve(b).ok
    # 07:59 UTC on Dec 6 is still Dec 5 in Los Angeles
    monkeypatch.setattr(db, "utcnow", lambda: utc(2026, 12, 6, 7, 59))
    assert not state.approve(b).ok
    monkeypatch.setattr(db, "utcnow", lambda: day1 + timedelta(days=1))
    assert state.approve(b).ok


def test_one_email_per_company():
    first = seed_item(company="Acme", domain="acme.com")[1]
    second = seed_item(company="Acme", domain="acme.com", address="dana.lee@acme.com")[1]
    assert state.approve(first).ok
    res = state.approve(second)
    assert not res.ok
    assert res.message == "You've already contacted someone at acme.com. ColdProof sends one email per company."


def test_suppressed_domain_refused():
    _, item = seed_item(company="Acme", domain="acme.com")
    db.add_suppression("someone@acme.com", "acme.com", "stop reply")
    res = state.approve(item)
    assert not res.ok
    assert res.message == "Acme asked not to be contacted, so ColdProof won't email them again."


def test_double_approve_does_not_double_count(monkeypatch):
    monkeypatch.setenv("MAX_EMAILS_PER_DAY", "2")
    a = seed_item(company="A", domain="a.com")[1]
    b = seed_item(company="B", domain="b.com")[1]
    assert state.approve(a).ok and state.approve(a).ok and state.approve(a).ok
    assert state.approve(b).ok


def test_concurrent_approvals_respect_the_cap(monkeypatch):
    monkeypatch.setenv("MAX_EMAILS_PER_DAY", "3")
    items = [seed_item(company=f"C{i}", domain=f"c{i}.com")[1] for i in range(8)]
    results = []
    threads = [threading.Thread(target=lambda i=i: results.append(state.approve(i))) for i in items]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.ok for r in results) == 3


def test_followup_rules():
    target_id, item = seed_item()
    state.approve(item)
    f1 = db.save_draft(target_id, None, make_checked_draft(), kind="followup")
    assert not state.approve(f1).ok                     # target not sent yet
    state.transition(target_id, "sent")
    # follow-up drafts reuse the initial address
    email_id = db.fetchone("SELECT email_id FROM drafts WHERE id = ?", (item,))["email_id"]
    f2 = db.save_draft(target_id, email_id, make_checked_draft(), kind="followup")
    assert state.approve(f2).ok
    f3 = db.save_draft(target_id, email_id, make_checked_draft(), kind="followup")
    res = state.approve(f3)
    assert not res.ok and res.message == "ColdProof sends one follow-up per person, and that's been used."


def test_reply_draft_requires_replied_state():
    target_id, item = seed_item()
    state.approve(item)
    state.transition(target_id, "sent")
    email_id = db.fetchone("SELECT email_id FROM drafts WHERE id = ?", (item,))["email_id"]
    r = db.save_draft(target_id, email_id, make_checked_draft(), kind="reply", in_reply_to="m1")
    assert not state.approve(r).ok
    state.transition(target_id, "replied")
    res = state.approve(r)
    assert res.ok and res.state == "replied"


def test_draft_without_address_cannot_be_approved():
    target_id = state.create_target(make_role())
    for step in ("researched", "contact_found", "drafted", "awaiting_review"):
        state.transition(target_id, step)
    (contact_id,) = db.save_people(target_id, [make_person()])
    item = db.save_draft(target_id, None, make_checked_draft(), contact_id=contact_id)
    res = state.approve(item)
    assert not res.ok and "no email address" in res.message


# ---------- skip + status ----------
def test_skip_rules():
    target_id, item = seed_item()
    assert state.skip(item).state == "skipped"
    assert state.skip(item).message == f"Item {item} was already skipped."
    _, approved = seed_item(company="B", domain="b.com")
    state.approve(approved)
    assert not state.skip(approved).ok
    with pytest.raises(ColdProofError):
        state.skip(999)


def test_status_rows_show_only_stored_ids():
    t1, i1 = seed_item(company="Acme", domain="acme.com")
    t2, i2 = seed_item(company="Beta", domain="beta.io")
    state.approve(i1)
    with db.transaction() as conn:
        conn.execute("INSERT INTO messages (draft_id, gmail_message_id, thread_id, send_status, direction)"
                     " VALUES (?, 'gm123', 'th1', 'sent', 'out')", (i1,))
    rows = {r.target_id: r for r in state.status_rows()}
    assert rows[t1].state == "approved" and rows[t1].gmail_message_id == "gm123"
    assert rows[t1].item_no == i1 and rows[t1].person == "Priya Raman" and rows[t1].confidence == "high"
    assert rows[t2].gmail_message_id is None and rows[t2].calendar_event_id is None
    assert rows[t2].company == "Beta"


def test_status_rows_updated_at_is_user_local_time(monkeypatch):
    monkeypatch.setattr(db, "utcnow", lambda: utc(2026, 12, 5, 12, 9))     # 04:09 in Los Angeles
    t1, _ = seed_item()
    (row,) = [r for r in state.status_rows() if r.target_id == t1]
    assert row.updated_at == utc(2026, 12, 5, 12, 9)                          # same instant
    assert f"{row.updated_at:%b %d %H:%M}" == "Dec 05 04:09"                  # what the status card prints
