# NAMAN_LOG (Naman's autonomous loop, branch feature/naman-agent-core)

Slots for merging to main: minutes :20 and :50 (Pacific). Freeze for merges 9:30 AM PT.
Status words: VERIFIED PASS / VERIFIED FAIL / BLOCKED (only for steps actually run).

## Final product gate (live, no fixtures)

| Step | Status | Evidence |
| --- | --- | --- |
| Evidence from real GitHub (NAMAN-CHHEDA) | VERIFIED PASS | 11-14 verified citations, 6 repos, ~8 s (smoke_ai, chat CLI) |
| Live Greenhouse posting read | VERIFIED PASS | Anthropic 5364804008, live=True, 7 requirements |
| Real people found | VERIFIED PASS | 3 contacts from Serper snippets (2 were junk before the cycle-1 fix) |
| Address verbatim or generator, with confidence | VERIFIED PASS | found-on-page in fakes; live run: generator guess, confidence LOW (no verify key) |
| Draft, every claim linked | VERIFIED PASS | 2 proven claims, links pinned to commit sha |
| approve -> Gmail send to DEMO_INBOX with message ID | BLOCKED | DEMO_INBOX empty in .env; no secrets/token.json (google_auth.py not run) |
| Teammate reply detected | BLOCKED | needs the send above |
| Calendar proposal | BLOCKED | needs Google token |
| ASI:One end to end | BLOCKED | not run by anyone yet |

## Notes for others
- Pratham: set DEMO_INBOX, run scripts/google_auth.py; VERIFY_API_KEY empty so email confidence stays LOW.
  After `approve 1` with no DEMO_INBOX the state stays `approved` (nothing sent). Status row honestly says approved.
- Manav: none open from this cycle.

## Cycle log
