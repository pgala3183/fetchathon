"""Target state machine, approval gate, limits and status (owner: Pratham).

Only this module writes `targets.state`. Every transition, approval and refusal writes an audit row.

    new -> researched -> contact_found -> drafted -> awaiting_review -> approved -> sent -> replied
        -> chat_booked | closed
    any pre-send state -> failed          (pipeline error; retry by running new_target again)
    awaiting_review -> skipped
    sent | replied -> stopped             (decline / opt-out; terminal; address + domain suppressed)

Approval and limit rules (`approve`), checked inside ONE `BEGIN IMMEDIATE` transaction:

| Rule              | Check                                                     | Refusal message |
| ----------------- | --------------------------------------------------------- | --------------- |
| Explicit approval | `approve N` typed by the user (regex in intents.py)       | -               |
| Item exists       | draft id exists, not superseded / skipped                 | "There's no item N. Type status to see your items." |
| Daily cap         | <= MAX_EMAILS_PER_DAY initial approvals per local day     | "Daily limit reached: 5 new emails today. Try again tomorrow." |
| One per company   | no other active target on the same domain                 | "You've already contacted someone at acme.com. ColdProof sends one email per company." |
| One follow-up     | <= 1 approved follow-up per target                        | "ColdProof sends one follow-up per person, and that's been used." |
| Suppression       | address / domain not suppressed                           | "Acme asked not to be contacted, so ColdProof won't email them again." |

`approve` raises ColdProofError(UNKNOWN_ITEM) only when no draft with that number exists at all (there
is no target, so no honest state to return); every other refusal is `ApprovalResult(ok=False)`.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any, Optional

import db
import settings
from contracts import ApprovalResult, ColdProofError, RoleInfo, StatusRow, TargetState

PRE_SEND: frozenset[TargetState] = frozenset(
    {"new", "researched", "contact_found", "drafted", "awaiting_review", "approved"})

ALLOWED: dict[TargetState, frozenset[TargetState]] = {
    "new": frozenset({"researched", "failed"}),
    "researched": frozenset({"contact_found", "failed"}),
    "contact_found": frozenset({"drafted", "failed"}),
    "drafted": frozenset({"awaiting_review", "failed"}),
    "awaiting_review": frozenset({"approved", "skipped", "failed"}),
    "approved": frozenset({"sent", "failed"}),
    "sent": frozenset({"replied", "stopped"}),
    "replied": frozenset({"chat_booked", "closed", "stopped"}),
    "chat_booked": frozenset(),
    "closed": frozenset(),
    "skipped": frozenset(),
    "stopped": frozenset(),
    "failed": frozenset(),
}

ACTIVE_CONTACTED: tuple[TargetState, ...] = ("approved", "sent", "replied", "chat_booked")


def can_transition(current: TargetState, new_state: TargetState) -> bool:
    return new_state in ALLOWED.get(current, frozenset())


def create_target(role: RoleInfo) -> int:
    """New target in state `new`; returns its id."""
    target_id = db.insert_target(role)
    db.audit("system", "create_target", {"target_id": target_id, "company": role.company, "domain": role.domain})
    return target_id


def transition(target_id: int, new_state: TargetState, actor: str = "system",
               detail: Optional[dict[str, Any]] = None) -> None:
    """Move a target to `new_state`; raises ILLEGAL_TRANSITION for anything the diagram doesn't allow."""
    with db.transaction() as conn:
        row = conn.execute("SELECT state FROM targets WHERE id = ?", (target_id,)).fetchone()
        if row is None:
            raise ColdProofError("card", "UNKNOWN_ITEM", f"There's no target {target_id}.")
        current: TargetState = row["state"]
        if not can_transition(current, new_state):
            raise ColdProofError("card", "ILLEGAL_TRANSITION",
                                 f"Target {target_id} can't go from {current} to {new_state}.")
        conn.execute("UPDATE targets SET state = ?, updated_at = ? WHERE id = ?",
                     (new_state, db.now_iso(), target_id))
        db.audit(actor, "transition", {"target_id": target_id, "from": current, "to": new_state, **(detail or {})})


