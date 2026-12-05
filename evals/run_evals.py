"""Manual evaluation sheets for the AI layer (owner: Naman). Needs real keys.

    python -m evals.run_evals ledger <user> [<user> ...]   # link sheet: open each URL and tick the lines
    python -m evals.run_evals replies                       # classify fixtures/replies_labeled.json with the real model

`ledger` prints every verified citation with its excerpt so a person can check the link opens the right lines.
Link precision is a manual count, not something this script can claim.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import settings  # noqa: E402,F401


async def ledger_sheet(users: list[str]) -> None:
    from contracts import ColdProofError
    from evidence.ledger import build_ledger
    for user in users:
        print(f"\n=== {user} ===")
        try:
            result = await build_ledger(user, "", persist=False)
        except ColdProofError as exc:
            print(f"  {exc.code}: {exc.user_message}")
            continue
        for item in result.items:
            print(f"[ ] {item.id} {item.skill}: {item.url}")
            print("    " + item.excerpt.replace("\n", "\n    "))
        print(f"  {len(result.items)} items, {len(result.warnings)} proposals dropped by verification")


async def replies_eval() -> None:
    from datetime import datetime, timezone
    from contracts import ReplyEvent
    from mailroom.replies import classify
    rows = json.loads((ROOT / "fixtures" / "replies_labeled.json").read_text())
    right = 0
    for r in rows:
        ev = ReplyEvent(gmail_message_id=str(r["id"]), thread_id="t", draft_id=0, from_addr="x@example.test",
                        subject=r["subject"], body_text=r["body"], received_at=datetime.now(timezone.utc))
        got = (await classify(ev)).label
        right += got == r["label"]
        print(f"{'ok ' if got == r['label'] else 'BAD'} #{r['id']} expected {r['label']:13} got {got}")
    print(f"{right}/{len(rows)} correct")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "ledger" and len(sys.argv) > 2:
        asyncio.run(ledger_sheet(sys.argv[2:]))
    elif cmd == "replies":
        asyncio.run(replies_eval())
    else:
        print(__doc__)
