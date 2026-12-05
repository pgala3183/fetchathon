"""Gmail execution: approved sends and reply polling (owner: Pratham).

    send_approved(item_no) -> SendResult   the ONLY function that sends email
    execute(item_no) -> SendOutcome        send + state transition (+ calendar hold for an approved wants_chat reply)
    poll_replies() -> list[ReplyEvent]     new inbound messages on threads we started

Rules this module enforces:
- Nothing is sent unless the draft row says `approved=1` (the Gmail client is not even built otherwise).
- At most one outbound message row per draft (DB unique index). A row stuck in `sending` is never resent
  automatically: the user is told to check their Sent folder.
- The address guard runs again right before sending; suppressed addresses/domains are refused.
- DEMO_MODE=true sends everything to DEMO_INBOX, with the real recipient masked in the subject.
- "sent" is reported only with the message ID Gmail returned. Gmail accepting a message is all we know:
  never "delivered", "read" or "opened".
"""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import socket
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any, Optional

import httplib2
from googleapiclient.errors import HttpError

import db
import settings
from concierge import state
from contracts import ColdProofError, ReplyEvent, SendOutcome, SendResult, Slot
from finder import guard
from mailroom import calendar, google_api
from scout.ats import html_to_text

log = logging.getLogger("coldproof.gmail")

SEND_TIMEOUT_S = 20.0
POLL_WINDOW_DAYS = 14
CHECK_SENT = "check your Gmail Sent folder before trying again"

_inflight: set[int] = set()        # items being sent right now (claimed row, Gmail call not finished)
_workers: set[int] = set()         # items whose Gmail call runs in a worker thread; the thread clears both
_inflight_lock = threading.Lock()


def _service(service: Any) -> Any:
    return service if service is not None else google_api.build_service("gmail", "v1", "send")


def _result(item_no: int, status: str, *, error: Optional[str] = None, gmail_message_id: Optional[str] = None,
            thread_id: Optional[str] = None, recipient: Optional[str] = None, demo: bool = False) -> SendResult:
    return SendResult(status=status, item_no=item_no, gmail_message_id=gmail_message_id, thread_id=thread_id,
                      recipient_actual=recipient, demo_redirected=demo, error=error)


def _refuse(item_no: int, message: str, rule: str) -> SendResult:
    db.audit("gmail", "send_refused", {"item_no": item_no, "rule": rule, "message": message})
    return _result(item_no, "refused", error=message)


def _headers(message: dict[str, Any]) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in (message.get("payload") or {}).get("headers") or []}


def _set_status(item_no: int, status: str, **fields: Any) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in ("send_status", *fields))
    with db.transaction() as conn:
        conn.execute(f"UPDATE messages SET {sets} WHERE draft_id = :item_no AND direction = 'out'",
                     {"send_status": status, "item_no": item_no, **fields})


def _parent(item_no: int, kind: str, target_id: int, in_reply_to: Optional[str]) -> Optional[tuple[str, str]]:
    """(parent gmail message id, thread id) that a reply / follow-up continues; None for an initial email."""
    if kind == "reply" and in_reply_to:
        row = db.fetchone("SELECT gmail_message_id, thread_id FROM messages WHERE gmail_message_id = ?",
                          (in_reply_to,))
    elif kind == "followup":
        row = db.fetchone(
            "SELECT m.gmail_message_id, m.thread_id FROM messages m JOIN drafts d ON d.id = m.draft_id"
            " WHERE d.target_id = ? AND d.kind = 'initial' AND m.direction = 'out' AND m.send_status = 'sent'"
            " ORDER BY m.id DESC LIMIT 1", (target_id,))
    else:
        return None
    if row is None or not row["thread_id"]:
        raise ColdProofError("send", "GMAIL_SEND_FAILED",
                             f"Couldn't find the email thread item {item_no} belongs to, so nothing was sent.")
    return row["gmail_message_id"], row["thread_id"]