def _local_day_bounds_utc() -> tuple[str, str]:
    tz = settings.user_timezone()
    today = db.utcnow().astimezone(tz).date()
    start = datetime.combine(today, time.min, tzinfo=tz)
    return db.iso(start), db.iso(start + timedelta(days=1))


def _refuse(item_no: int, state: TargetState, message: str, rule: str) -> ApprovalResult:
    db.audit("user", "approve_refused", {"item_no": item_no, "rule": rule, "message": message})
    return ApprovalResult(ok=False, item_no=item_no, state=state, message=message)


def approve(item_no: int) -> ApprovalResult:
    """Record the user's explicit `approve N`. Idempotent: approving twice never counts twice."""
    with db.transaction() as conn:
        d = conn.execute(
            "SELECT d.id, d.kind, d.approved, d.skipped, d.superseded, d.target_id, e.address,"
            " t.state, t.domain, t.company FROM drafts d JOIN targets t ON t.id = d.target_id"
            " LEFT JOIN emails e ON e.id = d.email_id WHERE d.id = ?", (item_no,)).fetchone()
        if d is None:
            raise db.unknown_item(item_no)
        state: TargetState = d["state"]
        if d["superseded"] or d["skipped"]:
            return _refuse(item_no, state, f"There's no item {item_no}. Type status to see your items.",
                           "item_exists")
        if d["approved"]:
            return ApprovalResult(ok=True, item_no=item_no, state=state,
                                  message=f"Item {item_no} was already approved.")
        if not d["address"]:
            return _refuse(item_no, state, f"Item {item_no} has no email address to send to.", "address")
        if db.is_suppressed(d["address"], d["domain"]):
            return _refuse(item_no, state,
                           f"{d['company']} asked not to be contacted, so ColdProof won't email them again.",
                           "suppression")

        kind = d["kind"]
        if kind == "initial":
            if state != "awaiting_review":
                return _refuse(item_no, state, f"Item {item_no} isn't waiting for review (it's {state}).",
                               "state")
            limit = settings.max_emails_per_day()
            start, end = _local_day_bounds_utc()
            used = conn.execute(
                "SELECT COUNT(*) FROM drafts WHERE kind = 'initial' AND approved = 1"
                " AND approved_at >= ? AND approved_at < ?", (start, end)).fetchone()[0]
            if used >= limit:
                return _refuse(item_no, state,
                               f"Daily limit reached: {limit} new emails today. Try again tomorrow.", "daily_cap")
            marks = ",".join("?" * len(ACTIVE_CONTACTED))
            other = conn.execute(
                f"SELECT 1 FROM targets WHERE domain = ? AND id != ? AND state IN ({marks}) LIMIT 1",
                (d["domain"], d["target_id"], *ACTIVE_CONTACTED)).fetchone()
            if other:
                return _refuse(item_no, state,
                               f"You've already contacted someone at {d['domain']}. "
                               "ColdProof sends one email per company.", "one_per_company")
        elif kind == "followup":
            if state != "sent":
                return _refuse(item_no, state,
                               f"Item {item_no} is a follow-up, but this target is {state}, not waiting on a reply.",
                               "state")
            used = conn.execute("SELECT 1 FROM drafts WHERE target_id = ? AND kind = 'followup' AND approved = 1",
                                (d["target_id"],)).fetchone()
            if used:
                return _refuse(item_no, state,
                               "ColdProof sends one follow-up per person, and that's been used.", "one_followup")
        elif kind == "reply":
            if state != "replied":
                return _refuse(item_no, state,
                               f"Item {item_no} answers a reply, but this target is {state}.", "state")

        conn.execute("UPDATE drafts SET approved = 1, approved_at = ? WHERE id = ?", (db.now_iso(), item_no))
        if kind == "initial":
            transition(d["target_id"], "approved", actor="user", detail={"item_no": item_no})
            state = "approved"
        db.audit("user", "approve", {"item_no": item_no, "kind": kind, "target_id": d["target_id"]})
        return ApprovalResult(ok=True, item_no=item_no, state=state, message=f"Item {item_no} approved.")


