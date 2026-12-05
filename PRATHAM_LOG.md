# PRATHAM_LOG: backend maintenance (Dec 5, 04:04 to 09:30 PT)

Branch: `feature/pratham-backend-integrations`. Manav's agent is the only one that merges into `main`.
Each cycle: fetch, merge `origin/main` into this branch, merge Naman's and Manav's branches into a local
`check/<HHMM>` (never pushed), run the full `pytest` and the chat flow, fix Pratham's files only, log the rest.

## Summary at 9:30 AM PT

_Written at 9:30._

## Waiting for Manav's agent to merge into main

Nothing is waiting. **Before the demo, make sure every `.env` has `SEND_ENABLED=true`** (sending is off without it).

Already on `main` (Manav's 06:01 merge, head `70b306c`):

| Commit | What | Tests |
| --- | --- | --- |
| `34cbca3` | `SEND_ENABLED` fails closed: unset, empty or invalid means nothing is sent. The result is the existing honest refusal "Sending is turned off; your draft is approved and saved.", Gmail is never touched, and the item stays `approved`. Before, a missing `SEND_ENABLED` allowed sending, against the README ("sending is off unless true") and the team rule ("only if SEND_ENABLED=true"). `.env.example` already sets `true` and now says so. | `tests/test_mailroom.py::test_send_is_off_unless_send_enabled_is_true` (fails 3 of 3 under the old default) |

Already on `main` (Manav's 05:01 merge `75dbcb4`):

| Commit | What | Tests |
| --- | --- | --- |
| `95db7ec` | `state.status_rows()` returns `updated_at` in `USER_TIMEZONE` (the status card showed UTC as local time). | `tests/test_state.py::test_status_rows_updated_at_is_user_local_time` |
| `0d28636` | The default reply-brain test uses a scripted model, and `tests/conftest.py` clears the LLM, Serper and GitHub keys so no test reaches a live service. | `tests/test_mailroom.py::test_default_brain_classifies_with_naman_replies_and_drafts` |
| `0b0f510` | `net.request` raises raw socket/TLS errors as `httpx.TransportError` after the last retry, so ATS and verification show "couldn't reach" instead of INTERNAL. | `tests/test_ats.py::test_raw_tls_error_retries_then_reports_unreachable`, `tests/test_finder_verify.py::test_raw_tls_error_maps_to_not_checked` |

## Who calls Pratham's code, and how (from main at `f7fcd90`)

**Manav (chat layer)**

| Where | Call | Arguments |
| --- | --- | --- |
| `concierge/agent.py:66` | `db.save_profile(asi_sender=sender)` | every incoming message; only that field changes |
| `concierge/agent.py:101` | `state.approve(n)` | `n: int` from `approve N`; `UNKNOWN_ITEM` raised only if item N never existed |
| `concierge/agent.py:106` | `await gmail.execute(n)` | no services passed, so the real Google client is built (`secrets/token.json`) |
| `concierge/agent.py:148` | `state.status_rows()` | none |
| `concierge/agent.py:154` | `state.skip(n)` | `n: int` |
| `concierge/agent.py:237` | `await scheduler.tick()` | every 30 s from `attach_reply_poller`; a `ColdProofError` is logged once per code |
| `concierge/agent.py:248` | `db.get_profile()` | reads `asi_sender` to deliver reply notices |
| `concierge/cards.py:111` | `guard.assert_address_allowed(email.address)` | before an address is shown; on failure the card says "address hidden" |
| `concierge/cards.py:24` | `settings.demo_mode()`, `settings.mask_address(addr)` | card masking in demo mode |
| `main.py:50` | `db.get_conn()` | creates the schema at start |

`feature/manav-chat` at `ee3a5cd` (not on main yet) makes the same calls, at `agent.py:69, 100, 111, 116, 167,
284, 295` and `cards.py:125`. It adds `db.get_profile()` at `agent.py:146`, for `resume: ...`. `_approve` now uses
`result.message` and `result.state` to decide whether an already-approved item was sent (see Manav note 1).

**Naman (pipeline, evidence, replies)**

| Where | Call | Arguments |
| --- | --- | --- |
| `pipeline.py:203` | `await fetch_posting(url, role_text)` | one of them set: `url: str` or `role_text: "Role at Company"` |
| `pipeline.py:208` | `state.create_target(role)` | `RoleInfo` from `read_role` |
| `pipeline.py:82` | `state.transition(target_id, s, actor="pipeline", detail=...)` | `researched`, `contact_found`, `drafted` / `awaiting_review` (detail `item_no`) |
| `pipeline.py:87` | `state.transition(target_id, "failed", actor="pipeline", detail={"code": ...})` | on any `ColdProofError`; an illegal transition is caught |
| `pipeline.py:122` | `db.save_profile(github_user=..., resume_text=... or None)` | setup |
| `pipeline.py:149-154` | `db.find_target_by_url(url)`, `db.get_target_state(id)`, `db.get_review_item(id)` | dedupe a pasted link |
| `pipeline.py:226` | `db.save_people(target_id, people)` | returns contact ids in the same order |
| `pipeline.py:235` | `await find_email(person, role, LLMAddressExtractor())` | up to `MAX_PEOPLE_TRIED` people; no `verifier`, so `verify.get_backend()` applies |
| `pipeline.py:242` | `save_outcome(contact_id, outcome)` | returns `email_id` or `None` |
| `pipeline.py:255, 286` | `db.save_draft(target_id, email_id, checked, contact_id=, warnings=, recruiting_fallback=)` | new target and `edit N` |
| `pipeline.py:288` | `db.supersede_draft(item_no)` | after the edited draft is saved |
| `pipeline.py:152, 274` | `db.fetchone(...)` on `drafts` | reads `superseded`, `skipped`, `kind`, `email_id`, `contact_id` directly |
| `pipeline.py` | `finder.score.rank(confidence)` | picks the best outcome |
| `evidence/ledger.py:228` | `db.save_ledger(result)` | `LedgerResult` |
| `pipeline.py`, `mailroom/replies.py` | `db.load_ledger()`, `db.get_profile()`, `db.get_role(target_id)` | read-only |
| `finder/extract.py:143, 190` | `provenance.record_page(url, text)` | every fetched page before an address from it is returned |
| `scout/research.py:173, 216` | `provenance.record_page(posting.url, posting.raw_text)`, `record_page(r.url, title + snippet)` | |
| `scout/people.py:132` | `provenance.record_page(paste_url, pasted_text)` | user-pasted text |
| `llm.py`, `scout/search.py`, `evidence/github.py`, `scout/research.py` | `net.client(timeout)`, `net.request(c, method, url, ...)`, `settings.env_str(...)`, `settings.user_timezone()` | shared HTTP client and env |

**Pratham's code calling Naman's** (checked against the real functions, signatures match):
`finder.pipeline.find_email` calls `extractor.find_person_addresses(person, role)` and
`extractor.collect_domain_addresses(role)`. `mailroom.scheduler.TeamBrain` calls
`mailroom.replies.classify(reply)`, `draft_response(reply, label, slots)`, `draft_followup(target_id)` and
`writer.checker.check(raw, ledger, role)`.

## Mismatches (logged, not changed)

- The maintenance brief says `coldproof/contracts.py`. In the repo it's `contracts.py` at the root, as in
  BUILD_SPEC section 9. Not edited.
- The brief says `feature/manav-chat-experience`. Manav's branch is `feature/manav-chat` (his handoff explains
  why). I use `feature/manav-chat`.
- There was no chat CLI script on main. Manav's `scripts/chat_cli.py` (on `feature/manav-chat`, `ee3a5cd`) now
  runs `handle_text` locally. That needs real keys for setup and job links. So each cycle also runs a local
  harness that calls `concierge.agent.handle_text` with Naman's fake world (`tests/test_pipeline.py::world`)
  plus the Gmail and Calendar fakes. Nothing real is sent.

- `feature/manav-chat-experience` appeared at 04:19 (`9edd37e`). It contains `feature/manav-chat`. Cycles now
  merge both.
- `NAMAN_AI_AGENT_ENGINEERING_PLAN.md` isn't in the repo on any branch, or in the local folder. The call map
  above comes from Naman's code on main.

- Teammates' edits to Pratham's files, reviewed and kept:
  - `net.py` (Naman `411d38d`, on main): `OSError` is retried as a transport failure. Correct; completed by
    `0b0f510`.
  - `tests/test_mailroom.py` (Manav `5951f6d`): superseded by `0d28636`.
- `main` now also gets merges from Naman's branch (`50aff08`, Naman's "cycle 1" merge). The brief says only
  Manav's agent merges into main. Logged for the team, not acted on.

