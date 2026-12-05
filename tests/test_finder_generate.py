from __future__ import annotations

from finder import generate, provenance
from tests.fakes import make_person


def test_winner_first_then_next_two_formats():
    out = generate.candidates(make_person("Priya Raman"), "acme.com", "flast")
    assert out == [("praman@acme.com", "flast"), ("priya.raman@acme.com", "first.last"),
                   ("priyaraman@acme.com", "firstlast")]


def test_no_winner_uses_global_default_order():
    out = generate.candidates(make_person("Priya Raman"), "Acme.com", None)
    assert [a for a, _ in out] == ["priya.raman@acme.com", "praman@acme.com", "priyaraman@acme.com"]


def test_variants_dedupe_and_cap_and_registration():
    person = make_person("Robert Lee", variants=["Robert Lee", "Bob Lee", "Rob Lee", "Bobby Lee"])
    out = generate.candidates(person, "acme.com", "first.last")
    addresses = [a for a, _ in out]
    assert len(addresses) == len(set(addresses)) == generate.MAX_CANDIDATES
    assert addresses[:4] == ["robert.lee@acme.com", "bob.lee@acme.com", "rob.lee@acme.com", "bobby.lee@acme.com"]
    assert all(provenance.is_generated(a) for a in addresses)


def test_accents_and_punctuation():
    out = generate.candidates(make_person("José O'Núñez"), "acme.com", "first.last")
    assert out[0] == ("jose.onunez@acme.com", "first.last")


def test_unusable_input_builds_nothing():
    assert generate.candidates(make_person("Madonna"), "acme.com", None) == []
    assert generate.candidates(make_person("Priya Raman"), "not a domain", None) == []
    assert not provenance.is_generated("priya.raman@not a domain")


def test_probe_address_shape():
    probe = generate.probe_address("Acme.com")
    assert probe.startswith("zq8x7k2m") and probe.endswith("@acme.com") and len(probe.split("@")[0]) == 12
    assert not provenance.is_generated(probe)
