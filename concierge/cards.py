"""Renders chat text (Markdown for ASI:One). Takes contract models from contracts.py.

Honesty rules (enforced by tests/test_cards.py):
- "sent" appears only when a Gmail message ID is set.
- "replied" appears only for a real stored reply; "booked" only with a calendar event ID.
- Every number, name, address and status comes from the object passed in; nothing is invented.
"""

from __future__ import annotations

from contracts import (
    ApprovalResult,
    ColdProofError,
    EmailResult,
    LedgerResult,
    ProgressEvent,
    ReplyNotice,
    ReviewItem,
    SendOutcome,
    StatusRow,
)
from concierge import copy
from finder import guard
from settings import demo_mode, mask_address, user_timezone

FIXTURE_TAG = "[FIXTURE] "

_GLYPH = {"done": "✓", "warning": "⚠", "failed": "✕", "started": "…"}
_CONFIDENCE_WORDS = {
    "very_high": "Very high",
    "high": "High",
    "medium_high": "Medium-high",
    "medium": "Medium",
    "low": "Low",
}


# ---------- static copy ----------
def render_welcome() -> str:
    return copy.WELCOME


def render_help() -> str:
    return copy.HELP


def render_unknown() -> str:
    return copy.UNKNOWN


def render_internal_error() -> str:
    return copy.INTERNAL_ERROR


def render_busy() -> str:
    return copy.BUSY


def render_slow() -> str:
    return copy.SLOW


def render_approve_needs_number() -> str:
    return copy.APPROVE_NEEDS_NUMBER


def render_not_connected(what: str) -> str:
    return copy.NOT_CONNECTED.format(what=what)


def render_setup_needs_github() -> str:
    return copy.SETUP_NEEDS_GITHUB


def render_setup_ask_resume() -> str:
    return copy.SETUP_ASK_RESUME


# ---------- progress ----------
def render_progress(ev: ProgressEvent, fixture: bool = False) -> str:
    tag = FIXTURE_TAG if fixture else ""
    return f"{tag}{_GLYPH.get(ev.status, '')} {ev.text}".strip()


# ---------- errors ----------
def render_error(err: ColdProofError) -> str:
    return copy.error_text(err.code, err.user_message)


# ---------- setup ----------
def render_setup(ledger: LedgerResult, fixture: bool = False) -> str:
    skills = sorted({i.skill for i in ledger.items})
    cites = len(ledger.items)
    repos = ledger.repos_scanned
    tag = FIXTURE_TAG if fixture else ""
    lines = [
        f"{tag}**Your proof list is ready.** {cites} verified code citation{'' if cites == 1 else 's'}, "
        f"{len(skills)} skill{'' if len(skills) == 1 else 's'} proven across {repos} repo{'' if repos == 1 else 's'}.",
        "",
    ]
    if ledger.items:
        lines.append("**Top skills**")
        seen: set[str] = set()
        for it in ledger.items:
            if it.skill in seen:
                continue
            seen.add(it.skill)
            lines.append(f"• {it.skill}: [{it.path} L{it.line_start}–{it.line_end}]({it.url})")
            if len(seen) == 5:
                break
        lines.append("")
    if ledger.unproven_resume_skills:
        lines.append("On your resume but never cited, because no code proves it: "
                     + ", ".join(ledger.unproven_resume_skills))
        lines.append("")
    lines.append("Next: paste a job link, or type \"Role at Company\".")
    return "\n".join(lines)


# ---------- review card ----------
def _address_line(email: EmailResult | None, full_name: str, title: str) -> str:
    if email is None:
        return f"To: {full_name}, {title} · No email address found"
    try:
        guard.assert_address_allowed(email.address)
    except ColdProofError:
        return f"To: {full_name}, {title} · address hidden (failed the address check)"
    shown = mask_address(email.address) if demo_mode() else email.address
    return f"To: {full_name}, {title} · {shown}"


def _origin_line(email: EmailResult) -> str:
    if email.origin == "found_on_page" and email.source_url:
        return f"Address origin: found on {email.source_url}"
    return "Address origin: pattern-based guess (not found on a page)"