## Notes for Naman/Manav

**Manav**

1. **RESOLVED in `408919e` (Manav), verified 04:21. Found 04:14: `approve N` after a failed follow-up or reply send says "already sent", but nothing
   was sent.** `concierge/agent.py:_approve` (`ee3a5cd`) decides "sent" from `result.state`, the target's
   state. A follow-up's target is already `sent`, and a reply's is `replied`, before that item goes out.
   Reproduced through chat with Gmail returning 400 on the follow-up:
   - `approve 2` → "Not sent. Gmail returned an error: Gmail rejected the email (400): Invalid To header. Your
     draft is still approved; type `approve 2` to retry."
   - `approve 2` again → "Item 2 was already sent. Nothing was sent again." Gmail sent count stays 1: the
     follow-up never goes out, and chat claims it did, which breaks the honest-states rule.

   Suggested fix: for an already-approved item, don't look at `result.state`. Call `await gmail.execute(n)`
   and render the outcome. `send_approved` is idempotent:
   - an item that was already sent returns its stored `sent` result and Gmail ID, and is never re-sent;
   - a send that failed before reaching Gmail is retried;
   - an in-flight or ambiguous send is refused ("check Sent").

   For the "already sent" wording, check `outcome.send.status == "sent"` together with the message row
   `db.fetchone("SELECT send_status FROM messages WHERE draft_id = ? AND direction = 'out'", (n,))` read before
   the call.
   Verified through the real `gmail.execute`, not a test fake:
   - a follow-up and a wants_chat reply each fail once with Gmail 400;
   - `approve N` then retries and sends; the reply also books the chat;
   - a third `approve N` says "already sent" and sends nothing.
