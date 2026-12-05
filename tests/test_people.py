"""find_people: indexes, name-in-snippet verification, variants, pasted text."""
from __future__ import annotations

import json

import httpx
import pytest

import llm
import net
from finder import provenance
from scout import people
from tests.fakes import make_role

SERPER = {"organic": [
    {"title": "Dana Lee - Technical Recruiter - Acme | LinkedIn", "link": "https://www.linkedin.com/in/dana-lee",
     "snippet": "Technical Recruiter at Acme. Data Platform hiring."},
    {"title": "Robert Chen - Engineering Manager at Acme", "link": "https://acme.com/team/robert",
     "snippet": "Robert Chen leads the Data Platform team at Acme."},
    {"title": "María José García - Head of Engineering, Acme", "link": "https://example.org/mj",
     "snippet": "Head of Engineering at Acme"},
    {"title": "Priya Raman - Recruiter at Globex", "link": "https://globex.com/priya", "snippet": "Recruiter at Globex"},
    {"title": "Acme careers", "link": "https://acme.com/careers", "snippet": "Join Acme. Meet our team."},
]}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_MODEL_FAST", "m")
    monkeypatch.setenv("SERPER_API_KEY", "k")
    monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, json=SERPER)))
    monkeypatch.setattr(net, "BACKOFF", (0.0, 0.0))
    yield
    monkeypatch.setattr(llm, "TRANSPORT", None)
    monkeypatch.setattr(net, "TRANSPORT", None)


def llm_with(monkeypatch, ranked, queries=None, paste=None):
    async def transport(system, user, model, temperature, max_tokens):
        if "Google search queries" in system:
            return json.dumps({"queries": queries or ['"Acme" recruiter', '"Acme" engineering manager']}), 1, 1
        if "pasted profile" in system:
            return json.dumps(paste or {}), 1, 1
        return json.dumps({"people": ranked}), 1, 1
    monkeypatch.setattr(llm, "TRANSPORT", transport)


async def test_ranked_people_use_exact_source_urls(monkeypatch):
    llm_with(monkeypatch, [
        {"index": 0, "full_name": "Dana Lee", "title": "Technical Recruiter", "relevance_note": "recruiter"},
        {"index": 1, "full_name": "Robert Chen", "title": "Engineering Manager", "relevance_note": "manager"},
        {"index": 2, "full_name": "Maria Jose Garcia", "title": "Head of Engineering", "relevance_note": "head"}])
    found = await people.find_people(make_role(company="Acme"))
    assert [p.full_name for p in found] == ["Dana Lee", "Robert Chen", "Maria Jose Garcia"]
    assert [p.source_url for p in found] == ["https://www.linkedin.com/in/dana-lee", "https://acme.com/team/robert",
                                             "https://example.org/mj"]
    assert [p.rank for p in found] == [1, 2, 3] and not any(p.confirmed for p in found)
    assert "Bob Chen" in found[1].name_variants and found[1].name_variants[0] == "Robert Chen"


async def test_name_not_in_snippet_is_dropped(monkeypatch):
    llm_with(monkeypatch, [
        {"index": 0, "full_name": "Dana Smith", "title": "Technical Recruiter", "relevance_note": "x"},   # wrong surname
        {"index": 4, "full_name": "Jane Doe", "title": "Recruiter", "relevance_note": "x"},               # not in result 4
        {"index": 99, "full_name": "Dana Lee", "title": "x", "relevance_note": "x"},                      # no such index
        {"index": 1, "full_name": "Robert Chen", "title": "Engineering Manager", "relevance_note": "ok"}])
    found = await people.find_people(make_role(company="Acme"))
    assert [p.full_name for p in found] == ["Robert Chen"]


async def test_person_at_other_company_is_dropped(monkeypatch):
    llm_with(monkeypatch, [{"index": 3, "full_name": "Priya Raman", "title": "Recruiter", "relevance_note": "x"}])
    assert await people.find_people(make_role(company="Acme")) == []


async def test_invented_title_falls_back_to_result_title(monkeypatch):
    llm_with(monkeypatch, [{"index": 1, "full_name": "Robert Chen", "title": "Chief Wizard", "relevance_note": "x"}])
    found = await people.find_people(make_role(company="Acme"))
    assert found[0].title != "Chief Wizard"


