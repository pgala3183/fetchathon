"""Concierge: the ASI:One Chat Protocol surface of ColdProof (owner: Manav).

Transport (uAgents + Chat Protocol) is kept apart from logic (handle_text), so the logic can be
tested without ASI:One. Backend calls go to Naman's pipeline and intents and to Pratham's state,
gmail and scheduler. Approve, skip and edit are matched only on the whole message, by exact regex.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional
from uuid import uuid4

from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    EndSessionContent,
    StartSessionContent,
    TextContent,
    chat_protocol_spec,
)

import db
import pipeline
from concierge import cards, intents, probes, state
from contracts import ColdProofError, Intent, ProgressEvent
from mailroom import gmail, scheduler

log = logging.getLogger("coldproof.concierge")

Send = Callable[[str], Awaitable[None]]

SLOW_AFTER_SECONDS = 60
MAX_PROGRESS_LINES = 12

_APPROVE = re.compile(r"^approve\s+(\d+)$")
_SKIP = re.compile(r"^skip\s+(\d+)$")
_EDIT = re.compile(r"^edit\s+(\d+)\s+(.+)$", re.S)
_RESUME = re.compile(r"^resume:\s*(.+)$", re.S | re.I)
_NO_PEOPLE_RETRY_WORDS = ("approve", "skip", "edit", "status", "help", "hi", "hello", "resume:")

# One in-flight pipeline per sender; strong references so tasks are not garbage-collected.
_locks: dict[str, asyncio.Lock] = {}
_tasks: set[asyncio.Task] = set()
# Reply notices that could not be delivered yet (no chat sender known). Shown on the next message.
_queued_notices: list[str] = []
# Last job the user asked for, per sender, so a NO_PEOPLE failure can be retried with pasted profile text.
_last_target: dict[str, Intent] = {}
_awaiting_profile: set[str] = set()


def _lock_for(sender: str) -> asyncio.Lock:
    if sender not in _locks:
        _locks[sender] = asyncio.Lock()
    return _locks[sender]


def _track(task: asyncio.Task) -> None:
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _remember_sender(sender: str) -> None:
    try:
        db.save_profile(asi_sender=sender)
    except Exception:  # the chat must still answer if the DB is unavailable
        log.exception("could not store ASI:One sender")


async def _run_with_watchdog(coro, send: Send):
    """Run a long pipeline call; say once if it takes longer than SLOW_AFTER_SECONDS."""
    task = asyncio.ensure_future(coro)
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=SLOW_AFTER_SECONDS)
    except asyncio.TimeoutError:
        await send(cards.render_slow())
        return await task


def _progress_sender(send: Send) -> Callable[[ProgressEvent], Awaitable[None]]:
    """Only completed steps reach the chat. The pipeline's own failure is rendered once, by the caller."""
    count = 0

    async def emit(ev: ProgressEvent) -> None:
        nonlocal count
        if ev.status == "failed" or count >= MAX_PROGRESS_LINES:
            return
        count += 1
        await send(cards.render_progress(ev))

    return emit


# ---------- command handlers ----------
async def _approve(n: int, send: Send) -> None:
    # "Already sent" is decided by this draft's own outbound message row, not by the target's state:
    # a follow-up or reply can be sent while its target is already sent or replied.
    prior = db.fetchone("SELECT send_status FROM messages WHERE draft_id = ? AND direction = 'out'", (n,))
    if prior is not None and prior["send_status"] == "sent":
        await send(f"Item {n} was already sent. Nothing was sent again.")
        return
    result = state.approve(n)  # sync; raises ColdProofError(UNKNOWN_ITEM) for an unknown number
    if not result.ok:
        await send(cards.render_refusal(result))
        return
    if result.message.startswith("Item") and "already approved" in result.message:
        await send(f"Item {n} was already approved. Retrying the send; gmail.execute never sends it twice.")
    else:
        await send(f"Approved #{n}. Sending now.")
    outcome = await gmail.execute(n)  # SendOutcome; "sent" only with a Gmail message ID
    await send(cards.render_send(outcome))


async def _skip(n: int, send: Send) -> None:
    await send(cards.render_skipped(state.skip(n)))


async def _new_target(intent: Intent, sender: str, send: Send) -> None:
    _last_target[sender] = intent
    items = await _run_with_watchdog(
        pipeline.run_new_target(intent, emit=_progress_sender(send)), send)
    for item in items:
        await send(cards.render_review(item))


async def _edit(n: int, note: str, send: Send) -> None:
    item = await _run_with_watchdog(pipeline.run_edit(n, note, emit=_progress_sender(send)), send)
    if item.item_no != n:
        await send(f"New draft is item {item.item_no}. The old item {n} can no longer be approved.")
    await send(cards.render_review(item))


async def _setup(intent: Intent, send: Send) -> None:
    if not intent.github_user:
        await send(cards.render_setup_needs_github())
        return
    ledger = await _run_with_watchdog(
        pipeline.run_setup(intent.github_user, intent.resume_text or "", emit=_progress_sender(send)), send)
    await send(cards.render_setup(ledger))
    if not intent.resume_text:
        await send(cards.render_setup_ask_resume())