def _build_raw(to: str, subject: str, body: str, parent_rfc_id: Optional[str]) -> str:
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    if parent_rfc_id:
        msg["In-Reply-To"] = parent_rfc_id
        msg["References"] = parent_rfc_id
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def _send_and_record(svc: Any, item_no: int, body: dict[str, Any], text: str) -> dict[str, Any]:
    """Runs in a worker thread. Records the outcome itself, so a reply that arrives after we stopped
    waiting still lands in the DB as `sent` with its real message ID."""
    try:
        response = svc.users().messages().send(userId="me", body=body).execute() or {}
        if response.get("id"):
            _set_status(item_no, "sent", gmail_message_id=response["id"], thread_id=response.get("threadId"),
                        sent_at=db.now_iso(), body_text=text)
            db.audit("gmail", "send", {"item_no": item_no, "gmail_message_id": response["id"]})
        return response
    finally:
        with _inflight_lock:
            _workers.discard(item_no)
            _inflight.discard(item_no)


def _start_worker(item_no: int, fn: Any, *args: Any) -> "asyncio.Future[Any]":
    """Run a blocking Gmail call on its own thread. Unlike a thread-pool job, it can't be cancelled before it
    starts, so a timeout on our side never leaves a send that silently didn't happen."""
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    def deliver(setter: str, value: Any) -> None:
        if not future.done():
            getattr(future, setter)(value)

    def run() -> None:
        try:
            outcome: tuple[str, Any] = ("set_result", fn(*args))
        except BaseException as exc:  # handed to the awaiting coroutine, not swallowed
            outcome = ("set_exception", exc)
        try:
            loop.call_soon_threadsafe(deliver, *outcome)
        except RuntimeError:
            log.warning("send finished after the event loop closed", extra={"item_no": item_no})

    threading.Thread(target=run, name=f"gmail-send-{item_no}", daemon=True).start()
    return future


async def send_approved(item_no: int, *, service: Any = None) -> SendResult:
    """Send one approved draft. Idempotent: a second call returns the first result and never re-sends."""
    d = db.fetchone(
        "SELECT d.id, d.kind, d.subject, d.body, d.approved, d.superseded, d.skipped, d.in_reply_to, d.target_id,"
        " e.address, t.domain, t.company FROM drafts d JOIN targets t ON t.id = d.target_id"
        " LEFT JOIN emails e ON e.id = d.email_id WHERE d.id = ?", (item_no,))
    if d is None:
        return _refuse(item_no, f"There's no item {item_no}. Type status to see your items.", "UNKNOWN_ITEM")
    if not d["approved"]:
        return _refuse(item_no, f"Item {item_no} isn't approved yet. Type approve {item_no} to send it.", "NOT_APPROVED")
    if d["superseded"] or d["skipped"]:
        return _refuse(item_no, f"Item {item_no} was replaced or skipped, so it won't be sent.", "UNKNOWN_ITEM")
    if not settings.send_enabled():
        return _refuse(item_no, "Sending is turned off; your draft is approved and saved.", "SEND_ENABLED")
    address = (d["address"] or "").lower()
    if not address:
        return _refuse(item_no, f"Item {item_no} has no email address to send to.", "NO_ADDRESS")
    try:
        guard.assert_address_allowed(address)
    except ColdProofError as exc:
        return _refuse(item_no, exc.user_message, exc.code)
    if db.is_suppressed(address, d["domain"]):
        return _refuse(item_no, f"{d['company']} asked not to be contacted, so ColdProof won't email them again.",
                       "SUPPRESSED")

    demo = settings.demo_mode()
    recipient, subject = address, d["subject"] or ""
    if demo:
        recipient = settings.demo_inbox()
        if not recipient:
            return _refuse(item_no, "Demo mode is on but DEMO_INBOX isn't set, so nothing was sent.", "DEMO_INBOX")

    # Idempotency: claim the single outbound row for this draft.
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM messages WHERE draft_id = ? AND direction = 'out'", (item_no,)).fetchone()
        if row is not None:
            status = row["send_status"]
            if status == "sent":
                return _result(item_no, "sent", gmail_message_id=row["gmail_message_id"], thread_id=row["thread_id"],
                               recipient=row["recipient"], demo=row["recipient"] != address)
            if status == "bounced":
                return _refuse(item_no, f"Item {item_no} was sent (Gmail ID {row['gmail_message_id']}) and bounced.",
                               "BOUNCED")
            if status == "sending":
                with _inflight_lock:
                    busy = item_no in _inflight
                if busy:
                    return _refuse(item_no, f"Item {item_no} is being sent right now.", "IN_FLIGHT")
                return _result(item_no, "failed", recipient=row["recipient"],
                               error=f"A previous send of item {item_no} may have gone out; {CHECK_SENT}.")
            conn.execute("UPDATE messages SET send_status = 'sending', recipient = ? WHERE id = ?",
                         (recipient, row["id"]))       # an earlier attempt failed before reaching Gmail: retry
        else:
            conn.execute("INSERT INTO messages (draft_id, direction, send_status, recipient) VALUES (?, 'out', 'sending', ?)",
                         (item_no, recipient))
        with _inflight_lock:
            _inflight.add(item_no)

    try:
        return await _send(item_no, d, address, recipient, subject, demo, service)
    finally:
        with _inflight_lock:
            if item_no not in _workers:      # a still-running Gmail call keeps the item marked busy
                _inflight.discard(item_no)


