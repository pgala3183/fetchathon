"""Environment-backed settings (owner: Pratham).

Values are read from the process environment on every call, so tests can monkeypatch them and a
changed `.env` takes effect on restart. `.env` is loaded once, without overriding variables that are
already set. Secrets are never logged or printed from here.
"""
from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv(override=False)

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_int(name: str, default: int) -> int:
    raw = env_str(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def env_bool(name: str, default: bool) -> bool:
    raw = env_str(name).lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    return default


def db_path() -> Path:
    return Path(env_str("COLDPROOF_DB", "./coldproof.db"))


def max_emails_per_day() -> int:
    return max(0, env_int("MAX_EMAILS_PER_DAY", 5))


def demo_mode() -> bool:
    return env_bool("DEMO_MODE", True)  # safe default: nothing reaches a real person by accident


def demo_inbox() -> str:
    return env_str("DEMO_INBOX").lower()


def send_enabled() -> bool:
    return env_bool("SEND_ENABLED", False)  # fail closed: nothing is sent unless SEND_ENABLED=true is set


def user_timezone() -> ZoneInfo:
    return ZoneInfo(env_str("USER_TIMEZONE", "America/Los_Angeles") or "America/Los_Angeles")


def followup_after_business_days() -> int:
    return max(1, env_int("FOLLOWUP_AFTER_BUSINESS_DAYS", 5))


def verify_provider() -> str:
    return env_str("VERIFY_PROVIDER", "none").lower() or "none"


def verify_budget() -> int:
    return max(0, env_int("VERIFY_BUDGET", 40))


def fixtures_enabled() -> bool:
    return env_bool("COLDPROOF_FIXTURES", False)


def mask_address(address: str) -> str:
    """`dana.lee@acme.com` -> `d***@acme.com` (demo subjects, logs)."""
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


def log_address(address: str) -> str:
    """Addresses are redacted in logs unless LOG_LEVEL=DEBUG."""
    return address if env_str("LOG_LEVEL").upper() == "DEBUG" else mask_address(address)


def google_client_secret_file() -> Path:
    return Path(env_str("GOOGLE_CLIENT_SECRET_FILE", "./secrets/client_secret.json"))


def google_token_file() -> Path:
    return Path(env_str("GOOGLE_TOKEN_FILE", "./secrets/token.json"))
