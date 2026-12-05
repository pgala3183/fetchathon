"""One-time Google sign-in for Gmail + Calendar (owner: Pratham).

    python scripts/google_auth.py

Opens a browser for the OAuth consent screen (desktop app, testing mode; your account must be a test
user) and writes the token to GOOGLE_TOKEN_FILE (default ./secrets/token.json, git-ignored).
Scopes: gmail.send, gmail.readonly, calendar.events, calendar.freebusy.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: E402

import settings  # noqa: E402
from mailroom.google_api import SCOPES  # noqa: E402


def main() -> int:
    secret = settings.google_client_secret_file()
    if not secret.exists():
        print(f"Missing OAuth client file: {secret}. Download it from Google Cloud Console "
              "(APIs & Services > Credentials > OAuth client ID > Desktop app) and set GOOGLE_CLIENT_SECRET_FILE.")
        return 1
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    token = settings.google_token_file()
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(creds.to_json(), encoding="utf-8")
    print(f"Saved Google token to {token} with scopes: {', '.join(s.rsplit('/', 1)[-1] for s in SCOPES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
