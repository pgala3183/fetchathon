from __future__ import annotations

import pytest

import db
from contracts import ColdProofError, DomainInfo, FoundAddress
from finder import pipeline, verify
from tests.fakes import FakeExtractor, FakeVerifier, make_person, make_role

TEAM = "https://acme.com/team"
PRESS = "https://acme.com/press"
CAREERS = "https://acme.com/careers"


@pytest.fixture(autouse=True)
def fake_mx(monkeypatch):
    calls = []

    async def mx(domain: str):
        calls.append(domain)
        return f"mx.{domain}"
    monkeypatch.setattr(verify, "mx_lookup", mx)
    return calls


def fa(address, url, name=None, shared=False) -> FoundAddress:
    return FoundAddress(address=address, source_url=url, person_name=name, is_shared_inbox=shared)


def domain_examples() -> tuple[list[FoundAddress], dict[str, str]]:
    """Three real people at acme.com using `flast`, plus a published jobs@ inbox and an off-domain address."""
    page = ("Contact jsmith@acme.com (John Smith), aruiz@acme.com (Ana Ruiz), lwei@acme.com (Li Wei). "
            "Hiring? jobs@acme.com. Agency: pat@agency.io")
    found = [fa("jsmith@acme.com", PRESS, "John Smith"), fa("aruiz@acme.com", PRESS, "Ana Ruiz"),
             fa("lwei@acme.com", PRESS, "Li Wei"), fa("jobs@acme.com", PRESS, shared=True),
             fa("pat@agency.io", PRESS, "Pat Doe")]
    return found, {PRESS: page}


async def test_found_on_page_exits_early(fake_mx):
    extractor = FakeExtractor(person_addresses=[fa("priya@acme.com", TEAM, "Priya Raman")],
                              pages={TEAM: "Priya Raman - Engineering Manager - priya@acme.com"})
    verifier = FakeVerifier()
    out = await pipeline.find_email(make_person(), make_role(), extractor, verifier=verifier)
    assert out.best.address == "priya@acme.com" and out.best.confidence == "very_high"
    assert out.best.origin == "found_on_page" and out.best.source_url == TEAM
    assert out.best.reason == f"found on {TEAM}"
    assert extractor.calls == ["person"] and verifier.checked == [] and fake_mx == []


async def test_found_address_for_someone_else_is_not_used():
    extractor = FakeExtractor(person_addresses=[fa("dana@acme.com", TEAM, "Dana Lee")],
                              pages={TEAM: "Dana Lee dana@acme.com"})
    out = await pipeline.find_email(make_person(), make_role(), extractor, verifier=FakeVerifier())
    assert all(r.address != "dana@acme.com" for r in [out.best, *out.alternatives] if r)


async def test_non_catch_all_valid_is_high_and_stops_checking():
    found, pages = domain_examples()
    verifier = FakeVerifier(results={"praman@acme.com": "valid"}, default="invalid", catch_all=False)
    out = await pipeline.find_email(make_person(), make_role(), FakeExtractor(domain_addresses=found, pages=pages),
                                    verifier=verifier)
    assert out.domain_info == DomainInfo(domain="acme.com", mx_host="mx.acme.com", format="flast",
                                         format_support=3, is_catch_all=False)
    assert out.best.address == "praman@acme.com" and out.best.confidence == "high"
    assert out.best.reason == "mailbox check passed; format flast (3 examples)"
    assert verifier.checked[1:] == ["praman@acme.com"]           # probe, then stop at the first valid
    assert out.recruiting_fallback is None
    assert db.get_domain("acme.com").format == "flast"


async def test_catch_all_domain_spends_no_mailbox_checks():
    found, pages = domain_examples()
    verifier = FakeVerifier(default="valid", catch_all=True)
    out = await pipeline.find_email(make_person(), make_role(), FakeExtractor(domain_addresses=found, pages=pages),
                                    verifier=verifier)
    assert out.domain_info.is_catch_all is True
    assert len(verifier.checked) == 1                              # only the catch-all probe
    assert out.best.address == "praman@acme.com" and out.best.confidence == "medium_high"
    assert all(r.confidence in ("medium_high", "low") for r in [out.best, *out.alternatives])