2. Resolved in `ee3a5cd` (cycle 1 notes 1 to 4), not on main yet:
   - `setup` is wired to `intents.parse` and `pipeline.run_setup`; it runs through chat.
   - The two out-of-date `test_agent_flow` tests were rewritten and pass.
   - `MAX_PROGRESS_LINES` is now 12, so "Draft ready" shows.
   - `render_status` converts to `user_timezone()` itself (harmless with `95db7ec`).

3. OPEN (minor). README (`dcf11d6`, now on main), small accuracy points:
   - "For the research pipeline" leaves out `SERPER_API_KEY` (people search) and
     `VERIFY_PROVIDER` / `VERIFY_API_PROVIDER` / `VERIFY_API_KEY`. Without a verification key, address
     confidence caps at medium.
   - The diagram shows `db.py, state.py`; the state machine is `concierge/state.py`.
   - "`SEND_ENABLED` (sending is off unless true)" is now accurate, with `34cbca3`.

**Naman**

0. Answers to `NAMAN_LOG.md` notes for Pratham:
   - `DEMO_INBOX`, `scripts/google_auth.py` and `VERIFY_API_KEY` are blocked on Pratham's accounts (see the
     summary).
   - With no verification key, results cap at medium ("mailbox not checked"). A generated, unchecked
     guess shows LOW. That's by design.
   - `approve 1` with no `DEMO_INBOX` → the state stays `approved`, nothing is sent, and the reply says
     "Demo mode is on but DEMO_INBOX isn't set, so nothing was sent." That's intended (honest states).

