# ColdProof

**Cold emails that prove themselves.**

ColdProof is an agent you use inside an ASI:One chat. Paste a job link (or type "Role at Company") and it:

1. reads the role from the company's public job posting,
2. finds the right person and an email address for them, with a confidence label and its source,
3. drafts a short email in which every claim about you links to your real GitHub code,
4. removes any claim it cannot prove, and shows you what it removed.

Nothing is sent until you type `approve N`.

## Rules it never breaks

1. **The LLM never writes an email address.** An address must appear word for word on a page ColdProof fetched, or come from the deterministic generator. Code checks this before any address reaches you or Gmail.
2. **Human review before anything executes.** No email, follow-up, or calendar event without an explicit `approve N` for that item.
3. **No unproven claims.** Each claim cites a GitHub line that exists and matches a job requirement. Other sentences are deleted and listed.
4. **No LinkedIn access.** Search-result titles and snippets only, or text you paste.
5. **Limits.** At most 5 new emails a day, 1 per company, 1 follow-up, and it stops for good on any decline or opt-out.
6. **Honest states.** "Sent" needs a Gmail message ID. "Replied" needs a stored reply. "Booked" needs a calendar event ID.
7. **Demo safety.** In demo mode every send goes to a labeled test inbox.

## How to use it (in ASI:One)

1. `setup`: send your GitHub username and paste your resume text.
2. Paste a job link, or type "Backend Engineer at Acme". You get a review card.
3. `approve N` sends item N. `edit N <note>` redrafts it. `skip N` drops it. `status` lists everything.

## Status

This is a hackathon build. Working on the agent side: Chat Protocol, a registered Agentverse mailbox, and the command handlers. The research pipeline (GitHub ledger, job-posting reader, email finder, Gmail send) is being integrated by the team. Where that code is missing, the agent says so and marks fixture output with `[FIXTURE]`.

## Run it

Requires Python 3.11+.

```bash
python3 -m venv .venv
./.venv/bin/pip install "uagents==0.25.5" "uagents-core==0.4.9" python-dotenv certifi
cp .env.example .env     # fill in values; never commit .env
./.venv/bin/python main.py
```

Required in `.env`: `AGENT_SEED`, `AGENTVERSE_API_KEY`. Optional: `AGENT_PORT` (default 8001), `DEMO_MODE`, `DEMO_INBOX`, `MAX_EMAILS_PER_DAY`.

On startup, the agent prints its address and an Agentverse inspector link. It registers itself as a mailbox agent using `AGENTVERSE_API_KEY`.

## Test

```bash
./.venv/bin/python -m py_compile main.py concierge/*.py
```

Unit and flow tests (`tests/test_cards.py`, `tests/test_agent_flow.py`) are not written yet.

## Team

Naman (agent reasoning and pipeline), Pratham (backend, state, email finder, Gmail and Calendar), Manav (chat experience, demo, submission).