def render_review(item: ReviewItem, fixture: bool = False) -> str:
    role, person, email, draft = item.role, item.person, item.email, item.draft
    tag = FIXTURE_TAG if fixture else ""
    liveness = "live on " + role.source.capitalize() if role.live else "not confirmed live"
    lines = [f"{tag}**#{item.item_no} · {role.role_title} · {role.company}** ({liveness})", ""]
    lines.append(_address_line(email, person.full_name, person.title))
    if email:
        word = _CONFIDENCE_WORDS.get(email.confidence, email.confidence)
        lines.append(f"Confidence: {word} ({email.reason})")
        lines.append(_origin_line(email))
        if email.confidence in ("low", "medium"):
            lines.append("⚠ Low confidence: double-check this address before approving.")
    lines.append(f"Person source: [search result]({person.source_url})"
                 + ("" if person.confirmed else " (not confirmed)"))
    for w in item.warnings:
        lines.append(f"⚠ {w}")
    if email is None or any("No email address" in w for w in item.warnings):
        lines.append("⚠ Approve will be refused until an address is found.")
    if item.recruiting_fallback:
        lines.append(f"Published recruiting inbox: {item.recruiting_fallback.address}")
    if demo_mode():
        lines.append("Demo mode: this will be sent to the labeled test inbox, not to the real person.")
    lines += ["", f"Subject: {draft.subject}", "", draft.body_markdown, ""]
    if draft.removed_claims:
        lines.append(f"Removed {len(draft.removed_claims)} claim{'' if len(draft.removed_claims) == 1 else 's'} we couldn't prove:")
        for r in draft.removed_claims:
            lines.append(f'• "{r.text}" ({r.reason})')
        lines.append("")
    lines.append(f"Reply approve {item.item_no} to send, edit {item.item_no} <what to change>, or skip {item.item_no}.")
    return "\n".join(lines)


# ---------- status ----------
_STATE_WORDS = {
    "awaiting_review": "awaiting review",
    "approved": "approved",
    "sent": "sent",
    "replied": "replied",
    "chat_booked": "chat booked",
    "closed": "closed",
    "skipped": "skipped",
    "stopped": "stopped",
    "failed": "failed",
}


def _state_cell(row: StatusRow) -> str:
    word = _STATE_WORDS.get(row.state, row.state.replace("_", " "))
    if row.state in ("sent", "replied", "chat_booked") and not row.gmail_message_id:
        return "approved (no send confirmed)"
    if row.state == "chat_booked" and not row.calendar_event_id:
        return "replied (no booking confirmed)"
    if row.state in ("sent", "replied", "chat_booked") and row.gmail_message_id:
        return f"{word} (…{row.gmail_message_id[-6:]})"
    return word


def render_status(rows: list[StatusRow]) -> str:
    if not rows:
        return "No targets yet. Paste a job link to start."
    out = ["| # | Company | Role | Person | Confidence | State | Updated |",
           "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        conf = _CONFIDENCE_WORDS.get(r.confidence, "—") if r.confidence else "—"
        num = r.item_no if r.item_no is not None else "—"
        out.append(f"| {num} | {r.company} | {r.role_title} | {r.person or '—'} | {conf} | "
                   f"{_state_cell(r)} | {r.updated_at:%b %d %H:%M} |")
    return "\n".join(out)


# ---------- approval, skip and send ----------
def render_refusal(result: ApprovalResult) -> str:
    return f"Not sent. {result.message}"


def render_skipped(result: ApprovalResult) -> str:
    if result.ok:
        return f"Skipped #{result.item_no}. Nothing was sent."
    return f"Not skipped. {result.message}"


def render_send(outcome: SendOutcome) -> str:
    send = outcome.send
    if send.status == "sent" and send.gmail_message_id:
        lines = [f"Sent ✓ Accepted by Gmail · message ID …{send.gmail_message_id[-6:]}"]
        if send.demo_redirected:
            lines.append("Went to: the labeled demo inbox (demo mode)")
        if outcome.calendar_event_id:
            lines.append(f"Calendar hold created (event …{outcome.calendar_event_id[-6:]})")
        if send.error:
            lines.append(f"⚠ {send.error}")
        lines.append("I'll watch this thread for replies. Type `status` anytime.")
        return "\n".join(lines)
    if send.status == "refused":
        return f"Not sent. {send.error or 'Refused by the safety rules.'}"
    return (f"Not sent. Gmail returned an error: {send.error or 'unknown error'}. "
            f"Your draft is still approved; type `approve {send.item_no}` to retry.")


# ---------- reply notices ----------
_STOP_LABELS = ("stop", "not_hiring")


def render_reply_notice(n: ReplyNotice) -> str:
    label = n.classification.label if n.classification else None
    if n.kind == "bounce":
        return f"⚠ A message to {n.company} bounced: {n.excerpt}"
    if n.state == "stopped" or label in _STOP_LABELS:
        return (f"{n.company} said they're not hiring for this. I've stopped this one for good; "
                "nothing more will be sent to them.")
    head = f"New reply on {n.company}" + (f" (#{n.item_no})" if n.item_no is not None else "")
    if n.from_addr:
        head += f" from {mask_address(n.from_addr) if demo_mode() else n.from_addr}"
    lines = [head, f'"{n.excerpt}"']
    if label:
        lines.append(f"Looks like: {label.replace('_', ' ')}")
    if n.slots:
        tz = user_timezone()
        slot_text = ", ".join(f"{s.start.astimezone(tz):%a %b %d %I:%M %p %Z}" for s in n.slots)
        lines.append(f"Proposed times: {slot_text}")
        lines.append("The calendar hold is created only after you approve.")
    if n.draft and n.item_no is not None:
        lines += ["", f"Draft reply #{n.item_no}:", n.draft.body_markdown,
                  f"Reply approve {n.item_no} to send, edit {n.item_no} <what to change>, or skip {n.item_no}."]
    return "\n".join(lines)
