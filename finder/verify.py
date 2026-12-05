"""Mailbox verification backends, catch-all test and MX lookup (owner: Pratham).

VERIFY_PROVIDER picks the backend: `api` (recommended; VERIFY_API_PROVIDER = emailable | hunter, with
VERIFY_API_KEY), `reacher` (self-hosted Reacher at REACHER_URL; needs port 25), or `none`.
Every result maps to: valid | invalid | catch_all | unknown | not_checked. `not_checked` means we did not
get an answer from the provider (no key, auth/quota error, or VERIFY_BUDGET used up) and is never
presented as a check. Calls per process are capped by VERIFY_BUDGET (default 40).

Provider response fields were checked against the providers' current docs on 2026-12-05:
  Emailable GET https://api.emailable.com/v1/verify?email=&api_key=  -> state, accept_all
  Hunter    GET https://api.hunter.io/v2/email-verifier?email=&api_key= -> data.status (202 = still running)
"""
from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

import dns.exception
import dns.resolver
import httpx

import net
import settings
from contracts import CheckResult, ColdProofError
from finder import generate

log = logging.getLogger("coldproof.verify")

CHECK_TIMEOUT = 15.0
MX_TIMEOUT = 5.0


class VerifyBackend(Protocol):
    async def check(self, address: str) -> CheckResult: ...


class NoneBackend:
    async def check(self, address: str) -> CheckResult:
        return "not_checked"


# ---------- verification APIs ----------
def _emailable(data: dict[str, Any]) -> CheckResult:
    state = data.get("state")
    if state == "deliverable":
        return "valid"
    if state == "undeliverable":
        return "invalid"
    if state == "risky" and data.get("accept_all"):
        return "catch_all"
    return "unknown"


def _hunter(data: dict[str, Any]) -> CheckResult:
    d = data.get("data") or {}
    status = d.get("status")
    if status == "valid":
        return "valid"
    if status in ("invalid", "disposable"):
        return "invalid"
    if status == "accept_all":
        return "catch_all"
    if status == "webmail":
        return "valid" if d.get("result") == "deliverable" else "unknown"
    return "unknown"


@dataclass(frozen=True)
class ApiProvider:
    url: str
    parse: Callable[[dict[str, Any]], CheckResult]


API_PROVIDERS: dict[str, ApiProvider] = {
    "emailable": ApiProvider("https://api.emailable.com/v1/verify", _emailable),
    "hunter": ApiProvider("https://api.hunter.io/v2/email-verifier", _hunter),
}


class ApiBackend:
    def __init__(self, provider: str, api_key: str) -> None:
        if provider not in API_PROVIDERS:
            raise ValueError(f"unknown VERIFY_API_PROVIDER {provider!r}; use one of {sorted(API_PROVIDERS)}")
        self.name, self.provider, self.api_key = provider, API_PROVIDERS[provider], api_key

    async def check(self, address: str) -> CheckResult:
        async with net.client(CHECK_TIMEOUT) as c:
            try:
                r = await net.request(c, "GET", self.provider.url, params={"email": address, "api_key": self.api_key})
            except httpx.TimeoutException:
                return "unknown"
            except httpx.HTTPError as exc:
                log.warning("verify unreachable", extra={"provider": self.name, "error": type(exc).__name__})
                return "not_checked"
        if r.status_code == 200:
            try:
                return self.provider.parse(r.json())
            except ValueError:
                return "unknown"
        if r.status_code in (202, 222):       # Hunter: verification still running / SMTP hiccup
            return "unknown"
        log.warning("verify refused", extra={"provider": self.name, "status": r.status_code})
        return "not_checked"                   # bad key, out of credits, rate limited: no answer


class ReacherBackend:
    """Self-hosted Reacher (POST /v0/check_email). Needs outbound port 25, so laptops only."""

    def __init__(self, base_url: str) -> None:
        self.url = base_url.rstrip("/") + "/v0/check_email"

    async def check(self, address: str) -> CheckResult:
        async with net.client(CHECK_TIMEOUT * 4) as c:   # SMTP conversations are slow
            try:
                r = await net.request(c, "POST", self.url, json={"to_email": address}, retries=1)
            except httpx.TimeoutException:
                return "unknown"
            except httpx.HTTPError:
                return "not_checked"
        if r.status_code != 200:
            return "not_checked"
        data = r.json()
        if (data.get("smtp") or {}).get("is_catch_all"):
            return "catch_all"
        return {"safe": "valid", "invalid": "invalid"}.get(data.get("is_reachable"), "unknown")


# ---------- budget ----------
_budget_lock = threading.Lock()
_budget_used = 0


def reset_budget() -> None:
    global _budget_used
    with _budget_lock:
        _budget_used = 0


def budget_used() -> int:
    return _budget_used


class Budgeted:
    """Caps real verification calls per process at VERIFY_BUDGET; past it, results are not_checked."""

    def __init__(self, inner: VerifyBackend, budget: int) -> None:
        self.inner, self.budget = inner, budget

    async def check(self, address: str) -> CheckResult:
        global _budget_used
        with _budget_lock:
            if _budget_used >= self.budget:
                return "not_checked"
            _budget_used += 1
        return await self.inner.check(address)


def get_backend() -> VerifyBackend:
    provider = settings.verify_provider()
    if provider == "api":
        key = settings.env_str("VERIFY_API_KEY")
        if not key:
            log.warning("VERIFY_PROVIDER=api but VERIFY_API_KEY is empty; mailbox checks are off")
            return NoneBackend()
        inner: VerifyBackend = ApiBackend(settings.env_str("VERIFY_API_PROVIDER", "emailable").lower(), key)
    elif provider == "reacher":
        url = settings.env_str("REACHER_URL")
        if not url:
            log.warning("VERIFY_PROVIDER=reacher but REACHER_URL is empty; mailbox checks are off")
            return NoneBackend()
        inner = ReacherBackend(url)
    else:
        return NoneBackend()
    return Budgeted(inner, settings.verify_budget())


# ---------- catch-all + MX ----------
async def catch_all_test(domain: str, backend: VerifyBackend) -> Optional[bool]:
    """True if the domain accepts a random impossible address; False if it rejects it; None if unknown."""
    result = await backend.check(generate.probe_address(domain))
    if result in ("valid", "catch_all"):
        return True
    if result == "invalid":
        return False
    return None


def _resolve_mx(domain: str) -> Optional[str]:
    try:
        answer = dns.resolver.resolve(domain, "MX", lifetime=MX_TIMEOUT)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer) as exc:
        raise ColdProofError("email", "NO_DOMAIN", f"{domain} doesn't receive email (no MX record).") from exc
    except (dns.exception.Timeout, dns.resolver.NoNameservers) as exc:
        log.warning("mx lookup failed", extra={"domain": domain, "error": type(exc).__name__})
        return None
    records = sorted(answer, key=lambda r: r.preference)
    host = str(records[0].exchange).rstrip(".").lower() if records else ""
    if not host:      # RFC 7505 null MX: the domain explicitly accepts no mail
        raise ColdProofError("email", "NO_DOMAIN", f"{domain} doesn't receive email (null MX).")
    return host


async def mx_lookup(domain: str) -> Optional[str]:
    """Lowest-preference MX host; raises NO_DOMAIN if the domain takes no mail; None if DNS is unreachable."""
    return await asyncio.to_thread(_resolve_mx, domain.strip().lower())
