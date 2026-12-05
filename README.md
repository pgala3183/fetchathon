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

## Architecture

```
ASI:One chat
   │  Chat Protocol (uAgents, Agentverse mailbox)
   ▼
main.py  ──►  concierge/   chat handler, cards, commands, reply notices
                  │
                  ├──►  pipeline.py   setup, new target, edit (LLM via llm.py)
                  │        ├── scout/    job posting, people search, nicknames
                  │        ├── finder/   address verification, confidence, guard
                  │        ├── evidence/ GitHub ledger: every claim → a real line
                  │        └── writer/   draft and checker (unproven claims removed)
                  │
                  ├──►  mailroom/     Gmail send, scheduler, reply check, Calendar
                  └──►  db.py, state.py   SQLite state machine (honest states)
```

The chat layer never talks to Gmail or GitHub directly. Commands reach the backend only through `pipeline`, `state`, `mailroom.gmail`, and `mailroom.scheduler`.

## Status

Built and tested end to end in a fake world: setup, job link, review card, `approve`, `edit`, `skip`, `status`, send honesty, and reply notices. The live pieces (GitHub, LLM, Tavily search, Gmail and Calendar sign-in) need keys and a one-time Google sign-in before they run for real.

Output built from test fixtures is marked `[FIXTURE]`. Fixtures are off unless `COLDPROOF_FIXTURES=1`.

## Run it

Requires Python 3.11+.

```bash
python3 -m venv .venv
./.venv/bin/pip install "uagents==0.25.5" "uagents-core==0.4.9" python-dotenv certifi
cp .env.example .env     # fill in values; never commit .env
./.venv/bin/python main.py
```

Required in `.env` to run the agent: `AGENT_SEED`, `AGENTVERSE_API_KEY`.

For the research pipeline: `LLM_PROVIDER` (`asi1` with `ASI1_API_KEY`, or `anthropic` with `ANTHROPIC_API_KEY`), `TAVILY_API_KEY`, `GITHUB_TOKEN`, and `GOOGLE_CLIENT_SECRET_FILE` for Gmail and Calendar (one-time sign-in).

Safety switches: `DEMO_MODE=true` with `DEMO_INBOX` (every send goes to that inbox), `SEND_ENABLED` (sending is off unless true), `MAX_EMAILS_PER_DAY`, `COLDPROOF_FIXTURES` (off by default), `LOG_LEVEL`. Optional: `AGENT_PORT` (default 8001).

On startup, the agent prints its address and an Agentverse inspector link. It registers itself as a mailbox agent using `AGENTVERSE_API_KEY`.

## Test

```bash
./.venv/bin/python -m pytest -o addopts="" -q
```

The suite covers the chat flow (`tests/test_agent_flow.py`), the cards and their honesty rules (`tests/test_cards.py`), and the backend (state, pipeline, guard, Gmail, scheduler). Tests use a temporary database per test and never send real email.

Try the chat without ASI:One, using a scratch database:

```bash
./.venv/bin/python scripts/chat_cli.py    # type 'quit' to exit
```

## Team

Naman (agent reasoning and pipeline), Pratham (backend, state, email finder, Gmail and Calendar), Manav (chat experience, demo, submission).