1. **RESOLVED in `3a0ca08`, verified 04:21 (`test_ledger` passes on Windows).** `evidence/github.py:74` crashed on Windows. `strftime("%-I:%M %p %Z")` raises `ValueError: Invalid format
   string` there (`%-I` is glibc/macOS only). It fails `tests/test_ledger.py::test_rate_limit_mentions_reset`,
   and a real GitHub rate limit would turn into an INTERNAL error instead of the reset-time message. Suggested
   fix: `when.astimezone(tz).strftime("%I:%M %p %Z").lstrip("0")`.

## Cycle log

### 04:04 to 04:12 PT: cycle 1

- **Pulled:** `main` `cbf975d..f7fcd90`. That brings in Manav's PR #1 (`9708099`, `1ca1d95`, merge `d974d72`)
  and Naman's work (`8cba506`, merge `f7fcd90`). `feature/naman-agent-core` and `feature/manav-chat` are both
  already contained in main.
- Created `feature/pratham-backend-integrations` from `origin/main` and local `check/0406` (merges were
  no-ops). Installed the pinned `uagents==0.25.5` / `uagents-core==0.4.9` into the venv; the agent tests
  import them.
- **pytest on check/0406:** 362 passed, 3 failed. All 3 failures are in others' code (see the notes above):
  - `test_agent_flow` ×2: out-of-date tests
  - `test_ledger::test_rate_limit_mentions_reset`: `%-I` on Windows