def skip(item_no: int) -> ApprovalResult:
    """`skip N`: an initial draft skips its target; a reply/follow-up draft is just set aside."""
    with db.transaction() as conn:
        d = conn.execute("SELECT d.kind, d.approved, d.skipped, d.superseded, d.target_id, t.state FROM drafts d"
                         " JOIN targets t ON t.id = d.target_id WHERE d.id = ?", (item_no,)).fetchone()
        if d is None:
            raise db.unknown_item(item_no)
        state: TargetState = d["state"]
        if d["superseded"]:
            return _refuse(item_no, state, f"There's no item {item_no}. Type status to see your items.",
                           "item_exists")
        if d["skipped"]:
            return ApprovalResult(ok=True, item_no=item_no, state=state, message=f"Item {item_no} was already skipped.")
        if d["approved"]:
            return _refuse(item_no, state, f"Item {item_no} is already approved, so it can't be skipped.",
                           "approved")
        if d["kind"] == "initial" and state != "awaiting_review":
            return _refuse(item_no, state, f"Item {item_no} isn't waiting for review (it's {state}).", "state")
        conn.execute("UPDATE drafts SET skipped = 1 WHERE id = ?", (item_no,))
        if d["kind"] == "initial":
            transition(d["target_id"], "skipped", actor="user", detail={"item_no": item_no})
            state = "skipped"
        db.audit("user", "skip", {"item_no": item_no, "kind": d["kind"]})
        return ApprovalResult(ok=True, item_no=item_no, state=state, message=f"Item {item_no} skipped.")


_STATUS_SQL = """
SELECT t.id AS target_id, t.company, t.role_title, t.state, t.updated_at,
  (SELECT d.id FROM drafts d WHERE d.target_id = t.id AND d.superseded = 0 AND d.skipped = 0
     ORDER BY d.id DESC LIMIT 1) AS item_no,
  (SELECT c.full_name FROM drafts d JOIN contacts c ON c.id = d.contact_id
     WHERE d.target_id = t.id ORDER BY d.superseded, d.id DESC LIMIT 1) AS person,
  (SELECT e.confidence FROM drafts d JOIN emails e ON e.id = d.email_id
     WHERE d.target_id = t.id ORDER BY d.superseded, d.id DESC LIMIT 1) AS confidence,
  (SELECT m.gmail_message_id FROM messages m JOIN drafts d ON d.id = m.draft_id
     WHERE d.target_id = t.id AND m.direction = 'out' AND m.gmail_message_id IS NOT NULL
     ORDER BY m.id DESC LIMIT 1) AS gmail_message_id,
  (SELECT ce.google_event_id FROM calendar_events ce WHERE ce.target_id = t.id
     ORDER BY ce.id DESC LIMIT 1) AS calendar_event_id
FROM targets t ORDER BY t.updated_at DESC, t.id DESC
"""


def status_rows() -> list[StatusRow]:
    """One row per target, most recently updated first. IDs appear only if they were really stored.

    `updated_at` is in USER_TIMEZONE (same instant as the stored UTC value), so a card that formats it
    directly shows the user's local time.
    """
    tz = settings.user_timezone()
    return [
        StatusRow(item_no=r["item_no"], target_id=r["target_id"], company=r["company"] or "",
                  role_title=r["role_title"] or "", person=r["person"], confidence=r["confidence"],
                  state=r["state"], gmail_message_id=r["gmail_message_id"],
                  calendar_event_id=r["calendar_event_id"], updated_at=db.parse_iso(r["updated_at"]).astimezone(tz))
        for r in db.fetchall(_STATUS_SQL)
    ]