async def _send(item_no: int, d: Any, address: str, recipient: str, subject: str, demo: bool,
                service: Any) -> SendResult:
    def fail(message: str, *, definite: bool) -> SendResult:
        """definite=True: Gmail never took the message, so a later approve may retry.
        definite=False: it may have gone out; the row stays `sending` and is never resent automatically."""
        if definite:
            _set_status(item_no, "failed")
        db.audit("gmail", "send_failed", {"item_no": item_no, "definite": definite, "error": message})
        return _result(item_no, "failed", recipient=recipient, demo=demo, error=message)

    # Everything before messages.send() is pre-send: any failure there is definite.
    try:
        svc = _service(service)
        parent = _parent(item_no, d["kind"], d["target_id"], d["in_reply_to"])
        rfc_id, thread_id = None, None
        if parent:
            parent_id, thread_id = parent
            meta = await asyncio.to_thread(
                svc.users().messages().get(userId="me", id=parent_id, format="metadata",
                                           metadataHeaders=["Message-ID", "Subject"]).execute)
            headers = _headers(meta)
            rfc_id = headers.get("message-id")
            base = re.sub(r"^(re:\s*)+", "", headers.get("subject") or subject, flags=re.IGNORECASE)
            subject = f"Re: {base}"
        if demo and "[ColdProof demo" not in subject:
            subject = f"[ColdProof demo → would go to {settings.mask_address(address)}] {subject}"
        body: dict[str, Any] = {"raw": _build_raw(recipient, subject, d["body"] or "", rfc_id)}
        if thread_id:
            body["threadId"] = thread_id
    except ColdProofError as exc:
        return fail(exc.user_message, definite=True)
    except HttpError as exc:
        return fail(f"Gmail refused the request ({exc.resp.status}); nothing was sent.", definite=True)
    except (httplib2.ServerNotFoundError, socket.gaierror, ConnectionRefusedError) as exc:
        return fail(f"Couldn't reach Gmail ({type(exc).__name__}); nothing was sent.", definite=True)

    with _inflight_lock:
        _workers.add(item_no)
    try:
        worker = _start_worker(item_no, _send_and_record, svc, item_no, body, d["body"] or "")
        response = await asyncio.wait_for(asyncio.shield(worker), timeout=SEND_TIMEOUT_S)
    except asyncio.TimeoutError:
        return fail(f"Gmail didn't answer within {int(SEND_TIMEOUT_S)} s; the email may have gone out, so "
                    f"{CHECK_SENT}.", definite=False)
    except HttpError as exc:
        status = exc.resp.status
        if 400 <= status < 500:
            if status == 400 and not demo:
                db.bump_domain(d["domain"], "bounces")
            message = ("Gmail sign-in isn't allowed to send; run python scripts/google_auth.py again."
                       if status in (401, 403) else f"Gmail rejected the email ({status}): {exc.reason}")
            return fail(message, definite=True)
        return fail(f"Gmail had a server error ({status}); the email may have gone out, so {CHECK_SENT}.",
                    definite=False)
    except (httplib2.ServerNotFoundError, socket.gaierror, ConnectionRefusedError) as exc:
        return fail(f"Couldn't reach Gmail ({type(exc).__name__}); nothing was sent.", definite=True)
    except OSError as exc:
        return fail(f"The connection to Gmail broke ({type(exc).__name__}); {CHECK_SENT}.", definite=False)

    if not response.get("id"):
        return fail(f"Gmail didn't return a message ID, so this isn't reported as sent; {CHECK_SENT}.",
                    definite=False)
    log.info("sent", extra={"item_no": item_no, "to": settings.log_address(recipient), "demo": demo})
    return _result(item_no, "sent", gmail_message_id=response["id"], thread_id=response.get("threadId"),
                   recipient=recipient, demo=demo)


