"""Live smoke test of the AI pipeline against real APIs (owner: Naman).

    python scripts/smoke_ai.py <github_user> <job_url> [resume.txt]

Runs run_setup then run_new_target with an `emit` that prints each stage with its elapsed time, then prints the
card the agent would render. Uses a throwaway database (COLDPROOF_DB) unless --keep-db is given. Needs
LLM_PROVIDER/LLM_MODEL/LLM_MODEL_FAST + the provider key, TAVILY_API_KEY, SERPER_API_KEY and GITHUB_TOKEN.
Nothing is sent: this stops at the review card.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import settings  # noqa: E402,F401  (loads .env)

REQUIRED = ["LLM_MODEL", "LLM_MODEL_FAST", "TAVILY_API_KEY", "SERPER_API_KEY"]


def _missing() -> list[str]:
    missing = [k for k in REQUIRED if not os.environ.get(k)]
    provider = os.environ.get("LLM_PROVIDER", "anthropic")
    if not os.environ.get("ASI1_API_KEY" if provider == "asi1" else "ANTHROPIC_API_KEY"):
        missing.append("ASI1_API_KEY" if provider == "asi1" else "ANTHROPIC_API_KEY")
    return missing


async def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    if len(args) < 2:
        print(__doc__)
        return 2
    missing = _missing()
    if missing:
        print("Missing environment variables: " + ", ".join(missing))
        return 2
    if "--keep-db" not in argv:
        os.environ["COLDPROOF_DB"] = str(Path(tempfile.mkdtemp(prefix="coldproof-smoke-")) / "smoke.db")
    import logging
    logging.basicConfig(level=logging.WARNING)

    import pipeline
    from contracts import ColdProofError, ProgressEvent

    github_user, url = args[0], args[1]
    resume = Path(args[2]).read_text(encoding="utf-8") if len(args) > 2 else ""
    t0 = last = time.monotonic()

    async def emit(event: ProgressEvent) -> None:
        nonlocal last
        now = time.monotonic()
        print(f"[{now - t0:6.1f}s +{now - last:5.1f}s] {event.stage:8} {event.status:8} {event.text}")
        last = now

    try:
        t = time.monotonic()
        ledger = await pipeline.run_setup(github_user, resume, emit)
        print(f"--- setup {time.monotonic() - t:.1f}s: {len(ledger.items)} items")
        for item in ledger.items:
            print(f"    {item.id:6} {item.skill:14} {item.url}")
        t = time.monotonic()
        items = await pipeline.run_new_target(url, None, None, emit)
        elapsed = time.monotonic() - t
    except ColdProofError as exc:
        print(f"FAILED {exc.stage}:{exc.code}: {exc.user_message}")
        return 1
    print(f"--- new_target {elapsed:.1f}s ({'within' if elapsed < 85 else 'OVER'} the 85 s budget)")
    for item in items:
        print(f"item {item.item_no} · {item.role.role_title} at {item.role.company} ({item.role.domain})")
        print(f"  to: {item.person.full_name}, {item.person.title}  <{item.email.address if item.email else 'no address'}> "
              f"{item.email.confidence if item.email else ''}")
        print(f"  warnings: {item.warnings or 'none'}")
        print(f"  subject: {item.draft.subject}\n\n{item.draft.body_plain}\n")
        for r in item.draft.removed_claims:
            print(f"  removed: {r.text!r}: {r.reason}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv)))
