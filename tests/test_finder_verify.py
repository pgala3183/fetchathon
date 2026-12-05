from __future__ import annotations

from types import SimpleNamespace

import dns.exception
import dns.resolver
import httpx
import pytest

import net
from contracts import ColdProofError
from finder import verify
from tests.fakes import FakeVerifier


@pytest.fixture
def http(monkeypatch):
    def install(handler):
        monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(handler))
        monkeypatch.setattr(net, "BACKOFF", (0.0, 0.0))
    return install


@pytest.mark.parametrize("body,expected", [
    ({"state": "deliverable", "accept_all": False}, "valid"),
    ({"state": "undeliverable"}, "invalid"),
    ({"state": "risky", "accept_all": True}, "catch_all"),
    ({"state": "risky", "accept_all": False}, "unknown"),
    ({"state": "unknown"}, "unknown"),
])
async def test_emailable_mapping(http, body, expected):
    def handler(r: httpx.Request) -> httpx.Response:
        assert r.url.host == "api.emailable.com" and r.url.params["api_key"] == "k"
        return httpx.Response(200, json=body)
    http(handler)
    assert await verify.ApiBackend("emailable", "k").check("a@acme.com") == expected


@pytest.mark.parametrize("status_code,body,expected", [
    (200, {"data": {"status": "valid", "result": "deliverable"}}, "valid"),
    (200, {"data": {"status": "invalid", "result": "undeliverable"}}, "invalid"),
    (200, {"data": {"status": "accept_all", "result": "risky"}}, "catch_all"),
    (200, {"data": {"status": "disposable"}}, "invalid"),
    (200, {"data": {"status": "webmail", "result": "deliverable"}}, "valid"),
    (200, {"data": {"status": "unknown"}}, "unknown"),
    (202, {}, "unknown"),                  # still verifying
    (401, {}, "not_checked"),              # bad key: no answer, never shown as a check
    (429, {}, "not_checked"),              # rate limited even after retries
])
async def test_hunter_mapping(http, status_code, body, expected):
    http(lambda r: httpx.Response(status_code, json=body))
    assert await verify.ApiBackend("hunter", "k").check("a@acme.com") == expected


async def test_timeout_maps_to_unknown(http):
    def handler(r):
        raise httpx.ReadTimeout("slow", request=r)
    http(handler)
    assert await verify.ApiBackend("emailable", "k").check("a@acme.com") == "unknown"



async def test_raw_tls_error_maps_to_not_checked(http):
    import ssl
    calls = []

    def handler(r):
        calls.append(r)
        raise ssl.SSLError("bad record mac")            # raw OSError, not wrapped by httpx
    http(handler)
    assert await verify.ApiBackend("emailable", "k").check("a@acme.com") == "not_checked"
    assert len(calls) == 3

async def test_reacher_mapping(http):
    replies = iter([{"is_reachable": "safe", "smtp": {"is_catch_all": False}},
                    {"is_reachable": "risky", "smtp": {"is_catch_all": True}},
                    {"is_reachable": "invalid", "smtp": {}}])
    http(lambda r: httpx.Response(200, json=next(replies)))
    backend = verify.ReacherBackend("http://localhost:8080")
    assert [await backend.check("a@acme.com") for _ in range(3)] == ["valid", "catch_all", "invalid"]


def test_get_backend(monkeypatch):
    assert isinstance(verify.get_backend(), verify.NoneBackend)
    monkeypatch.setenv("VERIFY_PROVIDER", "api")
    assert isinstance(verify.get_backend(), verify.NoneBackend)          # no key -> checks off, honestly
    monkeypatch.setenv("VERIFY_API_KEY", "k")
    backend = verify.get_backend()
    assert isinstance(backend, verify.Budgeted) and backend.inner.name == "emailable"
    monkeypatch.setenv("VERIFY_API_PROVIDER", "nope")
    with pytest.raises(ValueError):
        verify.get_backend()


async def test_budget_stops_calls(monkeypatch):
    inner = FakeVerifier(default="valid")
    backend = verify.Budgeted(inner, budget=2)
    results = [await backend.check(f"u{i}@acme.com") for i in range(4)]
    assert results == ["valid", "valid", "not_checked", "not_checked"]
    assert len(inner.checked) == 2


async def test_catch_all_test():
    assert await verify.catch_all_test("acme.com", FakeVerifier(catch_all=True)) is True
    assert await verify.catch_all_test("acme.com", FakeVerifier(catch_all=False)) is False
    assert await verify.catch_all_test("acme.com", FakeVerifier(catch_all=None)) is None


async def test_mx_lookup(monkeypatch):
    records = [SimpleNamespace(preference=20, exchange="alt.mx.acme.com."),
               SimpleNamespace(preference=10, exchange="MX1.acme.com.")]
    monkeypatch.setattr(dns.resolver, "resolve", lambda *a, **k: records)
    assert await verify.mx_lookup("acme.com") == "mx1.acme.com"

    def nx(*a, **k):
        raise dns.resolver.NXDOMAIN()
    monkeypatch.setattr(dns.resolver, "resolve", nx)
    with pytest.raises(ColdProofError) as exc:
        await verify.mx_lookup("nope.invalid")
    assert exc.value.code == "NO_DOMAIN"

    monkeypatch.setattr(dns.resolver, "resolve", lambda *a, **k: [SimpleNamespace(preference=0, exchange=".")])
    with pytest.raises(ColdProofError):
        await verify.mx_lookup("nullmx.example")

    def slow(*a, **k):
        raise dns.exception.Timeout()
    monkeypatch.setattr(dns.resolver, "resolve", slow)
    assert await verify.mx_lookup("acme.com") is None