async def _resume(text: str, send: Send) -> None:
    profile = db.get_profile()
    if profile is None or not profile.github_user:
        await send(cards.render_setup_needs_github())
        return
    ledger = await _run_with_watchdog(
        pipeline.run_setup(profile.github_user, text, emit=_progress_sender(send)), send)
    await send(cards.render_setup(ledger))


async def _dispatch(text: str, sender: str, send: Send) -> None:
    stripped = text.strip()
    cleaned = stripped.lower()

    # Exact, whole-message commands first. Anything else goes through intents.parse.
    if cleaned in ("", "hi", "hello", "hey"):
        await send(cards.render_welcome())
        return
    if cleaned in ("help", "?"):
        await send(cards.render_help())
        return
    if cleaned == "status":
        await send(cards.render_status(state.status_rows()))
        return
    if cleaned == "approve":
        await send(cards.render_approve_needs_number())
        return
    if m := _APPROVE.match(stripped):
        await _approve(int(m.group(1)), send)
        return
    if m := _SKIP.match(stripped):
        await _skip(int(m.group(1)), send)
        return
    if m := _EDIT.match(stripped):
        await _edit(int(m.group(1)), m.group(2).strip(), send)
        return
    if m := _RESUME.match(stripped):
        await _resume(m.group(1).strip(), send)
        return

    # After a NO_PEOPLE failure, the next free-text message is treated as pasted profile text.
    if sender in _awaiting_profile and not cleaned.startswith(_NO_PEOPLE_RETRY_WORDS):
        _awaiting_profile.discard(sender)
        base = _last_target.get(sender)
        if base is not None:
            retry = base.model_copy(update={"pasted_text": stripped})
            await _new_target(retry, sender, send)
            return

    try:
        intent = await intents.parse(stripped)
    except Exception:
        log.exception("intent parsing failed")
        intent = Intent(kind="unknown")

    if intent.kind == "setup":
        await _setup(intent, send)
    elif intent.kind == "new_target":
        await _new_target(intent, sender, send)
    elif intent.kind == "help":
        await send(cards.render_help())
    else:
        # approve, skip and edit never come from free text; they are handled above, exactly.
        await send(cards.render_unknown())


# ---------- entry point used by the Chat Protocol handler ----------
async def handle_text(text: str, sender: str, send: Send) -> None:
    """All logic for one incoming message. Errors become chat messages; never silence."""
    _remember_sender(sender)
    if await probes.handle(text.strip().lower(), send):  # dev probes run outside the lock
        return
    lock = _lock_for(sender)
    if lock.locked():
        await send(cards.render_busy())
        return
    async with lock:
        while _queued_notices:
            await send(_queued_notices.pop(0))
        try:
            await _dispatch(text, sender, send)
        except ColdProofError as err:
            if err.code == "NO_PEOPLE" and sender in _last_target:
                _awaiting_profile.add(sender)
            await send(cards.render_error(err))
        except Exception:
            log.exception("handler failed for sender %s", sender)
            await send(cards.render_internal_error())


# ---------- uAgents wiring ----------
def _chat_send(ctx: Context, sender: str) -> Send:
    async def send(out: str) -> None:
        await ctx.send(sender, ChatMessage(
            timestamp=datetime.now(timezone.utc),
            msg_id=uuid4(),
            content=[TextContent(type="text", text=out)],
        ))
    return send


def build_protocol() -> Protocol:
    proto = Protocol(spec=chat_protocol_spec)

    @proto.on_message(ChatMessage)
    async def on_chat(ctx: Context, sender: str, msg: ChatMessage) -> None:
        # Acknowledge first, before any processing.
        await ctx.send(sender, ChatAcknowledgement(
            timestamp=datetime.now(timezone.utc), acknowledged_msg_id=msg.msg_id))

        texts: list[str] = []
        for item in msg.content:
            if isinstance(item, StartSessionContent):
                texts.append("")  # a new session gets the welcome
            elif isinstance(item, TextContent):
                texts.append(item.text)
            elif isinstance(item, EndSessionContent):
                continue
            # Other content types are ignored; never assume content[0] is text.
        text = " ".join(t for t in texts if t)

        send = _chat_send(ctx, sender)
        task = asyncio.create_task(handle_text(text, sender, send))
        _track(task)

    @proto.on_message(ChatAcknowledgement)
    async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement) -> None:
        log.debug("ack from %s for %s", sender, msg.acknowledged_msg_id)

    return proto


def attach_reply_poller(agent: Agent, period: float = 30.0) -> None:
    """Every `period` seconds, poll for replies and send notices to the stored ASI:One sender."""
    reported_error: set[str] = set()

    @agent.on_interval(period=period)
    async def poll(ctx: Context) -> None:
        try:
            notices = await scheduler.tick()
        except ColdProofError as err:
            if err.code not in reported_error:  # log each error once, not every 30 s
                reported_error.add(err.code)
                log.warning("reply check paused: %s (%s)", err.code, err.user_message)
            return
        except Exception:
            log.exception("reply check failed")
            return
        if not notices:
            return
        profile = db.get_profile()
        texts = [cards.render_reply_notice(n) for n in notices]
        if profile is None or not profile.asi_sender:
            _queued_notices.extend(texts)  # shown on the next message from the user
            return
        send = _chat_send(ctx, profile.asi_sender)
        for text in texts:
            await send(text)