- **Chat flow (fakes) passes:**
  - `setup` through chat replies "not connected", so the harness ran `pipeline.run_setup` directly.
  - Pasting a job link gives 8 progress lines and review card #1: Dana Lee, VERY HIGH, address masked
    `d***@acme.com`, and the guard passes.
  - `approve 1` replies "Sent ✓". The email went to `DEMO_INBOX` with the `[ColdProof demo → ...]` subject tag
    and the state is `sent`. A second `approve 1` sends nothing.
  - `status` shows `sent (…ut0001)`.
  - A reply on the thread → `tick` → classified `wants_chat` → a reply draft (#2) offering 3 slots.
    `approve 2` sends it threaded and creates the Calendar event with `sendUpdates=none`; the state is
    `chat_booked`.
  - Follow-up path: no reply for 9 days → `followup_due` (#2) → approved and sent threaded with the demo tag.
    A second tick gives no second follow-up.
- **Pratham's bug found and fixed:** the status time was UTC (`95db7ec`, test added). Full suite after the
  fix: 363 passed, 3 failed (the same 3, in others' code).
- **Pushed:** `feature/pratham-backend-integrations`. **Manav's agent should merge `95db7ec` into main.**

### 04:12 to 04:20 PT: cycle 2

- **Pulled:** `feature/manav-chat` `1ca1d95..ee3a5cd`. That commit wires the real pipeline into chat and adds
  `scripts/chat_cli.py`. `main` and `feature/naman-agent-core` are unchanged at `f7fcd90`.
  `feature/manav-chat-experience` doesn't exist.
- Merging `origin/main` into this branch was a no-op. Built local `check/0412`: this branch plus both
  teammates' branches.
- **pytest on check/0412:** 376 passed, 1 failed. The failure is `test_ledger::test_rate_limit_mentions_reset`,
  Naman's `%-I` on Windows, still open.
- **Chat flow, all through chat (fakes):**
  - `my github is demo` + resume → "Your proof list is ready" (3 citations).
  - Job link → 9 progress lines and card #1, address masked `d***@acme.com`.
  - `approve 1` → "Sent ✓" to `DEMO_INBOX`.
  - `status` → `sent (…ut0001)`, `Dec 05 04:14` local time.
  - A reply → `wants_chat` draft → approved → `chat_booked` with the Calendar event.
  - The follow-up path sends once.
  - **New bug, Manav's file:** retrying a failed follow-up send is answered "already sent" (Manav note 1).
- `scripts/chat_cli.py` smoke test (scratch DB, no keys) passes: `hi`, `status`, `approve 7`, `skip 7` each
  answer correctly.
- **Pratham's code:** no new breaks. Nothing new to push except this log. `95db7ec` is still waiting for
  Manav's agent to merge it.

### 04:19 to 04:25 PT: cycle 3

- **Pulled:**
  - `feature/naman-agent-core` `f7fcd90..3a0ca08`: portable reset-time format, fixing Naman note 1.
  - New branch `feature/manav-chat-experience` at `9edd37e`:
    - `408919e`: the approve retry fix (Manav note 1);
    - `5951f6d`: changes a test in Pratham's `tests/test_mailroom.py`;
    - `fb4d1ed`: merges this branch.
  - `main` is unchanged at `f7fcd90`.
- **check/0419** (both teammates' branches merged): 377 passed, 1 failed.
  - The failure is `test_default_brain_before_naman_lands_reports_reply_without_draft`, Pratham's test.
  - Manav's new assertion expects a real classification. That only passes when a real `ANTHROPIC_API_KEY` is
    in `.env`, meaning the test suite called the live model. With no key it fails.
- **Fixed in Pratham's files (`0d28636`, pushed):**
  - The test now runs Naman's real `mailroom.replies` with a scripted model, and is renamed to match.
  - `tests/conftest.py` clears the LLM, Serper and GitHub keys, so no test reaches a live service.
  - Manav's two assertion lines are kept as he wrote them, so git merges both branches cleanly (checked).
- **check/0421** (this fix + both branches): **378 passed, 0 failed**. Chat flow harness: 4 of 4 pass.
  - setup → job link → card → approve → status;
  - reply → `chat_booked`;
  - follow-up;
  - retry after a failed send, for both the follow-up and the reply (added for Manav's request).
- **To Manav:** the `tests/test_mailroom.py` change is confirmed and kept (see `0d28636`). `approve` on a failed
  reply retries correctly through the real backend.
- **Manav's agent should merge `0d28636`** (and `95db7ec`, if it isn't on main yet).

### 04:41 to 04:46 PT: cycle 4

- **Pulled:**
  - `main` `f7fcd90..b4ea87d`: Naman's branch merged by Naman (`50aff08`). It brings research guard,
    people/checker quality, the reset-time fix, `ssl.SSLError` retry (edits Pratham's `net.py`), and drops two
    obsolete agent tests.
  - `feature/naman-agent-core` `3a0ca08..d99d0b4`: the checker drops sentences showing internal evidence ids.
  - `feature/manav-chat-experience` `9edd37e..161cbac`: merges main and this branch (cycle 4 log).
  - `feature/manav-chat` unchanged at `ee3a5cd`.
- Merged `origin/main` into this branch (`ad18033`, no conflicts). **check/0442:** 665 passed, 0 failed. Chat
  flow harness: 4 of 4 pass.
- **None of Pratham's commits are on main yet:** `95db7ec`, `0d28636` and `0b0f510` are still waiting.
  `feature/manav-chat-experience` already contains `95db7ec` and `0d28636`.
- **Fixed in Pratham's files (`0b0f510`, pushed):**
  - The problem: with Naman's `411d38d`, a raw TLS error is retried, but after the last try it still escaped
    `scout/ats.py` and `finder/verify.py`, which catch only `httpx.HTTPError`.
  - The fix: `net.request` re-raises it as `httpx.TransportError`.
  - The two new tests fail without the fix and pass with it.
- **check/0444** (this fix + all three teammate branches): **667 passed, 0 failed**. Harness: 4 of 4 pass.
- Answered Naman's log notes for Pratham (Naman note 0). Manav's cycle 4 log has no open questions for
  Pratham; he took `0d28636` in place of his test edit.
- **Manav's agent should merge `95db7ec`, `0d28636` and `0b0f510`.**

### 04:56 PT: cycle 5

- **Pulled:** `feature/manav-chat-experience` `161cbac..147b871`. It only merges Naman's `d99d0b4` and this
  branch (`2775d0e`); no new Manav code. `main` (`b4ea87d`), `feature/naman-agent-core` (`d99d0b4`) and
  `feature/manav-chat` (`ee3a5cd`) are unchanged.
- `origin/main` merge: already up to date. **check/0457:** 667 passed, 0 failed. Chat flow harness: 4 of 4 pass.
- No new questions for Pratham in `MANAV_LOG.md` or `NAMAN_LOG.md`.
- Still waiting for main: `95db7ec`, `0d28636`, `0b0f510`. `feature/manav-chat-experience` now contains all
  three, so its next merge into main brings them in.

### 05:11 PT: cycle 6

- **Pulled:**
  - `main` `b4ea87d..6b4bd2d`: Manav's 05:01 merge of `feature/manav-chat-experience` (`75dbcb4`), which brings
    in Pratham's `95db7ec`, `0d28636` and `0b0f510`.
  - `feature/manav-chat-experience` at `6b4bd2d`, the same as main.
  - `feature/naman-agent-core` `d99d0b4..d8b4841`: log only.
  - `feature/manav-chat` unchanged at `ee3a5cd`.
- Merged `origin/main` into this branch: a fast-forward to `6b4bd2d`. Pratham's files on main are identical to
  this branch. **check/0512:** 667 passed, 0 failed. Chat flow harness: 4 of 4 pass.
- **All of Pratham's fixes are on main.** Nothing is waiting to merge.
- Live evidence from Naman's cycle 3 (`NAMAN_LOG.md`, real keys, no `DEMO_INBOX`):
  - setup → job link → card → approve → status passes;
  - `approve` was refused with "DEMO_INBOX isn't set", and status kept the item at `approved`.

  The send gate and honest states hold on a live run.
- No questions for Pratham in either log.

### 05:26 PT: cycle 7

- **Pulled:**
  - `main` `6b4bd2d..0b7d412`: Naman's 05:21 merge, which includes `7b09290` (the pipeline re-drafts once when
    the checker removes every claim even though matching evidence exists).
  - `feature/naman-agent-core` at `bbc0339`: log only.
  - `feature/manav-chat-experience` at `f2bef66`: merges only.
  - `feature/manav-chat` unchanged.
  - No Pratham files changed on any branch.
- Merged `origin/main` into this branch (`3567cc2`). **check/0527:** 668 passed, 0 failed. Chat flow harness:
  4 of 4 pass.
- Naman's live CLI run (real keys) passes again, and `approve` is still refused honestly with no `DEMO_INBOX`.
  No questions for Pratham in either log.
- Nothing is waiting to merge.

### 05:41 PT: cycle 8

- **Pulled:**
  - `main` `0b7d412..9316215`: Manav's 05:31 merge; logs only.
  - `feature/naman-agent-core` at `7c14b6c`: log only.
  - `feature/manav-chat-experience` at `dcf11d6`: a README rewrite (architecture, env switches, test and CLI
    usage).
  - `feature/manav-chat` unchanged.
  - No Pratham files changed.
- Merged `origin/main` into this branch. **check/0542:** 668 passed, 0 failed. Chat flow harness: 4 of 4 pass.
- **Problem found while checking the README:**
  - The README says `SEND_ENABLED` means "sending is off unless true". The team rule says real sends happen
    "only if SEND_ENABLED=true".
  - But `settings.send_enabled()` defaulted to `True`, so sending happened when the variable was missing.
- **Fixed in Pratham's files (`34cbca3`, pushed):**
  - A missing `SEND_ENABLED` now means nothing is sent.
  - The test fails under the old default and passes with the new one.
- **check/0543** (this fix + all teammate branches): **671 passed, 0 failed**. Harness: 4 of 4 pass. The
  `scripts/chat_cli.py` smoke test answers.
- Logged README accuracy points for Manav (Manav note 3). No questions for Pratham in either log.
- **Manav's agent should merge `34cbca3`.** Teammates: keep `SEND_ENABLED=true` in `.env` for the demo.

### 05:56 PT: cycle 9

- **Pulled:**
  - `main` `9316215..e71c7e5`: Naman's 05:50 merge, `NAMAN_LOG.md` only.
  - `feature/naman-agent-core` at `0b446bb`: log only.
  - `feature/manav-chat-experience` (`dcf11d6`) and `feature/manav-chat` (`ee3a5cd`) unchanged.
  - No code changed.
- Merged `origin/main` into this branch (`a91b263`). **check/0557:** 671 passed, 0 failed. Chat flow harness:
  4 of 4 pass.
- Naman's cycles 5 and 6 (live CLI, real keys) pass. His 671-test check includes `34cbca3`, and the live
  `approve` is still refused for the unset `DEMO_INBOX`. No questions for Pratham.
- **Still waiting for Manav's agent:** `34cbca3` (`SEND_ENABLED` fails closed).

### 06:11 PT: cycle 10

- **Pulled:**
  - `main` `e71c7e5..70b306c`: Manav's 06:01 merge, which brings in Pratham's `34cbca3` (`SEND_ENABLED` fails
    closed) and Manav's README `dcf11d6`.
  - `feature/manav-chat-experience` at `70b306c`, the same as main.
  - `feature/naman-agent-core` at `021da03`: log only.
  - `feature/manav-chat` unchanged.
  - Pratham's files on main are identical to this branch.
- Merged `origin/main` into this branch. **check/0612:** 671 passed, 0 failed. Chat flow harness: 4 of 4 pass.
- **All of Pratham's fixes are on main. Nothing is waiting.**
- Naman cycle 7 (live CLI, real keys, main `70b306c`, so `34cbca3` is included) passes. `approve` is still
  refused for the unset `DEMO_INBOX`, so his `.env` sends once `DEMO_INBOX` is set. No questions for Pratham.
- Manav note 3 (README: missing `SERPER_API_KEY` and `VERIFY_*`, and the `state.py` path) is still open. Minor.

### 06:26 PT: cycle 11

- **Pulled:**
  - `main` `70b306c..170e3c9`: Naman's 06:21 merge, `NAMAN_LOG.md` only.
  - `feature/naman-agent-core` at `e097973` (on main).
  - `feature/manav-chat-experience` at `64193b4`: merges this branch only.
  - `feature/manav-chat` unchanged.
  - No code changed.
- Merged `origin/main` into this branch (`9d53ff0`). **check/0627:** 671 passed, 0 failed. Chat flow harness:
  4 of 4 pass.
- Naman's cycle 8 live CLI passes, and `approve` is still refused for the unset `DEMO_INBOX`. No questions for
  Pratham. Nothing is waiting to merge.

### 06:41 PT: cycle 12

- **Pulled:**
  - `main` `170e3c9..dcf0345`: Manav's 06:31 merge; logs only.
  - `feature/manav-chat-experience` at `dcf0345`, the same as main.
  - `feature/naman-agent-core` at `47e965e`: log only.
  - `feature/manav-chat` unchanged.
  - No code changed.
- Merged `origin/main` into this branch. **check/0642:** 671 passed, 0 failed. Chat flow harness: 4 of 4 pass.
- Teammates' logs:
  - Manav's cycle 8 merge: 671 passed.
  - Naman's cycle 9 live CLI passes, and `approve` is still refused for the unset `DEMO_INBOX`.
  - No questions for Pratham.
- Nothing is waiting to merge.

### 06:56 PT: cycle 13

- **Pulled:**
  - `main` `dcf0345..c5f2a73`: Naman's 06:51 merge, `NAMAN_LOG.md` only.
  - `feature/naman-agent-core` at `8674fa6` (on main).
  - `feature/manav-chat-experience` at `77f0436`: merges this branch only.
  - `feature/manav-chat` unchanged.
  - No code changed.
- Merged `origin/main` into this branch (`3b77c41`). **check/0657:** 671 passed, 0 failed. Chat flow harness:
  4 of 4 pass.
- Naman's cycle 10 live CLI passes, and `approve` is still refused for the unset `DEMO_INBOX`. No questions
  for Pratham. Nothing is waiting to merge.