async def execute(item_no: int, *, service: Any = None, calendar_service: Any = None) -> SendOutcome:
    """Call right after a successful `state.approve(item_no)`: send, then move the target honestly."""
    send = await send_approved(item_no, service=service)
    d = db.fetchone("SELECT kind, target_id, meta_json FROM drafts WHERE id = ?", (item_no,))
    if d is None:
        raise db.unknown_item(item_no)
    target_id, event_id = d["target_id"], None
    current = db.get_target_state(target_id)
    if send.status == "sent":
        if d["kind"] == "initial" and current == "approved":
            state.transition(target_id, "sent", actor="gmail", detail={"item_no": item_no,
                                                                       "gmail_message_id": send.gmail_message_id})
        elif d["kind"] == "reply":
            event_id, error = await _book_if_wanted(item_no, target_id, send, calendar_service)
            if error:
                send = send.model_copy(update={"error": error})
    return SendOutcome(send=send, calendar_event_id=event_id, new_state=db.get_target_state(target_id))


async def _book_if_wanted(item_no: int, target_id: int, send: SendResult,
                          calendar_service: Any) -> tuple[Optional[str], Optional[str]]:
    """For an approved, sent wants_chat reply: hold the first proposed slot. chat_booked only with an event ID."""
    slot = db.get_draft_meta(item_no).get("slot")
    if not slot:
        return None, None
    existing = db.fetchone("SELECT google_event_id FROM calendar_events WHERE draft_id = ?", (item_no,))
    if existing:
        return existing["google_event_id"], None
    who = db.fetchone("SELECT c.full_name, t.company FROM drafts d JOIN targets t ON t.id = d.target_id"
                      " LEFT JOIN contacts c ON c.id = d.contact_id WHERE d.id = ?", (item_no,))
    title = f"Chat with {who['full_name'] or 'recruiter'} ({who['company']})"
    try:
        event_id = await calendar.create_event(Slot(**slot), send.recipient_actual or "", title,
                                               target_id=target_id, draft_id=item_no, service=calendar_service)
    except ColdProofError as exc:
        return None, f"Email sent, but the calendar event wasn't created: {exc.user_message}"
    if db.get_target_state(target_id) == "replied":
        state.transition(target_id, "chat_booked", actor="calendar", detail={"item_no": item_no, "event_id": event_id})
    return event_id, None


# ---------- reply polling ----------
@dataclass
class Bounce:
    gmail_message_id: str
    thread_id: str
    draft_id: int
    from_addr: str
    reason: str
    received_at: datetime


