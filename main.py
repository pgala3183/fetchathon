"""ColdProof entry point. Starts the Concierge uAgent on the Agentverse mailbox.

Usage:
    cp .env.example .env   # then fill in values (never commit .env)
    python main.py
"""

import logging
import os
import sys

import certifi

# Set before uagents is imported: it builds its SSL context at import time.
# Some Python installs ship without root certificates, so HTTPS to
# agentverse.ai fails. Use the certifi bundle; verification stays on.
os.environ.setdefault("SSL_CERT_FILE", certifi.where())

from dotenv import load_dotenv  # noqa: E402
from uagents import Agent  # noqa: E402

from concierge.agent import attach_reply_poller, build_protocol  # noqa: E402
import db  # noqa: E402

AGENT_DESCRIPTION = (
    "Cold emails to the right person for a job, where every claim links to "
    "your real GitHub code. Nothing is sent until you approve it."
)


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO)

    seed = os.getenv("AGENT_SEED")
    if not seed:
        sys.exit("AGENT_SEED is not set. Add it to .env (see .env.example).")

    # The name is the Agentverse display name. Address comes from the seed,
    # so renaming does not change the agent address.
    agent = Agent(
        name="ColdProof",
        seed=seed,
        port=int(os.getenv("AGENT_PORT", "8001")),
        mailbox=True,
        description=AGENT_DESCRIPTION,
        readme_path="README.md",
        publish_agent_details=True,
    )
    db.get_conn()  # creates the SQLite schema on first start
    agent.include(build_protocol(), publish_manifest=True)
    attach_reply_poller(agent, period=30.0)
    agent.run()


if __name__ == "__main__":
    main()
