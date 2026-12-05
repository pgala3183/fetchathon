"""Concierge: the ASI:One Chat Protocol surface of ColdProof (owner: Manav).

Transport (uAgents + Chat Protocol) is kept apart from logic (handle_text), so the logic can be
tested without ASI:One. Backend calls go to Pratham's state/gmail/scheduler and Naman's pipeline.
Where pipeline.py or intents.py is not implemented yet, the command says so instead of pretending.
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
from concierge import cards, probes, state
from contracts import ColdProofError, ProgressEvent
from mailroom import gmail, scheduler

log = logging.getLogger("coldproof.concierge")

Send = Callable[[str], Awaitable[None]]

SLOW_AFTER_SECONDS = 60
MAX_PROGRESS_LINES = 8

# One in-flight pipeline per sender; strong references so tasks are not garbage-collected.
_locks: dict[str, asyncio.Lock] = {}
_tasks: set[asyncio.Task] = set()
# Reply notices that could not be delivered yet (no chat sender known). Shown on the next message.
_queued_notices: list[str] = []

_APPROVE = re.compile(r"^approve\s+(\d+)$")
_SKIP = re.compile(r"^skip\s+(\d+)$")
_EDIT = re.compile(r"^edit\s+(\d+)\s+(.+)$", re.S)
_URL = re.compile(r"https?://\S+")
_ROLE_AT = re.compile(r"^(.+?)\s+at\s+(.+)$", re.I)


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


def _pipeline_fn(name: str) -> Optional[Callable]:
    """The pipeline function if Naman has implemented it, otherwise None."""
    return getattr(pipeline, name, None)


async def _run_with_watchdog(coro, send: Send):
    """Run a long pipeline call; say once if it takes longer than SLOW_AFTER_SECONDS."""
    task = asyncio.ensure_future(coro)
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=SLOW_AFTER_SECONDS)
    except asyncio.TimeoutError:
        await send(cards.render_slow())
        return await task


def _progress_sender(send: Send) -> Callable[[ProgressEvent], Awaitable[None]]:
    count = 0

    async def emit(ev: ProgressEvent) -> None:
        nonlocal count
        if count >= MAX_PROGRESS_LINES:
            return
        count += 1
        await send(cards.render_progress(ev))

    return emit


# ---------- command handlers ----------
async def _approve(n: int, send: Send) -> None:
    result = state.approve(n)  # sync; raises ColdProofError(UNKNOWN_ITEM) for an unknown number
    if not result.ok:
        await send(cards.render_refusal(result))
        return
    await send(f"Approved #{n}. Sending now.")
    outcome = await gmail.execute(n)  # SendOutcome; "sent" only with a Gmail message ID
    await send(cards.render_send(outcome))


async def _new_target(text: str, send: Send) -> None:
    run = _pipeline_fn("run_new_target")
    if run is None:
        await send(cards.render_not_connected("Reading job links"))
        return
    url = _URL.search(text)
    role_text = None if url else text.strip()
    items = await _run_with_watchdog(
        run(url=url.group(0) if url else None, role_text=role_text, pasted_text=None,
            emit=_progress_sender(send)),
        send,
    )
    for item in items:
        await send(cards.render_review(item))


async def _edit(n: int, note: str, send: Send) -> None:
    run = _pipeline_fn("run_edit")
    if run is None:
        await send(cards.render_not_connected("Redrafting"))
        return
    item = await _run_with_watchdog(run(item_no=n, note=note, emit=_progress_sender(send)), send)
    await send(cards.render_review(item))


async def _setup(text: str, send: Send) -> None:
    # Parsing GitHub user and resume text is Naman's intents.parse, and run_setup is his pipeline.
    # Until both exist, say so rather than pretend the ledger was built.
    await send(cards.render_not_connected("Setup"))


async def _dispatch(text: str, sender: str, send: Send) -> None:
    cleaned = text.strip().lower()
    if cleaned in ("", "hi", "hello", "hey"):
        await send(cards.render_welcome())
    elif cleaned in ("help", "?"):
        await send(cards.render_help())
    elif cleaned == "status":
        await send(cards.render_status(state.status_rows()))
    elif cleaned == "approve":
        await send(cards.render_approve_needs_number())
    elif m := _APPROVE.match(cleaned):
        await _approve(int(m.group(1)), send)
    elif m := _SKIP.match(cleaned):
        await send(cards.render_skipped(state.skip(int(m.group(1)))))
    elif m := _EDIT.match(text.strip()):
        await _edit(int(m.group(1)), m.group(2).strip(), send)
    elif cleaned.startswith("setup") or cleaned.startswith("my github"):
        await _setup(text, send)
    elif _URL.search(text) or _ROLE_AT.match(text.strip()):
        await _new_target(text, send)
    else:
        await send(cards.render_unknown())


# ---------- entry point used by the Chat Protocol handler ----------
async def handle_text(text: str, sender: str, send: Send) -> None:
    """All logic for one incoming message. Errors become chat messages; never silence."""
    _remember_sender(sender)
    cleaned = text.strip().lower()
    if await probes.handle(cleaned, send):  # dev probes run outside the lock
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
