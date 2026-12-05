"""Local chat REPL for ColdProof (developer tool, not product UX).

Runs the same handle_text the ASI:One agent runs, with print as the chat. Uses its own SQLite file
(coldproof-cli.db) so local tests never change the live agent's stored ASI:One sender.

Usage (from the repo root):
    ./.venv/bin/python scripts/chat_cli.py
Type 'quit' to exit.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("COLDPROOF_DB", str(ROOT / "coldproof-cli.db"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from concierge.agent import handle_text  # noqa: E402

SENDER = "cli-user"


async def main() -> None:
    print("ColdProof local chat. Type 'quit' to exit.\n")
    loop = asyncio.get_running_loop()
    while True:
        try:
            text = await loop.run_in_executor(None, input, "you> ")
        except (EOFError, KeyboardInterrupt):
            break
        if text.strip().lower() in ("quit", "exit"):
            break
        if not text.strip():
            continue

        async def send(message: str) -> None:
            print(f"\ncoldproof>\n{message}\n")

        await handle_text(text, SENDER, send)


if __name__ == "__main__":
    asyncio.run(main())
