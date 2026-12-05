from __future__ import annotations

import sqlite3

import pytest

import db
from contracts import ColdProofError, DomainInfo, EmailResult, RemovedClaim, TeamNews
from tests.fakes import make_checked_draft, make_ledger, make_person, make_role


def _insert_target(role=None) -> int:
    target_id = db.insert_target(role or make_role())
    with db.transaction() as conn:   # test shortcut; production code moves state only via concierge.state
        conn.execute("UPDATE targets SET state = 'awaiting_review' WHERE id = ?", (target_id,))
    return target_id


def test_connection_settings():
    conn = db.get_conn()
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert isinstance(conn.execute("SELECT 1 AS x").fetchone(), sqlite3.Row)


def test_ledger_round_trip():
    ledger = make_ledger()
    db.save_ledger(ledger)
    assert db.load_ledger() == ledger
    assert db.get_profile().github_user == "demo-user"
    # a second build replaces, never appends
    db.save_ledger(ledger)
    assert len(db.load_ledger().items) == 1


def test_profile_partial_update():
    db.save_profile(github_user="octo", resume_text="Python, Go")
    db.save_profile(asi_sender="agent1qxyz")
    p = db.get_profile()
    assert (p.github_user, p.resume_text, p.asi_sender) == ("octo", "Python, Go", "agent1qxyz")


def test_review_item_round_trip():
    role = make_role(team_news=TeamNews(title="Acme ships v2", url="https://acme.com/blog/v2",
                                        published_at=None, summary="New queue"))
    target_id = _insert_target(role)
    person = make_person(variants=["Priya Raman", "Pri Raman"])
    (contact_id,) = db.save_people(target_id, [person])
    email = EmailResult(address="priya.raman@acme.com", origin="generated", source_url=None, format="first.last",
                        format_support=4, check_result="valid", confidence="high", reason="mailbox check passed")
    email_id = db.save_email(contact_id, email)
    fallback = EmailResult(address="jobs@acme.com", origin="found_on_page", source_url="https://acme.com/careers",
                           format=None, check_result="not_checked", confidence="high", reason="published")
    draft = make_checked_draft().model_copy(update={
        "removed_claims": [RemovedClaim(text="expert in Kubernetes", reason="no evidence")],
        "citations": {"ev_1": "https://github.com/x"}})
    item_no = db.save_draft(target_id, email_id, draft, warnings=["Person not confirmed"],
                            recruiting_fallback=fallback)

    item = db.get_review_item(item_no)
    assert item.item_no == item_no and item.target_id == target_id
    assert item.role == role
    assert item.person == person
    assert item.email == email
    assert item.recruiting_fallback == fallback
    assert item.draft == draft
    assert item.warnings == ["Person not confirmed"]
    assert item.state == "awaiting_review"


def test_draft_without_email_keeps_person():
    target_id = _insert_target()
    (contact_id,) = db.save_people(target_id, [make_person()])
    item_no = db.save_draft(target_id, None, make_checked_draft(), contact_id=contact_id)
    item = db.get_review_item(item_no)
    assert item.email is None and item.person.full_name == "Priya Raman"
    # reply drafts inherit the person of the target's initial draft
    reply_no = db.save_draft(target_id, None, make_checked_draft(), kind="reply", in_reply_to="m1")
    assert db.get_review_item(reply_no).person.full_name == "Priya Raman"


def test_unknown_item_and_supersede():
    with pytest.raises(ColdProofError) as exc:
        db.get_review_item(99)
    assert exc.value.code == "UNKNOWN_ITEM"
    target_id = _insert_target()
    (contact_id,) = db.save_people(target_id, [make_person()])
    item_no = db.save_draft(target_id, None, make_checked_draft(), contact_id=contact_id)
    db.supersede_draft(item_no)
    assert db.fetchone("SELECT superseded FROM drafts WHERE id = ?", (item_no,))["superseded"] == 1
    with pytest.raises(ColdProofError):
        db.supersede_draft(12345)


def test_foreign_keys_reject_orphans():
    with pytest.raises(sqlite3.IntegrityError):
        db.save_people(999, [make_person()])
    with pytest.raises(sqlite3.IntegrityError):
        db.save_email(999, EmailResult(address="a@b.com", origin="generated", source_url=None, format=None,
                                       check_result="not_checked", confidence="low", reason=""))


def test_transaction_rolls_back():
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.audit("test", "inside")
            raise RuntimeError("boom")
    assert db.fetchone("SELECT COUNT(*) AS n FROM audit")["n"] == 0


def test_find_target_by_url_and_domain_and_suppression():
    target_id = _insert_target()
    assert db.find_target_by_url("https://boards.greenhouse.io/acme/jobs/1001") == target_id
    assert db.find_target_by_url("https://nope") is None

    db.save_domain(DomainInfo(domain="Acme.com", mx_host="mx.acme.com", format="flast", format_support=3,
                              is_catch_all=False))
    db.bump_domain("acme.com", "bounces")
    assert db.get_domain("acme.com") == DomainInfo(domain="acme.com", mx_host="mx.acme.com", format="flast",
                                                   format_support=3, is_catch_all=False)
    assert db.fetchone("SELECT bounces FROM domains WHERE domain='acme.com'")["bounces"] == 1

    assert not db.is_suppressed("priya@acme.com")
    db.add_suppression("Priya@Acme.com", "acme.com", "stop reply")
    assert db.is_suppressed("priya@acme.com")
    assert db.is_suppressed("someone.else@acme.com")       # whole domain
    assert db.is_suppressed(domain="acme.com")
    assert not db.is_suppressed("x@other.com")


def test_audit_and_provenance():
    db.audit("pratham", "unit", {"k": 1})
    row = db.fetchone("SELECT actor, action, detail_json FROM audit")
    assert (row["actor"], row["action"], row["detail_json"]) == ("pratham", "unit", '{"k": 1}')
    db.record_provenance("A@acme.com", "generated", None)
    db.record_provenance("a@acme.com", "generated", None)      # idempotent
    assert db.has_provenance("a@ACME.com")
    assert db.fetchone("SELECT COUNT(*) AS n FROM address_provenance")["n"] == 1


def test_one_outbound_message_row_per_draft():
    target_id = _insert_target()
    (contact_id,) = db.save_people(target_id, [make_person()])
    item_no = db.save_draft(target_id, None, make_checked_draft(), contact_id=contact_id)
    with db.transaction() as conn:
        conn.execute("INSERT INTO messages (draft_id, direction, send_status) VALUES (?, 'out', 'sending')",
                     (item_no,))
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:
            conn.execute("INSERT INTO messages (draft_id, direction, send_status) VALUES (?, 'out', 'sending')",
                         (item_no,))
