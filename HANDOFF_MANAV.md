# Handoff: Manav (ColdProof chat experience)

Status as of the last build, Sat Dec 5 2026. Nothing is committed or pushed.

## What works (verified)

- **Mailbox registration, programmatically.** The agent's own `/connect` route (the one the inspector uses) was called once with `AGENTVERSE_API_KEY` from `.env`. It returned `success: true` and the log said "Successfully registered as mailbox agent in Agentverse". After a restart, the "Agent mailbox not found" warning is gone.
- **Agent registration.** Manifest published (`AgentChatProtocol`), Almanac registration successful. The "not enough funds" line refers to the testnet contract and does not block mailbox use.
- **Agent address:** `agent1q0752hhgtc4crn2wykzgn5zp8jtphgp3968s0cl7a2zng7t5f5g8gheaprn`. Display name: `ColdProof`. Description and README (`README.md`) are set.
- **Chat Protocol** with ack-first, per-sender lock, task tracking, and a concurrency-safe handler. Verified with a mocked `send` and pytest.
- **Command routing** (`concierge/agent.py`): `hi`, `help`, `status`, `show fixture`, `approve N`, `edit N <note>`, `skip N`. `approve`/`edit`/`skip` never send anything; they reply "not connected yet".
- **Card rendering** (`concierge/cards.py`): review card with demo-mode address masking, removed-claim line, `[FIXTURE]` tag. Honesty rules: "Sent" needs a Gmail message ID; status never shows "sent" without one.
- **Tests:** `./.venv/bin/python -m pytest -q` → 13 passed (`tests/test_cards.py`, `tests/test_agent_flow.py`).

## What is untested

- **ASI:One end to end.** I cannot open ASI:One. Nothing has been typed into it.
- **The four CP0 probes** (see below) have not been answered.
- **Discoverability.** Whether ASI:One search finds "ColdProof" has not been checked. Check Agentverse "My Agents" to confirm the agent is listed.
- **Rendering of the fixture card** in ASI:One (Markdown, table, long messages).

## Blockers / not built

- **No pipeline.** `setup`, `new_target`, real `approve` (Gmail send), and `edit` are not connected. They need Naman's `intents`/`pipeline` and Pratham's `state`/`gmail`.
- **Missing shared files.** `coldproof/contracts.py`, `db.py`, `.env.example`, `requirements.txt`, `.gitignore` (partly: I created one with `.env`, `secrets/`, `*.db`, `token.json`, `.venv/`, `__pycache__/`). These belong to Pratham.
- **Address guard.** `finder/guard.py` doesn't exist yet, so cards don't call `assert_address_allowed`. Demo mode masks the address; that is not a substitute.
- **Fixture shape not confirmed.** `fixtures/review_items_acme.json` follows the plan's `ReviewItem` shape by hand. Naman and Pratham need to confirm it against `contracts.py`.

## Things to know

- **Probes are on in the running agent** (`COLDPROOF_PROBES=1`). Remove the env var or `concierge/probes.py` before submission.
- **`COLDPROOF_FIXTURES`** defaults to `0` in `.env`. Set it to `1` only for local demos; fixture output is tagged `[FIXTURE]`.
- **SSL fix.** `main.py` sets `SSL_CERT_FILE` to the `certifi` bundle before importing `uagents`. This is needed on this Mac's Python, not a security bypass.
- **Keys exposed in chat.** The Downloads `env` file was read into this conversation, so the API keys in it (Agentverse, ASI:One, Tavily, Serper) should be rotated. `.env` is gitignored.

## Exact steps when you wake up

1. **Run the four CP0 probes in ASI:One.** Start a chat with ColdProof (Agentverse "Chat with agent" or ASI:One search). Send these, in order:
   - `probe a`: do all three messages show? (A)
   - `probe b`: wait 60 s, then see if a message appears without typing. (B)
   - `probe c`: does bold, the link, the table, and the code block render? (C)
   - `probe d 90`: does the reply after 90 s arrive? Try `probe d 150` if it does. Note how long the wait was before it gave up. (D)
   - Record the answers in the team chat.
2. **Check that the agent is listed** in Agentverse "My Agents" and that the README and description show.
3. **Gmail sign-in** (Pratham's OAuth setup, not built yet). Once `scripts/google_auth.py` exists and `secrets/client_secret.json` is in place, run it once. You do this; it needs your Google account.
4. **Demo inputs** (decide by 3:00): demo GitHub account, a live Greenhouse posting, `DEMO_INBOX` (currently blank in `.env`).
5. **Commit** when you are happy: the project is not a git repo yet, and the team branch is `feature/manav-chat-experience`. Nothing has been pushed.

## Running the agent

```bash
cd /Users/manavnayanbhaipatel/Desktop/ColdProof
COLDPROOF_PROBES=1 ./.venv/bin/python main.py
```

The background process started for this build logs to `/private/tmp/claude-501/coldproof_live7.log`. It stops when you stop it or restart this machine.