@dataclass
class PollResult:
    replies: list[ReplyEvent] = field(default_factory=list)
    bounces: list[Bounce] = field(default_factory=list)


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _body_text(payload: dict[str, Any]) -> str:
    plain: list[str] = []
    html_parts: list[str] = []
    stack = [payload]
    while stack:
        part = stack.pop(0)
        data = (part.get("body") or {}).get("data")
        mime = part.get("mimeType", "")
        if data and mime == "text/plain":
            plain.append(_decode(data))
        elif data and mime == "text/html":
            html_parts.append(_decode(data))
        stack.extend(part.get("parts") or [])
    return "\n".join(plain) if plain else html_to_text("\n".join(html_parts))


_QUOTE_HEADER = re.compile(r"^\s*On .+wrote:\s*$|^-{2,}\s*Original Message\s*-{2,}$", re.IGNORECASE)


def strip_quoted(text: str) -> str:
    """The new part of a reply: everything before the quoted original."""
    kept: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.startswith(">") or _QUOTE_HEADER.match(line):
            break
        kept.append(line)
    return "\n".join(kept).strip() or text.strip()


def _is_bounce(from_addr: str, payload: dict[str, Any]) -> bool:
    local = from_addr.split("@", 1)[0]
    return local in ("mailer-daemon", "postmaster") or payload.get("mimeType") == "multipart/report"


async def poll_inbox(*, service: Any = None) -> PollResult:
    """New replies and bounces on threads we sent in the last 14 days. Reads only; tick() stores them."""
    cutoff = db.iso(db.utcnow() - timedelta(days=POLL_WINDOW_DAYS))
    outs = db.fetchall("SELECT draft_id, thread_id, sent_at FROM messages WHERE direction = 'out'"
                       " AND send_status IN ('sent', 'bounced') AND thread_id IS NOT NULL AND sent_at >= ?"
                       " ORDER BY sent_at", (cutoff,))
    if not outs:
        return PollResult()
    threads: dict[str, list[tuple[str, int]]] = {}
    for o in outs:
        threads.setdefault(o["thread_id"], []).append((o["sent_at"], o["draft_id"]))
    known = {r["gmail_message_id"] for r in db.fetchall("SELECT gmail_message_id FROM messages"
                                                        " WHERE gmail_message_id IS NOT NULL")}
    try:
        svc = _service(service)
        me = (await asyncio.to_thread(svc.users().getProfile(userId="me").execute))["emailAddress"].lower()
    except HttpError as exc:
        raise ColdProofError("reply", "GMAIL_AUTH", f"Couldn't read Gmail ({exc.resp.status}).") from exc

    result = PollResult()
    for thread_id, sent in threads.items():
        try:
            thread = await asyncio.to_thread(
                svc.users().threads().get(userId="me", id=thread_id, format="full").execute)
        except HttpError as exc:
            if exc.resp.status == 404:      # thread deleted by the user
                continue
            raise ColdProofError("reply", "GMAIL_AUTH", f"Couldn't read Gmail ({exc.resp.status}).") from exc
        for msg in thread.get("messages") or []:
            labels = msg.get("labelIds") or []
            if msg["id"] in known or "DRAFT" in labels or "SENT" in labels:
                continue
            headers = _headers(msg)
            from_addr = parseaddr(headers.get("from", ""))[1].lower()
            if from_addr == me:
                continue
            received = datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000, tz=timezone.utc)
            received_iso = db.iso(received)
            # the latest message we sent in this thread before this one arrived
            draft_id = next((dr for at, dr in reversed(sent) if at <= received_iso), sent[0][1])
            payload = msg.get("payload") or {}
            text = _body_text(payload)
            if _is_bounce(from_addr, payload):
                result.bounces.append(Bounce(msg["id"], thread_id, draft_id, from_addr, text.strip()[:300], received))
            else:
                result.replies.append(ReplyEvent(
                    gmail_message_id=msg["id"], thread_id=thread_id, draft_id=draft_id, from_addr=from_addr,
                    subject=headers.get("subject", ""), body_text=strip_quoted(text), received_at=received))
    return result


async def poll_replies(*, service: Any = None) -> list[ReplyEvent]:
    return (await poll_inbox(service=service)).replies
