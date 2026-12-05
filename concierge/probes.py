"""Dev-only probes that answer the four CP0 questions in ASI:One.

Enabled only when COLDPROOF_PROBES=1. They are not product UX.

    probe a          three messages in a row (do all three show?)
    probe b          a message 60 s later with no user message (proactive)
    probe c          Markdown: bold, link, table, code (does it render?)
    probe d [secs]   a reply after N seconds (default 90; how long before a timeout?)
"""

import asyncio
import os
from typing import Awaitable, Callable

Send = Callable[[str], Awaitable[None]]

ENABLED = os.getenv("COLDPROOF_PROBES") == "1"

_tasks: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _later(delay: float, send: Send, text: str) -> None:
    await asyncio.sleep(delay)
    await send(text)


async def handle(cleaned: str, send: Send) -> bool:
    """Return True if the text was a probe command and was handled."""
    if not ENABLED or not cleaned.startswith("probe"):
        return False
    parts = cleaned.split()
    which = parts[1] if len(parts) > 1 else ""

    if which == "a":
        await send("Probe A 1/3: if you can read this, message 1 showed.")
        await send("Probe A 2/3: message 2 showed.")
        await send("Probe A 3/3: message 3 showed. Did you see all three?")
    elif which == "b":
        await send("Probe B: sent. A second message will arrive in 60 s with no action from you. Did it appear?")
        _spawn(_later(60, send, "Probe B: this is the proactive message, sent 60 s after your request."))
    elif which == "c":
        await send(
            "**Probe C bold**, *italic*, and a [link](https://agentverse.ai).\n\n"
            "| # | Company | State |\n| --- | --- | --- |\n| 1 | Acme | sent |\n\n"
            "`inline code` and a block:\n```\nReply: approve 1 · edit 1 <note> · skip 1\n```\n"
            "Did bold, the table, and the code block render?"
        )
    elif which == "d":
        secs = 90
        if len(parts) > 2 and parts[2].isdigit():
            secs = int(parts[2])
        await send(f"Probe D: I will reply in {secs} s. Note the time you sent this.")
        _spawn(_later(secs, send, f"Probe D: reply after {secs} s. Did it arrive?"))
    else:
        await send("Probes: `probe a`, `probe b`, `probe c`, `probe d [seconds]`.")
    return True
