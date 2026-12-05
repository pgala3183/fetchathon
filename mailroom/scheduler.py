"""Reply monitoring, called by the agent every 30 s (owner: Pratham).

    tick() -> list[ReplyNotice]

Each tick: poll Gmail for new messages on our threads, store them, and
- bounce        -> outbound row `bounced`, domain bounce count +1, notice (state unchanged; never "delivered")
- reply         -> stored, classified by Naman's replies.classify; target `sent` -> `replied`
                   (an auto-reply is stored and shown but does not count as a reply)
- stop / not_hiring -> target `stopped`, address + domain suppressed forever, pending drafts withdrawn,
                   no draft is ever written for this target again
- wants_chat / wants_resume / wrong_person -> draft a response (wants_chat gets 3 free calendar slots),
                   run the claim checker, save it as a reply draft awaiting `approve N`
- follow-up timer: `sent`, no real reply after FOLLOWUP_AFTER_BUSINESS_DAYS business days, no follow-up yet
                   -> one follow-up draft awaiting `approve N`, then never again
Ticks never overlap: a tick that starts while another runs returns [].
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, timedelta
from typing import Any, Optional, Protocol

import db
import settings
from concierge import state
from contracts import (
    CheckedDraft,
    ColdProofError,
    DraftRaw,
    LedgerResult,
    ReplyClassification,
    ReplyEvent,
    ReplyLabel,
    ReplyNotice,
    RoleInfo,
    Slot,
)
from mailroom import calendar, gmail

log = logging.getLogger("coldproof.scheduler")

EXCERPT_CHARS = 300


class ReplyBrain(Protocol):
    """The LLM half of reply handling (Naman: mailroom/replies.py and writer/checker.py)."""

    async def classify(self, reply: ReplyEvent) -> ReplyClassification: ...
    async def draft_response(self, reply: ReplyEvent, label: ReplyLabel, slots: list[Slot]) -> DraftRaw: ...
    async def draft_followup(self, target_id: int) -> DraftRaw: ...
    def check(self, raw: DraftRaw, ledger: LedgerResult, role: RoleInfo) -> CheckedDraft: ...


def _naman(module: str, name: str) -> Any:
    import importlib
    fn = getattr(importlib.import_module(module), name, None)
    if fn is None:
        raise ColdProofError("reply", "LLM_UNAVAILABLE", f"{module}.{name} isn't available yet.")
    return fn


class TeamBrain:
    """Default ReplyBrain: calls Naman's functions, resolved at call time."""

    async def classify(self, reply: ReplyEvent) -> ReplyClassification:
        return await _naman("mailroom.replies", "classify")(reply)

    async def draft_response(self, reply: ReplyEvent, label: ReplyLabel, slots: list[Slot]) -> DraftRaw:
        return await _naman("mailroom.replies", "draft_response")(reply, label, slots)

    async def draft_followup(self, target_id: int) -> DraftRaw:
        return await _naman("mailroom.replies", "draft_followup")(target_id)

    def check(self, raw: DraftRaw, ledger: LedgerResult, role: RoleInfo) -> CheckedDraft:
        return _naman("writer.checker", "check")(raw, ledger, role)


_tick_lock = asyncio.Lock()


async def tick(*, brain: Optional[ReplyBrain] = None, gmail_service: Any = None,
               calendar_service: Any = None) -> list[ReplyNotice]:
    if _tick_lock.locked():
        return []
    async with _tick_lock:
        brain = brain or TeamBrain()
        polled = await gmail.poll_inbox(service=gmail_service)
        notices: list[ReplyNotice] = []
        for bounce in polled.bounces:
            notices += _handle_bounce(bounce)
        for reply in polled.replies:
            notices += await _handle_reply(reply, brain, calendar_service)
        notices += await _followups_due(brain)
        return notices


# ---------- helpers ----------
def _context(draft_id: int) -> Any:
    return db.fetchone(
        "SELECT d.target_id, d.email_id, e.address, t.domain, t.company FROM drafts d"
        " JOIN targets t ON t.id = d.target_id LEFT JOIN emails e ON e.id = d.email_id WHERE d.id = ?",
        (draft_id,))


