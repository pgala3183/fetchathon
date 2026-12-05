# Handoff: Manav (ColdProof chat experience)

Branch `feature/manav-chat` · PR https://github.com/pgala3183/fetchathon/pull/1 (against `main`). Not merged.

## Verified (run and checked)

- **Test suite:** `./.venv/bin/python -m pytest -o addopts="" -q` → **205 passed**. That includes Pratham's and Naman's existing tests and 34 new chat tests:
  - `tests/test_cards.py`: review, status, progress, setup, send, reply-notice and refusal cards; the honesty rules (no "sent" without a Gmail message ID, no "booked" without a calendar event ID, no outcome words in static copy); every `ColdProofError` code in `contracts.py` has tailored text; the fixture validates as a `ReviewItem`.
  - `tests/test_agent_flow.py`: real state machine and SQLite database (Gmail faked). Covers hi, help, approve (ok, unknown item, failed send), skip, status, edit and new_target "not connected", unknown text, and a backend crash becoming a chat message.
- **Agent registration:** mailbox agent `ColdProof` on Agentverse, Chat Protocol manifest published, Almanac registration successful. The "mailbox not found" warning does not appear in the log (`/private/tmp/claude-501/coldproof_live9.log`).
- **Git:** committed `9708099` on `feature/manav-chat`, rebased on `origin/main` (`cbf975d`, no conflicts), pushed. Staged diff scanned for keys (`sk_`, `tvly-`, `eyJ…`, `AIza`, `ghp_`): none. `.env`, `.venv`, `*.db`, `*.pid`, `*.log`, `secrets/` not staged.

## Fixture-backed (tagged `[FIXTURE]`)

- The review card for item 3: `fixtures/review_items_acme.json`. Shown with `show fixture` only when `COLDPROOF_FIXTURES=1`. The data is hand-written, not from a real pipeline run.
- Anything else that looks like a result is either a real backend result or the "not connected" message.

## Untested

- **ASI:One end to end.** Nothing has been typed into ASI:One. The CP0 probes are unanswered.
- **Gmail send, reply polling, calendar booking.** Need the Google OAuth token (`scripts/google_auth.py`) and `DEMO_INBOX`. The backend has mocked tests only.
- **Reply notices in chat.** Poller runs every 30 s; with no ASI:One sender stored yet, notices are queued and shown on the next message.
- **Auto-fix / CI.** The repo has no CI checks yet, so nothing was run there.

## Blockers (not mine to fix)

- **`pipeline.py` and `concierge/intents.py` are placeholders on `main`** (Naman). Without them, `setup`, `new_target`, and `edit` reply "not connected yet". Once `run_setup`, `run_new_target`, and `run_edit` exist, `concierge/agent.py` calls them directly (signatures match the backend handoff doc).
- **Google token** (Pratham): `secrets/token.json` needs a one-time sign-in. Until then `approve N` reports "I can't reach your Gmail account. Nothing was sent."
- **Address guard**: cards hide any address that isn't recorded by `finder/provenance` (`finder/guard.py`). That is correct behaviour; it means the fixture's address shows as hidden unless recorded.

## Things I decided

- **Branch name.** Your earlier instruction said `feature/manav-chat`; the doc's prompt says `feature/manav-chat-experience`. I used `feature/manav-chat`. Rename if you prefer the other.
- **Intent parsing.** `concierge/intents.py` is not implemented, so `concierge/agent.py` has its own regex parser for `approve N`, `edit N <note>`, `skip N`, `status`, and URLs. Approval is never inferred. When Naman's `intents.parse` lands, it can replace the regex parser.
- **Probes.** `concierge/probes.py` is on only when `COLDPROOF_PROBES=1`. Turn it off before submission.

## Exact steps for 7 AM

1. **Check the agent is running.** Run `./.venv/bin/python main.py` from the project folder if it isn't. Check the log for the mailbox warning; if it's back, reconnect through the inspector.
2. **Run the four CP0 probes in ASI:One** and record the answers in the team chat:
   - `probe a`: do all three messages show?
   - `probe b`: wait 60 s with no input; does a message arrive?
   - `probe c`: do bold, the link, the table, and the code block render?
   - `probe d 90`: does the reply arrive? Note the time it took.
3. **Check the agent in Agentverse "My Agents"**: name, README, description, and the manifest.
4. **Gmail sign-in**: run `scripts/google_auth.py` once (needs your Google account), then `python scripts/smoke_ats.py` for a live job link.
5. **Demo inputs** (decide by 3:00): demo GitHub account, a live Greenhouse posting, `DEMO_INBOX` set in `.env`.
6. **Review the PR** (https://github.com/pgala3183/fetchathon/pull/1), then merge it into `main` if the team agrees. Pratham's merge order is Pratham → Naman → Manav.
7. **Recording, README polish, Devpost, and the ASI:One Submission Agent** before 9:45.