async def test_verifier_down_caps_at_medium():
    found, pages = domain_examples()
    out = await pipeline.find_email(make_person(), make_role(), FakeExtractor(domain_addresses=found, pages=pages),
                                    verifier=verify.NoneBackend())
    assert out.best.check_result == "not_checked" and out.best.confidence == "medium"
    assert out.domain_info.is_catch_all is None


async def test_max_three_mailbox_checks_and_invalid_discarded():
    person = make_person("Robert Lee", variants=["Robert Lee", "Bob Lee"])
    verifier = FakeVerifier(default="invalid", catch_all=False)
    out = await pipeline.find_email(person, make_role(), FakeExtractor(), verifier=verifier)
    assert len(verifier.checked) == 1 + pipeline.MAX_CHECKS_PER_PERSON
    assert all(r.check_result == "not_checked" for r in [out.best, *out.alternatives])
    assert out.best.confidence == "low"


async def test_no_company_evidence_is_low_with_recruiting_fallback():
    pages = {CAREERS: "Questions about roles? careers@acme.com or jobs@acme.com"}
    extractor = FakeExtractor(domain_addresses=[fa("careers@acme.com", CAREERS, shared=True),
                                                fa("jobs@acme.com", CAREERS, shared=True)], pages=pages)
    out = await pipeline.find_email(make_person(), make_role(), extractor, verifier=FakeVerifier(catch_all=None))
    assert out.best.confidence == "low" and out.best.origin == "generated"
    assert out.best.reason == "mailbox check was inconclusive; format first.last; no real addresses found at acme.com"
    fb = out.recruiting_fallback
    assert fb.address == "jobs@acme.com" and fb.origin == "found_on_page" and fb.source_url == CAREERS
    assert fb.confidence == "high" and fb.reason == f"published on {CAREERS} (shared inbox)"


async def test_unpublished_recruiting_inbox_is_never_offered():
    extractor = FakeExtractor(domain_addresses=[fa("jobs@acme.com", CAREERS, shared=True)],
                              pages={CAREERS: "no addresses here"})
    out = await pipeline.find_email(make_person(), make_role(), extractor, verifier=FakeVerifier())
    assert out.recruiting_fallback is None


async def test_domain_without_mail_offers_only_published_addresses(monkeypatch):
    async def no_mx(domain):
        raise ColdProofError("email", "NO_DOMAIN", "no MX")
    monkeypatch.setattr(verify, "mx_lookup", no_mx)
    extractor = FakeExtractor(domain_addresses=[fa("jobs@acme.com", CAREERS, shared=True)],
                              pages={CAREERS: "jobs@acme.com"})
    out = await pipeline.find_email(make_person(), make_role(), extractor, verifier=FakeVerifier())
    assert out.best is None and out.recruiting_fallback.address == "jobs@acme.com"
    assert out.domain_info.mx_host is None


async def test_prior_domain_knowledge_is_reused_and_merged():
    db.save_domain(DomainInfo(domain="acme.com", mx_host="mx.acme.com", format="first.last", format_support=4,
                              is_catch_all=False))
    verifier = FakeVerifier(results={"priya.raman@acme.com": "valid"})
    out = await pipeline.find_email(make_person(), make_role(), FakeExtractor(), verifier=verifier)
    assert verifier.checked == ["priya.raman@acme.com"]           # cached catch-all status: no probe
    assert out.best.confidence == "high" and out.best.format_support == 4


async def test_save_outcome_returns_best_email_id():
    found, pages = domain_examples()
    out = await pipeline.find_email(make_person(), make_role(), FakeExtractor(domain_addresses=found, pages=pages),
                                    verifier=FakeVerifier(results={"praman@acme.com": "valid"}, catch_all=False))
    from concierge import state
    target_id = state.create_target(make_role())
    (contact_id,) = db.save_people(target_id, [make_person()])
    email_id = pipeline.save_outcome(contact_id, out)
    assert db.get_email(email_id) == out.best