def _store_inbound(gmail_id: str, thread_id: str, draft_id: int, body: str, received_iso: str,
                   classification: Optional[str] = None) -> bool:
    """Insert an inbound message once; False if it was already stored (dedupe across ticks)."""
    with db.transaction() as conn:
        if conn.execute("SELECT 1 FROM messages WHERE gmail_message_id = ?", (gmail_id,)).fetchone():
            return False
        conn.execute("INSERT INTO messages (draft_id, gmail_message_id, thread_id, direction, classification,"
                     " body_text, sent_at) VALUES (?, ?, ?, 'in', ?, ?, ?)",
                     (draft_id, gmail_id, thread_id, classification, body, received_iso))
    return True


def _empty_ledger() -> LedgerResult:
    return LedgerResult(github_user="", items=[], unproven_resume_skills=[], repos_scanned=0)


def _notice(kind: str, ctx: Any, excerpt: str, *, from_addr: Optional[str] = None,
            classification: Optional[ReplyClassification] = None, item_no: Optional[int] = None,
            draft: Optional[CheckedDraft] = None, slots: Optional[list[Slot]] = None) -> ReplyNotice:
    return ReplyNotice(kind=kind, target_id=ctx["target_id"], company=ctx["company"] or "", from_addr=from_addr,
                       excerpt=excerpt[:EXCERPT_CHARS], classification=classification, item_no=item_no,
                       draft=draft, slots=slots or [], state=db.get_target_state(ctx["target_id"]))


# ---------- bounces ----------
def _handle_bounce(b: gmail.Bounce) -> list[ReplyNotice]:
    ctx = _context(b.draft_id)
    if ctx is None or not _store_inbound(b.gmail_message_id, b.thread_id, b.draft_id, b.reason,
                                         db.iso(b.received_at), classification="bounce"):
        return []
    out = db.fetchone("SELECT recipient FROM messages WHERE draft_id = ? AND direction = 'out'", (b.draft_id,))
    with db.transaction() as conn:
        conn.execute("UPDATE messages SET send_status = 'bounced' WHERE draft_id = ? AND direction = 'out'",
                     (b.draft_id,))
    if out and ctx["address"] and out["recipient"] == ctx["address"]:   # a demo-inbox bounce says nothing about the company
        db.bump_domain(ctx["domain"], "bounces")
    db.audit("gmail", "bounce", {"draft_id": b.draft_id, "gmail_message_id": b.gmail_message_id})
    return [_notice("bounce", ctx, b.reason or "The message bounced.", from_addr=b.from_addr)]


# ---------- replies ----------
async def _handle_reply(reply: ReplyEvent, brain: ReplyBrain, calendar_service: Any) -> list[ReplyNotice]:
    ctx = _context(reply.draft_id)
    if ctx is None or not _store_inbound(reply.gmail_message_id, reply.thread_id, reply.draft_id,
                                         reply.body_text, db.iso(reply.received_at)):
        return []
    target_id = ctx["target_id"]
    db.audit("gmail", "reply_received", {"target_id": target_id, "gmail_message_id": reply.gmail_message_id})

    try:
        cls: Optional[ReplyClassification] = await brain.classify(reply)
    except ColdProofError as exc:
        log.warning("classify failed", extra={"target_id": target_id, "code": exc.code})
        cls = None
    if cls is not None:
        with db.transaction() as conn:
            conn.execute("UPDATE messages SET classification = ? WHERE gmail_message_id = ?",
                         (cls.label, reply.gmail_message_id))

    if (cls is None or cls.label != "auto_reply") and db.get_target_state(target_id) == "sent":
        state.transition(target_id, "replied", actor="gmail", detail={"gmail_message_id": reply.gmail_message_id})
        db.bump_domain(ctx["domain"], "replies")

    def notice(**kw: Any) -> list[ReplyNotice]:
        return [_notice("reply", ctx, reply.body_text, from_addr=reply.from_addr, classification=cls, **kw)]

    if cls is None:
        return notice()
    if cls.label in ("stop", "not_hiring"):
        _stop(ctx, reply, cls.label)
        return notice()
    if (cls.label == "auto_reply" or db.is_suppressed(ctx["address"], ctx["domain"])
            or db.get_target_state(target_id) != "replied"):
        return notice()

    slots: list[Slot] = []
    if cls.label == "wants_chat":
        try:
            slots = await calendar.free_slots(3, service=calendar_service)
        except ColdProofError as exc:
            log.warning("free_slots failed", extra={"target_id": target_id, "code": exc.code})
    try:
        raw = await brain.draft_response(reply, cls.label, slots)
        checked = brain.check(raw, db.load_ledger() or _empty_ledger(), db.get_role(target_id))
    except ColdProofError as exc:
        log.warning("reply draft failed", extra={"target_id": target_id, "code": exc.code})
        return notice()
    meta: dict[str, Any] = {"label": cls.label}
    if slots:
        meta["slot"] = slots[0].model_dump(mode="json")
        meta["slots"] = [s.model_dump(mode="json") for s in slots]
    item_no = db.save_draft(target_id, ctx["email_id"], checked, kind="reply", in_reply_to=reply.gmail_message_id,
                            meta=meta)
    return notice(item_no=item_no, draft=checked, slots=slots)


