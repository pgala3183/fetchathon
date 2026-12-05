"""Shared test setup: every test gets its own SQLite file and a clean, known environment."""
from __future__ import annotations

import pytest

import db
from finder import provenance

# Backend settings every test starts from; a developer's real .env never leaks into tests.
TEST_ENV = {
    "DEMO_MODE": "true",
    "DEMO_INBOX": "demo-inbox@example.test",
    "MAX_EMAILS_PER_DAY": "5",
    "SEND_ENABLED": "true",
    "VERIFY_PROVIDER": "none",
    "VERIFY_BUDGET": "40",
    "USER_TIMEZONE": "America/Los_Angeles",
    "FOLLOWUP_AFTER_BUSINESS_DAYS": "5",
    "COLDPROOF_FIXTURES": "0",
}
CLEARED_ENV = ("VERIFY_API_KEY", "VERIFY_API_PROVIDER", "REACHER_URL", "TAVILY_API_KEY")


@pytest.fixture(autouse=True)
def isolated_backend(tmp_path, monkeypatch):
    monkeypatch.setenv("COLDPROOF_DB", str(tmp_path / "coldproof-test.db"))
    for key, value in TEST_ENV.items():
        monkeypatch.setenv(key, value)
    for key in CLEARED_ENV:
        monkeypatch.delenv(key, raising=False)
    db.reset()
    provenance.clear()
    try:
        from finder import verify
        verify.reset_budget()
    except (ImportError, AttributeError):
        pass
    yield
    db.reset()
    provenance.clear()
