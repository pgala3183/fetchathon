"""BUILD_SPEC hard rule 1: the LLM never writes an email address."""
from __future__ import annotations

import pytest

import db
from contracts import ColdProofError, FoundAddress
from finder import generate, guard, pipeline, provenance, verify
from tests.fakes import FakeExtractor, FakeVerifier, make_person, make_role


@pytest.fixture(autouse=True)
def fake_mx(monkeypatch):
    async def mx(domain: str):
        return f"mx.{domain}"
    monkeypatch.setattr(verify, "mx_lookup", mx)


def _all_addresses(outcome) -> set[str]:
    results = [outcome.best, *outcome.alternatives, outcome.recruiting_fallback]
    return {r.address for r in results if r is not None}


async def test_bs01_address_rule_invented_address_never_reaches_output():
    # The page we fetched has no email addresses at all; the "LLM" invents one anyway.
    invented = FoundAddress(address="fake@acme.com", source_url="https://acme.com/team",
                            person_name="Priya Raman", is_shared_inbox=False)
    extractor = FakeExtractor(person_addresses=[invented], domain_addresses=[invented],
                              pages={"https://acme.com/team": "Meet Priya Raman, our engineering manager."})
    outcome = await pipeline.find_email(make_person(), make_role(), extractor, verifier=FakeVerifier())

    addresses = _all_addresses(outcome)
    assert "fake@acme.com" not in addresses
    for address in addresses:      # everything left is on a fetched page or came from the generator
        assert provenance.page_contains(address) or provenance.is_generated(address)
    violations = db.fetchall("SELECT detail_json FROM audit WHERE action = 'address_rule_violation'")
    assert violations and "fake@acme.com" in violations[0]["detail_json"]


def test_guard_rejects_unknown_and_audits():
    with pytest.raises(ColdProofError) as exc:
        guard.assert_address_allowed("nobody@acme.com")
    assert exc.value.code == "ADDRESS_RULE_VIOLATION"
    assert db.fetchone("SELECT COUNT(*) AS n FROM audit WHERE action = 'address_rule_violation'")["n"] == 1


def test_guard_accepts_page_and_generated_addresses_and_remembers_them():
    provenance.record_page("https://acme.com/press", "Press: Dana Lee (dana.lee@acme.com)")
    guard.assert_address_allowed("Dana.Lee@Acme.com")
    (address, _), *_ = generate.candidates(make_person(), "acme.com", "first.last")
    guard.assert_address_allowed(address)
    # after a restart the in-memory registry is empty, but address_provenance still proves both
    provenance.clear()
    guard.assert_address_allowed("dana.lee@acme.com")
    guard.assert_address_allowed(address)


def test_verbatim_means_the_whole_address():
    provenance.record_page("https://acme.com/a", "write to ba@acme.com or a@acme.com.au")
    assert provenance.page_contains("a@acme.com") == []
    assert provenance.page_contains("ba@acme.com") == ["https://acme.com/a"]
    provenance.record_page("https://acme.com/b", "Contact: a@acme.com.")
    assert provenance.page_contains("a@acme.com") == ["https://acme.com/b"]


def test_probe_address_can_never_pass_the_guard():
    assert not guard.is_allowed(generate.probe_address("acme.com"))


def test_malformed_address_rejected():
    provenance.record_page("https://x.test", "not-an-address@")
    assert not guard.is_allowed("not-an-address@")
