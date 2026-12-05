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

### Cycle 1 — 04:25 PT
- Pulled: origin/main unchanged (no new teammate commits on main). Integration branch check/0420 = mine + feature/manav-chat + feature/pratham-backend-integrations.
- Tests: my branch 649 pass / 2 fail (Manav's stale `test_agent_flow` "not connected until pipeline exists" tests; his branch fixes them). check/0420: 663 passed.
- Chat CLI flow (setup -> job link -> review card -> edit -> status): PASS live (Anthropic job 5364804008, 2 proven claims, confidence Low, no verify key). Earlier run hit a transient ssl.SSLError.
- Fixes: raw OSError/ssl.SSLError now retried as transport failure (net, llm, github, search, research) + test. Earlier: org-like people names, checker de-dupe, reply subject never echoes the reply, addresses stripped from requirement text.
- Merged to main: YES at 04:2x (slot :20) after pytest 649/0 and CLI flow PASS.
- Minimal fix in Manav's file (logged): removed two obsolete tests in tests/test_agent_flow.py (`*_not_connected_until_pipeline_exists`) that assert my pipeline is absent. Manav: your branch rewrites that file; expect a trivial conflict, take yours.
- Notes: contracts.ReplyLabel has no "not now"/"unclear" label (mismatch, contracts.py untouched). Blockers: DEMO_INBOX empty / no token.json (Pratham), VERIFY_API_KEY empty (email stays Low).

### Cycle 2 — 04:45 PT
- Pulled: origin/main unchanged. Manav ee3a5cd (pipeline wired into chat), Pratham 20b0df8 (cycle 3 log, reply-brain test fix).
- check/0420 (mine + Manav + Pratham): 663 passed. Merging Manav conflicts only in tests/test_agent_flow.py (my 14-line deletion vs his rewrite): take his version.
- Chat CLI flow live: PASS (setup, link, card, status). Found: draft prose said "This relies on ev_1." -> checker now drops any sentence showing an internal evidence id (+test). My branch: 650 passed.
- Merged to main: NO (not a :20/:50 slot).

### Cycle 3 — 04:59 PT
- Pulled: main unchanged (b4ea87d lineage). Pratham 2775d0e (net.py: raw socket/TLS errors re-raised as httpx.TransportError after last retry; complements my OSError retry). Manav unchanged (ee3a5cd).
- check/0420 (mine + Manav + Pratham): 666 passed. Conflict only in tests/test_agent_flow.py: took Manav's.
- Chat CLI live: setup -> link -> card -> approve -> status PASS. Approve honestly refused ("DEMO_INBOX isn't set"), status shows approved. 
- Fixes this cycle: none needed.
- Merged to main: NO (not a :20/:50 slot).
- Notes: Pratham's net.py edit touches my file; fine, no conflict on my branch yet - will merge his branch only via main.

### Cycle 4 — 05:20 PT
- Pulled: main 6b4bd2d now contains Manav (cycle 5) and Pratham's work; merged into my branch cleanly. Pratham 180fd95 log only.
- Tests: my branch (= main + mine) 668 passed; check/0420 (+ Pratham branch) clean.
- Live CLI: PASS (setup, link, card, edit, approve refused honestly for missing DEMO_INBOX, status). Found: first draft came back with 0 proven claims (model mis-cited, all removed); edit then produced a good one. Fix: pipeline._write_checked re-drafts once when the checker leaves no claims although matching evidence exists (+test).
- Merged to main: YES at 05:21 (slot :20) after pytest 668 + live CLI PASS.

### Cycle 5 — 05:40 PT
- Pulled: main 9316215 (Manav cycle 6 merged to main; Pratham cycle 7 log). Merged into my branch cleanly.
- Tests: 668 passed (check/0420 = mine + Manav + Pratham).
- Live CLI: PASS (setup, link, card 1 proven claim/1 removed, approve refused for missing DEMO_INBOX, status approved).
- Fixes: none needed.
- Merged to main: NO (not a :20/:50 slot); next merge slot 05:50.

### Cycle 6 — 05:49 PT (slot :50)
- Pulled: nothing new on main. Tests: 671 passed (check/0420 = mine + Manav + Pratham). Live CLI PASS (2 proven claims, 0 removed; approve refused: DEMO_INBOX unset; status approved).
- Fixes: none. Merged to main: YES (log-only delta + earlier fixes already on main).

### Cycle 7 — 06:05 PT
- Pulled: main 70b306c (Manav cycle 7 log; Pratham cycle 9 log) merged cleanly. Tests 671 passed. Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: NO (not a slot; next 06:20).

### Cycle 8 — 06:21 PT (slot :20)
- Pulled: nothing new on main. Tests 671 passed (check/0420). Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: YES (log-only delta).

### Cycle 9 — 06:37 PT
- Pulled: main dcf0345 (Manav cycle 8 log; Pratham cycle 11 log), merged cleanly. Tests 671 passed. Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: NO (not a slot; next 06:50).

### Cycle 10 — 06:51 PT (slot :50)
- Pulled: nothing new on main. Tests 671 passed (check/0420). Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: YES (log-only delta).

### Cycle 11 — 07:10 PT
- Pulled: main ae11ebd (Manav cycle 9, Pratham cycle 13 logs), merged cleanly. check/0420: 671 passed; live CLI PASS (approve refused: DEMO_INBOX unset).
- Fix: one live run picked "Jeff Hu" (title "Team member", unverified) as the top person ahead of "Dave Orr, Head of Safeguards". people.find_people now stable-sorts people with an unverified title behind those with a real title (+test, updated one expectation). 672 passed on my branch.
- Merged to main: YES at 07:21 (see Cycle 12).

### Cycle 12 — 07:22 PT (slot :20)
- Pulled: nothing new on main. check/0420: 672 passed. Live CLI PASS (2 proven claims; person this run: Katelyn Lesse, Head of Engineering for Platform; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: YES.

### Cycle 13 — 07:38 PT
- Pulled: main 7fbd50d (Manav cycle 10 log), merged cleanly. Tests 672 passed. Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: NO (not a slot; next 07:50).

### Cycle 14 — 07:52 PT (slot :50)
- Pulled: nothing new on main. check/0420: 672 passed. Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: YES (log-only delta).

### Cycle 15 — 08:08 PT
- Pulled: only my own cycle-14 merge on main (848a87c); teammates quiet. Tests 672 passed. Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: NO (not a slot; next 08:20).

### Cycle 16 — 08:22 PT (slot :20)
- Pulled: nothing new on main. check/0420: 672 passed. Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: YES (log-only delta).

### Cycle 17 — 08:38 PT
- Pulled: only my own cycle-16 merge on main (763ee32); teammates quiet. Tests 672 passed. Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: NO (not a slot; next 08:50).

### Cycle 18 — 08:52 PT (slot :50)
- Pulled: nothing new on main. check/0420: 672 passed. Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: YES (log-only delta).

### Cycle 19 — 09:08 PT
- Pulled: only my own cycle-18 merge on main (fb286c2); teammates quiet. Tests 672 passed. Live CLI PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: NO (not a slot; next 09:20, the last merge slot).

### Cycle 20 — 09:22 PT (slot :20, FINAL merge)
- Pulled: nothing new on main. check/0420: 672 passed. Live CLI: first run hit a transient empty people search (reported honestly: "I couldn't find anyone... paste a name", item marked failed, nothing sent); immediate rerun PASS (2 proven claims; approve refused: DEMO_INBOX unset; status approved). Fixes: none.
- Merged to main: YES (final merge; loop stopped at 9:30 AM PT).

## Final gate (steps actually run)
| Step | Result |
|---|---|
| Evidence ledger from real GitHub (NAMAN-CHHEDA), pinned SHA + line URLs | VERIFIED PASS |
| Posting read (Greenhouse job 5364804008), no guessed role | VERIFIED PASS |
| People finder (named, org-like names rejected, unverified titles ranked last) | VERIFIED PASS (live search is nondeterministic; one empty result handled gracefully) |
| Draft + checker (0 unbacked claims, evidence ids never shown) | VERIFIED PASS |
| Chat flow setup -> link -> card -> edit -> approve -> status | VERIFIED PASS (approve stops honestly at DEMO_INBOX) |
| Actual Gmail send | BLOCKED (DEMO_INBOX empty, no secrets/token.json: Pratham runs scripts/google_auth.py) |
| Reply reading on a real inbox / calendar | BLOCKED (same Gmail/Google auth) |
| ASI:One end-to-end through Agentverse | BLOCKED (not run) |
| Email confidence above Low | BLOCKED (VERIFY_API_KEY empty) |
- Contract mismatch (contracts.py untouched): ReplyLabel has no "not now"/"unclear".
