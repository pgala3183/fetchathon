"""Live smoke test: one real posting from each ATS comes back live with text (owner: Pratham).

    python scripts/smoke_ats.py [greenhouse_board lever_site ashby_board]

Picks the first open job on each public board, fetches it through scout.ats.fetch_posting, and prints
PASS/FAIL per provider. Needs network access; no API keys.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from contracts import ColdProofError  # noqa: E402
from scout import ats  # noqa: E402

LIST_URLS = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{}/jobs", lambda d: d["jobs"][0]["absolute_url"]),
    "lever": ("https://api.lever.co/v0/postings/{}?mode=json", lambda d: d[0]["hostedUrl"]),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{}", lambda d: d["jobs"][0]["jobUrl"]),
}


async def main(boards: list[str]) -> int:
    failures = 0
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c:
        for (provider, (list_url, first_url)), board in zip(LIST_URLS.items(), boards):
            try:
                r = await c.get(list_url.format(board))
                r.raise_for_status()
                url = first_url(r.json())
                posting = await ats.fetch_posting(url, None)
                ok = posting.live is True and len(posting.raw_text) > 200
                print(f"{'PASS' if ok else 'FAIL'} {provider:<10} live={posting.live} chars={len(posting.raw_text)} "
                      f"title={posting.role_title_hint!r} url={url}")
                failures += not ok
            except (httpx.HTTPError, ColdProofError, KeyError, IndexError) as exc:
                print(f"FAIL {provider:<10} {type(exc).__name__}: {exc}")
                failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:4] or ["airbnb", "palantir", "ramp"])))