def _stop(ctx: Any, reply: ReplyEvent, label: str) -> None:
    """Decline or opt-out: stopped + suppressed forever + nothing pending can be approved."""
    target_id = ctx["target_id"]
    if state.can_transition(db.get_target_state(target_id), "stopped"):
        state.transition(target_id, "stopped", actor="gmail", detail={"reason": label})
    if ctx["address"]:
        db.add_suppression(ctx["address"], ctx["domain"], label)
    sender_domain = reply.from_addr.rsplit("@", 1)[-1]
    if sender_domain == ctx["domain"] or sender_domain.endswith("." + ctx["domain"]):
        db.add_suppression(reply.from_addr, ctx["domain"], label)
    with db.transaction() as conn:
        conn.execute("UPDATE drafts SET superseded = 1 WHERE target_id = ? AND approved = 0 AND skipped = 0",
                     (target_id,))
    db.audit("gmail", "suppress", {"target_id": target_id, "domain": ctx["domain"], "reason": label})


# ---------- follow-ups ----------
def business_days_between(start: date, end: date) -> int:
    """Weekdays after `start`, up to and including `end`."""
    days, d = 0, start
    while d < end:
        d += timedelta(days=1)
        days += d.weekday() < 5
    return days


_FOLLOWUP_SQL = """
SELECT t.id AS target_id, t.company, t.domain, d.email_id, e.address, m.sent_at
FROM targets t
JOIN drafts d ON d.target_id = t.id AND d.kind = 'initial' AND d.approved = 1
JOIN messages m ON m.draft_id = d.id AND m.direction = 'out' AND m.send_status = 'sent'
LEFT JOIN emails e ON e.id = d.email_id
WHERE t.state = 'sent'
  AND NOT EXISTS (SELECT 1 FROM drafts f WHERE f.target_id = t.id AND f.kind = 'followup')
  AND NOT EXISTS (SELECT 1 FROM messages i JOIN drafts di ON di.id = i.draft_id
                  WHERE di.target_id = t.id AND i.direction = 'in'
                    AND COALESCE(i.classification, '') NOT IN ('auto_reply', 'bounce'))
"""


async def _followups_due(brain: ReplyBrain) -> list[ReplyNotice]:
    wait = settings.followup_after_business_days()
    tz = settings.user_timezone()
    today = db.utcnow().astimezone(tz).date()
    notices: list[ReplyNotice] = []
    for row in db.fetchall(_FOLLOWUP_SQL):
        sent_day = db.parse_iso(row["sent_at"]).astimezone(tz).date()
        if business_days_between(sent_day, today) < wait or db.is_suppressed(row["address"], row["domain"]):
            continue
        target_id = row["target_id"]
        try:
            raw = await brain.draft_followup(target_id)
            checked = brain.check(raw, db.load_ledger() or _empty_ledger(), db.get_role(target_id))
        except ColdProofError as exc:
            log.warning("follow-up draft failed", extra={"target_id": target_id, "code": exc.code})
            continue
        item_no = db.save_draft(target_id, row["email_id"], checked, kind="followup")
        db.audit("scheduler", "followup_drafted", {"target_id": target_id, "item_no": item_no})
        notices.append(_notice("followup_due", row, f"No reply after {wait} business days.", item_no=item_no,
                               draft=checked))
    return notices
