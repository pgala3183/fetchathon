# PRATHAM_LOG: backend maintenance (Dec 5, 04:04 to 09:30 PT)

Branch: `feature/pratham-backend-integrations`. Manav's agent is the only one that merges into `main`.
Each cycle: fetch, merge `origin/main` into this branch, merge Naman's and Manav's branches into a local
`check/<HHMM>` (never pushed), run the full `pytest` and the chat flow, fix Pratham's files only, log the rest.

## Summary at 9:30 AM PT

_Written at 9:30._

## Waiting for Manav's agent to merge into main

| Commit | What | Tests |
| --- | --- | --- |
| `95db7ec` | `state.status_rows()` returns `updated_at` in `USER_TIMEZONE`. Before, the status card showed UTC as local time (12:09 instead of 04:09 PT). | `tests/test_state.py::test_status_rows_updated_at_is_user_local_time` |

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
- There is no chat CLI script in the repo. The chat flow is checked with a local harness that calls
  `concierge.agent.handle_text` with Naman's fake world (`tests/test_pipeline.py::world`) plus the Gmail and
  Calendar fakes. Nothing real is sent.

## Notes for Naman/Manav

**Manav**

1. **`setup` in chat never runs.** `concierge/agent.py:_setup` still replies "Setup is not connected yet.
   Nothing was changed or sent." But `pipeline.run_setup(github_user, resume_text, emit)` and
   `concierge.intents.parse(text)` now exist on main. So the chat flow is blocked at step 1, and a new user
   always gets "Run setup first" when they paste a job link. Suggested fix: in `_setup`, call
   `intent = await intents.parse(text)`, then
   `ledger = await _run_with_watchdog(pipeline.run_setup(intent.github_user, intent.resume_text or "", emit=_progress_sender(send)), send)`
   and send `cards.render_setup(ledger)`.
2. **Two tests are out of date now that the pipeline exists.** These fail with
   `ValueError: too many values to unpack (expected 1)`:
   - `tests/test_agent_flow.py::test_edit_says_not_connected_until_pipeline_exists`
   - `tests/test_agent_flow.py::test_new_target_says_not_connected_until_pipeline_exists`

   The agent now replies with two messages: `"✕ Run setup first: send your GitHub username and resume."` and
   the NO_EVIDENCE text. Suggested fix: assert the NO_EVIDENCE reply when there is no ledger, or seed a ledger
   and fake the pipeline.
3. **The "Draft ready" line is dropped.** `MAX_PROGRESS_LINES = 8`, but `run_new_target` emits 9 events, so
   `"✓ Draft ready: 1 proven claim, 1 removed"` never reaches chat. Suggested fix: raise the cap to 10.
4. Optional: `cards.render_status` formats `updated_at` directly. It's now local time from the backend
   (`95db7ec`), so `r.updated_at.astimezone(...)` isn't needed.

**Naman**

1. **`evidence/github.py:74` crashes on Windows.** `strftime("%-I:%M %p %Z")` raises `ValueError: Invalid format
   string` there (`%-I` is glibc/macOS only). It fails `tests/test_ledger.py::test_rate_limit_mentions_reset`,
   and a real GitHub rate limit would turn into an INTERNAL error instead of the reset-time message. Suggested
   fix: `when.astimezone(tz).strftime("%I:%M %p %Z").lstrip("0")`.

## Cycle log

### 04:04 to 04:20 PT: cycle 1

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
