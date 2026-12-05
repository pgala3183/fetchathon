"""Google OAuth credentials and API clients for Gmail + Calendar (owner: Pratham).

The token comes from `python scripts/google_auth.py` (desktop OAuth flow, app in testing mode).
A client is built per operation: googleapiclient objects are not thread-safe, and we call them from
`asyncio.to_thread`. `cache_discovery=False` uses the discovery document bundled with the library.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

import settings
from contracts import ColdProofError, Stage

log = logging.getLogger("coldproof.google")

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.freebusy",   # freebusy.query is not covered by calendar.events
]

_refresh_lock = threading.Lock()


def _auth_error(stage: Stage, detail: str) -> ColdProofError:
    return ColdProofError(stage, "GMAIL_AUTH", f"Google sign-in {detail}; run python scripts/google_auth.py again.")


def load_credentials(stage: Stage = "send") -> Credentials:
    path = settings.google_token_file()
    if not path.exists():
        raise _auth_error(stage, "is missing")
    with _refresh_lock:
        creds = Credentials.from_authorized_user_file(str(path), SCOPES)
        if creds.valid:
            return creds
        if not (creds.expired and creds.refresh_token):
            raise _auth_error(stage, "is invalid")
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise _auth_error(stage, "expired") from exc
        except TransportError as exc:
            raise ColdProofError(stage, "GMAIL_AUTH", "Couldn't reach Google to refresh sign-in. Try again.",
                                 retryable=True) from exc
        path.write_text(creds.to_json(), encoding="utf-8")
        return creds


def build_service(api: str, version: str, stage: Stage = "send") -> Any:
    return build(api, version, credentials=load_credentials(stage), cache_discovery=False)
