# ColdProof: final status (09:30 PT, Sat Dec 5)

## What is on main
- Commit `fb286c2` (Naman's merge, cycle 18) plus Manav's chat layer and Pratham's backend. Tests: **672 passed, 0 failed** on the merged branch.
- Chat layer: `main.py` (uAgent, Chat Protocol, Agentverse mailbox), `concierge/` (commands, cards, errors, reply notices), `scripts/chat_cli.py` (local REPL with its own DB).
- Pipeline: `pipeline.py`, `scout/`, `finder/`, `evidence/`, `writer/`, `mailroom/`, `db.py`, `state.py`.
- README covers architecture, env switches, tests, and the CLI.

## Real vs [FIXTURE]
- **Real code paths:** setup, new target, edit, approve, skip, status, reply notices, send honesty checks.
- **Fixtures:** only in `fixtures/` and tests. `COLDPROOF_FIXTURES=0` in `.env`, so no fixture output reaches the chat. Probes are off (`COLDPROOF_PROBES` unset).
- **Not run live here:** GitHub ledger, job-posting fetch, people search, LLM drafts, Gmail send, Calendar hold, reply check. These need keys and the one-time Google sign-in.

## Live agent (restarted at ~09:21)
- Running from `origin/main` (`fb286c2`) in worktree `/private/tmp/claude-501/coldproof_main`, log `/private/tmp/claude-501/coldproof_main.log`.
- Listening on 8001. **Zero "Agent mailbox not found" warnings** since start.
- Almanac contract registration is skipped (no funds on the testnet wallet). This does not affect the mailbox or chat.
- **Not yet confirmed:** an ASI:One message round-trip. That needs a live chat from ASI:One.

## Open problems
1. `LLM_PROVIDER=asi1`: the key was pasted into chat and must be rotated before submission. The new key works (model list returned 200).
2. Full product gate (paste a Greenhouse link → real evidence → draft → approve → Gmail to DEMO_INBOX with message ID → reply → calendar) has not been run end to end.
3. Google token (`secrets/token.json`) not confirmed present; Gmail send will fail until the one-time sign-in.
4. Test log note: `test_ledger` rate-limit wording was fixed by Naman for Windows; pass on macOS.

## Check before recording the demo
- Send `hi`, then `my github is <user>` and paste resume text, in ASI:One. Expect "Your proof list is ready".
- Paste a live Greenhouse link. Confirm the review card shows a real address origin and a "Demo mode" line.
- `approve N` once. Expect "Sent ✓" only with a message ID, and the message in the demo inbox.
- Blur addresses in the recording. Keep `LOG_LEVEL` off debug.
- Check the agent log for the mailbox warning before recording.
