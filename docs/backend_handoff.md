# Backend handoff (Pratham)

How to call the backend from the pipeline (Naman) and the agent (Manav). Everything speaks the models in
`contracts.py` (CONTRACT_VERSION 1.0). Run `pytest` from the repo root; tests use a temp DB and fakes, no keys.

## Setup

```powershell
python -m venv .venv; .venv\Scripts\activate; pip install -r requirements.txt
copy .env.example .env      # fill in keys; DEMO_MODE=true + DEMO_INBOX for the demo
python scripts/google_auth.py   # once: Gmail + Calendar sign-in -> secrets/token.json
python scripts/smoke_ats.py     # live check: Greenhouse / Lever / Ashby
python -m scout.ats "https://boards.greenhouse.io/<board>/jobs/<id>"
```

## For Naman (pipeline)

```python
from scout.ats import fetch_posting                     # async (url, role_text) -> PostingRaw
from finder.provenance import record_page               # call for EVERY page you fetch, before using its text
from finder.pipeline import find_email, save_outcome
from concierge import state
import db

posting = await fetch_posting(url, role_text)           # POSTING_CLOSED on 404; never opens linkedin.com
role = await read_role(posting)
target_id = state.create_target(role)                   # state "new"
state.transition(target_id, "researched")               # then contact_found, drafted, awaiting_review
contact_ids = db.save_people(target_id, people)
outcome = await find_email(people[0], role, LLMAddressExtractor())
email_id = save_outcome(contact_ids[0], outcome)        # None if no address was found
item_no = db.save_draft(target_id, email_id, checked_draft, contact_id=contact_ids[0],
                        warnings=[...], recruiting_fallback=outcome.recruiting_fallback)
review_item = db.get_review_item(item_no)               # ReviewItem for the card
# on a pipeline error: state.transition(target_id, "failed")
# edit N: db.supersede_draft(N), then save the new draft
```

The extractor must return only addresses that are verbatim in a page you passed to `record_page`; the guard
drops anything else and logs an audit row. `find_email` never needs addresses from you for generated
candidates: `finder/generate.py` is the only place addresses are built.

The reply scheduler calls, at run time: `mailroom.replies.classify(reply)`,
`mailroom.replies.draft_response(reply, label, slots)`, `mailroom.replies.draft_followup(target_id)` and
`writer.checker.check(raw, ledger, role)`. Until they exist, a tick reports replies without a draft.

## For Manav (agent)

```python
from concierge import state
from mailroom import gmail, scheduler

res = state.approve(n)          # ApprovalResult; raises ColdProofError(UNKNOWN_ITEM) only if item n never existed
if res.ok:
    outcome = await gmail.execute(n)    # SendOutcome: send.status sent|refused|failed, gmail_message_id, new_state
state.skip(n)                   # ApprovalResult
state.status_rows()             # list[StatusRow]; IDs appear only if really stored

# every 30 s (overlapping ticks return []):
notices = await scheduler.tick()        # list[ReplyNotice]: reply | followup_due | bounce
```

Show "sent" only when `outcome.send.status == "sent"` (it then always has `gmail_message_id`). If
`outcome.send.error` is set on a sent reply, the email went out but the calendar event did not.
`ColdProofError.user_message` is always safe to show in chat.

## Status

| Feature | Status | Evidence |
| --- | --- | --- |
| DB, schema, helpers | VERIFIED PASS | `tests/test_db.py` |
| State machine, approval gate, limits, audit | VERIFIED PASS | `tests/test_state.py` (bs07, one per company, suppression, concurrent approvals) |
| ATS fetch | VERIFIED PASS | `tests/test_ats.py`; live `scripts/smoke_ats.py`: Greenhouse, Lever, Ashby all live |
| Address rule (guard + provenance) | VERIFIED PASS | `tests/test_address_rule.py` (bs01) |
| Formats, generator, scoring | VERIFIED PASS | `tests/test_finder_*.py` (bs02, bs03, bs04) |
| MX lookup | VERIFIED PASS | live lookups (real domain, nonexistent domain -> NO_DOMAIN) |
| Verification API backends | PARTIALLY VERIFIED | mapping tested on mocked responses; no real call yet (needs `VERIFY_API_KEY`) |
| Gmail send / execute | PARTIALLY VERIFIED | `tests/test_mailroom.py` (bs06, bs08, idempotency, concurrency, crash after send); no real send yet (needs OAuth token + `DEMO_INBOX`) |
| Reply polling, stop rule, follow-ups | PARTIALLY VERIFIED | mocked Gmail threads (bs09, dedupe, bounce, auto-reply); live reply not yet run |
| Calendar slots + event | PARTIALLY VERIFIED | mocked Calendar; no real event yet |

Still to do with real accounts: one real verification call, one real Gmail send to `DEMO_INBOX` (check the
message ID in that inbox and the `approved -> sent` audit rows), one live reply, one real Calendar event.

## Notes

- Schema additions beyond BUILD_SPEC are marked `ADDITION` in `db.py`.
- OAuth scopes: `gmail.send`, `gmail.readonly`, `calendar.events`, and `calendar.freebusy` (free/busy is not
  covered by `calendar.events`). Re-run `scripts/google_auth.py` if a token was made without it.
- `VERIFY_PROVIDER=api` with `VERIFY_API_PROVIDER=emailable|hunter`; with no key, checks are off and labels
  cap at medium ("mailbox not checked").
- Logs redact addresses (`d***@acme.com`) unless `LOG_LEVEL=DEBUG`.