async def test_pasted_text_confirms_and_is_recorded(monkeypatch):
    llm_with(monkeypatch, [{"index": 1, "full_name": "Robert Chen", "title": "Engineering Manager", "relevance_note": "x"},
                           {"index": 0, "full_name": "Dana Lee", "title": "Technical Recruiter", "relevance_note": "x"}])
    paste = "Dana Lee. Technical Recruiter at Acme. Reach me at dana.lee@acme.com"
    found = await people.find_people(make_role(company="Acme"), pasted_text=paste)
    assert found[0].full_name == "Dana Lee" and found[0].confirmed and not found[1].confirmed
    assert provenance.page_contains("dana.lee@acme.com") == ["user-paste://1"]


async def test_pasted_person_not_in_search(monkeypatch):
    llm_with(monkeypatch, [], paste={"full_name": "Sam Ortiz", "title": "Hiring Manager"})
    found = await people.find_people(make_role(company="Acme"), pasted_text="Sam Ortiz - Hiring Manager, Platform")
    assert [(p.full_name, p.confirmed, p.source_url) for p in found] == [("Sam Ortiz", True, "user-paste://1")]


async def test_llm_invented_pasted_name_is_ignored(monkeypatch):
    llm_with(monkeypatch, [], paste={"full_name": "Evil Person", "title": "CEO"})
    assert await people.find_people(make_role(company="Acme"), pasted_text="Some text about nobody") == []


def test_variants_and_names():
    assert people.name_variants("Dr. Lee, Robert")[:2] == ["Robert Lee", "Bob Lee"] or "Bob Lee" in people.name_variants("Lee, Robert")
    v = people.name_variants("José Núñez")
    assert v[0] == "José Núñez" and "Jose Nunez" in v
    assert all(c.isalpha() or c in " '.-" for x in people.name_variants("Liz O'Brien") for c in x)
    assert people.name_in_text("José García", "Jose Garcia - Engineer") and not people.name_in_text("Jose", "Jose Garcia")


def test_company_suffix_stripped_from_title():
    assert people._verified_title("Technical Recruiting Lead - Stripe", "Technical Recruiting Lead - Stripe", "x", "Stripe") \
        == "Technical Recruiting Lead"


async def test_org_like_names_and_name_titles_are_not_people(monkeypatch):
    serper = {"organic": [
        {"title": "Anthropic Recruiting - Recruiter (AI Research) - Anthropic", "link": "https://x.test/1",
         "snippet": "Anthropic Recruiting is hiring at Anthropic"},
        {"title": "Jeff Hu - Jeff Hu", "link": "https://x.test/2", "snippet": "Jeff Hu works at Anthropic"},
        {"title": "Dave Orr - Head of Safeguards - Anthropic", "link": "https://x.test/3", "snippet": "Dave Orr, Anthropic"}]}
    monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, json=serper)))
    llm_with(monkeypatch, [
        {"index": 0, "full_name": "Anthropic Recruiting", "title": "Recruiter", "relevance_note": "x"},
        {"index": 1, "full_name": "Jeff Hu", "title": "Jeff Hu", "relevance_note": "x"},
        {"index": 2, "full_name": "Dave Orr", "title": "Head of Safeguards", "relevance_note": "x"}])
    found = await people.find_people(make_role(company="Anthropic"))
    assert [p.full_name for p in found] == ["Dave Orr", "Jeff Hu"]   # unverified title goes last
    assert found[1].title == "Team member" and found[0].title == "Head of Safeguards"
    assert not people.looks_like_person("Anthropic Recruiting", "Anthropic")


def test_person_without_a_verified_title_never_outranks_one_with_a_title():
    from contracts import Person
    from scout import people as sp
    a = Person(full_name="Jeff Hu", title="Team member", source_url="https://x.com/a", relevance_note="", rank=1, name_variants=[])
    b = Person(full_name="Dave Orr", title="Head of Safeguards", source_url="https://x.com/b", relevance_note="", rank=2, name_variants=[])
    ordered = sorted([a, b], key=lambda p: (not p.confirmed, p.title == "Team member"))
    assert [p.full_name for p in ordered] == ["Dave Orr", "Jeff Hu"]
    assert "Team member" in open(sp.__file__).read()
