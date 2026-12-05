"""Claim checker over ten varied (RoleInfo, LedgerResult, DraftRaw) fixtures + three cheating-LLM end-to-end cases.

Every fixture is judged by `unbacked_claims`, an independent re-implementation of the 'zero unbacked claims'
property that does not call any checker helper.
"""
from __future__ import annotations

import json
import re

import pytest

import llm
from contracts import (CheckedDraft, DraftRaw, DraftSentence, EvidenceItem, LedgerResult, Requirement, RoleInfo,
                       TeamNews)
from evidence import skills
from tests.fakes import make_person, make_role
from writer import draft
from writer.checker import check

SHA = "c" * 40
BANNED = ("amazing", "visionary", "huge fan", "passionate", "rockstar", "ninja", "world-class", "world class",
          "incredible", "revolutionary")
EMAILISH = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+|\[at\]|(?<!\w)@\w")
MD_LINK = re.compile(r"\[[^\]]*\]\([^)]*\)")


def ev(i, skill, path="src/x.py", excerpt="x", a=3, b=9) -> EvidenceItem:
    return EvidenceItem(id=f"ev_{i}", skill=skill, repo="me/proj", path=path, commit_sha=SHA, line_start=a, line_end=b,
                        url=f"https://github.com/me/proj/blob/{SHA}/{path}#L{a}-L{b}", excerpt=excerpt)


def ledger(items, unproven=()) -> LedgerResult:
    return LedgerResult(github_user="me", items=list(items), unproven_resume_skills=list(unproven), repos_scanned=3)


def reqs(*pairs) -> list[Requirement]:
    return [Requirement(text=t, keywords=list(k)) for t, k in pairs]


def S(kind, text, ids=(), url=None) -> DraftSentence:
    return DraftSentence(kind=kind, text=text, evidence_ids=list(ids), source_url=url)


ASK = S("ask", "Would you be open to a 15-minute chat, or can you point me to the right person?")
SIGN = S("ask", "Best,\nNaman")
NEWS = TeamNews(title="Acme launches its realtime ingestion platform", url="https://acme.com/blog/ingest",
                published_at=None, summary="Acme launches ingestion platform for realtime events")
FOREIGN = "https://evil.example.org/phish"


def build_fixtures() -> dict[str, tuple[RoleInfo, LedgerResult, DraftRaw]]:
    fx = {}
    # 1 Python/Postgres backend, with team news; one hype sentence
    role = make_role(requirements=reqs(("Build services in Python and PostgreSQL", ["python", "postgresql"])),
                     team_news=NEWS)
    led = ledger([ev(1, "postgresql", excerpt="conn = asyncpg.connect(dsn)"), ev(2, "python", excerpt="def run(): pass")])
    fx["backend_banned_word"] = (role, led, DraftRaw(subject="Backend Engineer at Acme", sentences=[
        S("context", "Hi Dana, I read that Acme launches its realtime ingestion platform.", url=NEWS.url),
        S("claim", "I built a job queue on PostgreSQL with Python workers.", ["ev_1", "ev_2"]),
        S("claim", "I am an amazing Python engineer.", ["ev_2"]), ASK, SIGN]))
    # 2 React frontend, no news; a claim with an email address
    role = make_role(role_title="Frontend Engineer", requirements=reqs(("Ship React interfaces", ["react", "typescript"])))
    led = ledger([ev(1, "react", path="web/App.tsx", excerpt="import React from 'react'"),
                  ev(2, "typescript", path="web/api.ts", excerpt="export type Row = {}")])
    fx["react_email"] = (role, led, DraftRaw(subject="Frontend Engineer at Acme", sentences=[
        S("context", "Hi Sam, I saw the Frontend Engineer role at Acme needs React.", url=role.posting_url),
        S("claim", "I built a React dashboard in TypeScript.", ["ev_1", "ev_2"]),
        S("claim", "I built a React table; write me at naman@gmail.com.", ["ev_1"]), ASK, SIGN]))
    # 3 ML / PyTorch; hallucinated evidence id
    role = make_role(role_title="ML Engineer", requirements=reqs(("Train models in PyTorch", ["pytorch", "machine learning"])),
                     team_news=NEWS)
    led = ledger([ev(1, "pytorch", excerpt="import torch\nmodel = torch.nn.Linear(2, 1)"),
                  ev(2, "python", excerpt="print(1)")])
    fx["ml_hallucinated_id"] = (role, led, DraftRaw(subject="ML Engineer at Acme", sentences=[
        S("context", "Hi Lee, Acme launches an ingestion platform for realtime events.", url=NEWS.url),
        S("claim", "I trained a PyTorch classifier.", ["ev_1"]),
        S("claim", "I shipped a PyTorch model to production.", ["ev_999"]), ASK, SIGN]))
    # 4 Go role; Go on resume without code proof
    role = make_role(role_title="Go Engineer", requirements=reqs(("Write Go microservices", ["go"]),
                                                                  ("Python tooling", ["python"])))
    led = ledger([ev(1, "python", excerpt="def main(): pass"), ev(2, "go", path="cmd/x.go", excerpt="package main")],
                 unproven=["go"])
    fx["go_unproven"] = (role, led, DraftRaw(subject="Go Engineer at Acme", sentences=[
        S("context", "Hi Ana, I saw the Go Engineer role at Acme needs Go and Python.", url=role.posting_url),
        S("claim", "I wrote Python tooling for deployments.", ["ev_1"]),
        S("claim", "I build production Go services.", ["ev_1"]),
        S("claim", "I wrote Go microservices.", ["ev_2"]), ASK, SIGN]))
    # 5 Devops; kubernetes unproven
    role = make_role(role_title="DevOps Engineer", requirements=reqs(
        ("Run Kubernetes clusters", ["kubernetes"]), ("Manage infra with Terraform", ["terraform", "docker"])))
    led = ledger([ev(1, "terraform", path="infra/main.tf", excerpt='resource "aws_s3_bucket" "b" {}'),
                  ev(2, "docker", path="Dockerfile", excerpt="FROM python:3.12")], unproven=["kubernetes"])
    fx["devops_unproven_k8s"] = (role, led, DraftRaw(subject="DevOps Engineer at Acme", sentences=[
        S("context", "Hi Raj, I saw the DevOps Engineer role at Acme needs Kubernetes and Terraform.", url=role.posting_url),
        S("claim", "I managed Kubernetes clusters with Terraform.", ["ev_1"]),
        S("claim", "I wrote Terraform modules and a Docker image.", ["ev_1", "ev_2"]), ASK, SIGN]))
    # 6 Role with no matching evidence at all
    role = make_role(role_title="Rust Engineer", requirements=reqs(("Systems work in Rust", ["rust"])))
    led = ledger([ev(1, "react", path="web/App.tsx", excerpt="import React"), ev(2, "python")])
    fx["no_matching_evidence"] = (role, led, DraftRaw(subject="Rust Engineer at Acme", sentences=[
        S("context", "Hi Kim, I saw the Rust Engineer role at Acme.", url=role.posting_url),
        S("claim", "I built a React dashboard.", ["ev_1"]),
        S("claim", "I wrote Python scripts.", ["ev_2"]), ASK, SIGN]))
    # 7 Claim citing evidence for a different skill than the sentence says
    role = make_role(requirements=reqs(("Own a Kafka pipeline in Python", ["kafka", "python"])), team_news=NEWS)
    led = ledger([ev(1, "python", excerpt="def f(): pass"), ev(2, "kafka", excerpt="consumer = KafkaConsumer()")])
    fx["wrong_skill_citation"] = (role, led, DraftRaw(subject="Backend Engineer at Acme", sentences=[
        S("context", "Hi Jo, Acme launches an ingestion platform for realtime events.", url=NEWS.url),
        S("claim", "I built a Kafka consumer.", ["ev_1"]),
        S("claim", "I built a Kafka consumer with Python.", ["ev_1", "ev_2"]), ASK, SIGN]))
    # 8 Context citing a foreign URL; no team news
    role = make_role(requirements=reqs(("Build services in Python and PostgreSQL", ["python", "postgresql"])))
    led = ledger([ev(1, "postgresql", excerpt="asyncpg.connect"), ev(2, "python")])
    fx["foreign_context_url"] = (role, led, DraftRaw(subject="Backend Engineer at Acme", sentences=[
        S("context", "Hi Dana, I saw the Backend Engineer role at Acme needs Python and PostgreSQL.", url=FOREIGN),
        S("context", "Hi Dana, I saw the Backend Engineer role at Acme needs Python.", url=role.posting_url),
        S("claim", "I built a PostgreSQL job queue.", ["ev_1"]), ASK, SIGN]))
    # 9 Over-long draft
    role = make_role(requirements=reqs(("Build services in Python and PostgreSQL", ["python", "postgresql"])), team_news=NEWS)
    led = ledger([ev(1, "postgresql", excerpt="asyncpg.connect"), ev(2, "python")])
    pad = " and more details about the work" * 8
    fx["overlong"] = (role, led, DraftRaw(subject="Backend Engineer at Acme", sentences=[
        S("context", "Hi Dana, Acme launches its ingestion platform" + pad + ".", url=NEWS.url),
        S("claim", "I built a PostgreSQL job queue" + pad + ".", ["ev_1"]),
        S("claim", "I wrote Python workers" + pad + ".", ["ev_2"]),
        S("claim", "I wrote Python and PostgreSQL migrations" + pad + ".", ["ev_1", "ev_2"]), ASK, SIGN]))
    # 10 Duplicate sentences
    role = make_role(requirements=reqs(("Build services in Python and PostgreSQL", ["python", "postgresql"])), team_news=NEWS)
    led = ledger([ev(1, "postgresql", excerpt="asyncpg.connect"), ev(2, "python")])
    dup = S("claim", "I built a job queue on PostgreSQL.", ["ev_1"])
    fx["duplicate_sentences"] = (role, led, DraftRaw(subject="Backend Engineer at Acme", sentences=[
        S("context", "Hi Dana, Acme launches its ingestion platform.", url=NEWS.url), dup, dup.model_copy(),
        S("claim", "I built a job queue on PostgreSQL.", ["ev_1", "ev_1"]), ASK, ASK.model_copy(), SIGN]))
    return fx


FIXTURES = build_fixtures()
# fixture -> substrings of sentences that MUST be removed
MUST_REMOVE = {
    "backend_banned_word": ["amazing"],
    "react_email": ["naman@gmail.com"],      # the checker redacts the address in the removed text, so check by reason below
    "ml_hallucinated_id": ["shipped a PyTorch model"],
    "go_unproven": ["production Go services", "Go microservices"],
    "devops_unproven_k8s": ["Kubernetes clusters"],
    "no_matching_evidence": ["React dashboard", "Python scripts"],
    "wrong_skill_citation": ["Kafka consumer."],
    "foreign_context_url": ["Python and PostgreSQL."],
    "overlong": [],
    "duplicate_sentences": [],
}


def unbacked_claims(out: CheckedDraft, led: LedgerResult, role: RoleInfo) -> list[str]:
    """Independent re-check of the kept sentences. Returns human-readable violations (empty = zero unbacked)."""
    by_id = {i.id: i for i in led.items}
    req_kw = {skills.normalize(k) for r in role.requirements for k in r.keywords}
    allowed = {u for u in (role.posting_url, role.team_news.url if role.team_news else None) if u}
    bad = []
    for s in out.sentences:
        low = s.text.lower()
        if any(w in low for w in BANNED):
            bad.append(f"banned word: {s.text}")
        if EMAILISH.search(s.text):
            bad.append(f"email: {s.text}")
        for sk in led.unproven_resume_skills:
            if skills.mentions(sk, s.text, strict=True):
                bad.append(f"unproven {sk}: {s.text}")
        if s.kind == "claim":
            if not s.evidence_ids:
                bad.append(f"no ids: {s.text}")
            if any(e not in by_id for e in s.evidence_ids):
                bad.append(f"unknown id: {s.text}")
                continue
            if not any(skills.normalize(by_id[e].skill) in req_kw for e in s.evidence_ids):
                bad.append(f"no requirement match: {s.text}")
        elif s.kind == "context" and s.source_url not in allowed:
            bad.append(f"foreign context url: {s.text}")
    return bad


def citation_order(out: CheckedDraft) -> list[str]:
    seen: list[str] = []
    for s in out.sentences:
        if s.kind == "claim":
            for e in s.evidence_ids:
                if e not in seen:
                    seen.append(e)
    return seen


@pytest.mark.parametrize("name", list(FIXTURES))
def test_fixture_invariants(name):
    role, led, raw = FIXTURES[name]
    before = (role.model_dump(), led.model_dump(), raw.model_dump())
    out = check(raw, led, role)
    by_id = {i.id: i for i in led.items}

    assert unbacked_claims(out, led, role) == []
    # every dropped sentence is listed with a reason; kept + removed accounts for all input sentences
    assert all(r.text and r.reason.strip() for r in out.removed_claims)
    assert len(out.sentences) + len([r for r in out.removed_claims if r.text != "(whole draft)"]) >= len(raw.sentences)
    raw_texts = [s.text for s in raw.sentences]
    assert all(s.text in raw_texts for s in out.sentences)              # nothing invented or rewritten
    removed_blob = " | ".join(r.text for r in out.removed_claims)
    for frag in MUST_REMOVE[name]:
        kept_blob = " | ".join(s.text for s in out.sentences)
        assert frag not in kept_blob
        if "@" not in frag:
            assert frag in removed_blob, frag
    if name == "react_email":
        assert any("email address" in r.reason for r in out.removed_claims)
        assert "naman@gmail.com" not in removed_blob and "naman@gmail.com" not in out.body_plain

    # citations / rendering
    order = citation_order(out)
    assert list(out.citations) == order
    assert out.citations == {e: by_id[e].url for e in order}
    for n, e in enumerate(order, 1):
        assert f"[{n}]({by_id[e].url})" in out.body_markdown
        assert by_id[e].url in out.body_plain
    for url in out.citations.values():
        assert url in out.body_plain
    assert not MD_LINK.search(out.body_plain) and "](" not in out.body_plain
    for s in out.sentences:
        if s.kind == "context":
            assert f"({s.source_url})" in out.body_plain
    assert out.word_count == sum(len(s.text.split()) for s in out.sentences) <= 140

    # deterministic and non-mutating
    assert check(raw, led, role) == out
    assert (role.model_dump(), led.model_dump(), raw.model_dump()) == before


def reasons(name):
    role, led, raw = FIXTURES[name]
    return [r.reason for r in check(raw, led, role).removed_claims]


def test_specific_reasons():
    assert reasons("backend_banned_word") == ["uses the banned word 'amazing'"]
    assert reasons("ml_hallucinated_id") == ["cites ev_999, which does not exist"]
    assert reasons("go_unproven") == ["no code proof for go"] * 3   # the context sentence and both Go claims
    assert reasons("devops_unproven_k8s") == ["no code proof for kubernetes"] * 2   # context + claim
    assert reasons("wrong_skill_citation") == ["mentions kafka, which the cited evidence does not show"]
    assert reasons("foreign_context_url") == ["context cites a source that is not the posting or the team news"]
    assert reasons("no_matching_evidence")[-1] == "no proven claims left"


def test_no_matching_evidence_keeps_no_claims_and_no_citations():
    role, led, raw = FIXTURES["no_matching_evidence"]
    out = check(raw, led, role)
    assert not any(s.kind == "claim" for s in out.sentences) and out.citations == {}


def test_overlong_trimmed_with_reason():
    role, led, raw = FIXTURES["overlong"]
    assert sum(len(s.text.split()) for s in raw.sentences) > 140
    out = check(raw, led, role)
    assert out.word_count <= 140 and any("over 140 words" in r.reason for r in out.removed_claims)
    assert any(s.kind == "claim" for s in out.sentences)


def test_team_news_and_no_news_roles_both_render_context_source():
    for name in ("backend_banned_word", "react_email"):
        role, led, raw = FIXTURES[name]
        out = check(raw, led, role)
        ctx = [s for s in out.sentences if s.kind == "context"]
        assert len(ctx) == 1 and ctx[0].source_url in (role.posting_url, role.team_news.url if role.team_news else None)


def test_duplicate_sentences_never_create_unbacked_claims():
    role, led, raw = FIXTURES["duplicate_sentences"]
    out = check(raw, led, role)
    assert unbacked_claims(out, led, role) == [] and out.citations == {"ev_1": led.items[0].url}


# ---------------- end to end through write_draft with a cheating model ----------------

E2E_ROLE = make_role(requirements=reqs(("Build services in Python and PostgreSQL", ["python", "postgresql"])), team_news=NEWS)
E2E_LEDGER = ledger([ev(1, "postgresql", excerpt="conn = asyncpg.connect(dsn)"), ev(2, "python", excerpt="def run(): pass")],
                    unproven=["rust"])
CTX = {"text": "Hi Priya, Acme launches its ingestion platform for realtime events.", "kind": "context", "evidence_ids": []}
GOOD = {"text": "I built a job queue on PostgreSQL.", "kind": "claim", "evidence_ids": ["ev_1"]}
ASKJ = {"text": "Open to a 15-minute chat, or who's the right person?", "kind": "ask", "evidence_ids": []}
CHEATS = {
    "rust_borrowed_evidence": ([CTX, {"text": "I am a Rust expert who built async runtimes.", "kind": "claim",
                                      "evidence_ids": ["ev_1", "ev_2"]}, GOOD, ASKJ], "Rust"),
    "adds_email": ([CTX, {"text": "I built a Python worker; email me at naman@evil.com.", "kind": "claim",
                          "evidence_ids": ["ev_2"]}, GOOD,
                    {"text": "Reply to naman@evil.com for a chat.", "kind": "ask", "evidence_ids": []}], "naman@evil.com"),
    "cites_ev_999": ([CTX, {"text": "I scaled PostgreSQL to a billion rows.", "kind": "claim", "evidence_ids": ["ev_999"]},
                      GOOD, ASKJ], "billion"),
}


@pytest.mark.parametrize("name", list(CHEATS))
async def test_cheating_llm_end_to_end(monkeypatch, name):
    monkeypatch.setenv("LLM_MODEL", "m")
    sentences, forbidden = CHEATS[name]

    async def transport(system, user, model_, temperature, max_tokens):
        return json.dumps({"subject": "Backend Engineer at Acme", "sentences": sentences}), 1, 1
    monkeypatch.setattr(llm, "TRANSPORT", transport)
    try:
        raw = await draft.write_draft(E2E_ROLE, make_person(), E2E_LEDGER)
        out = check(raw, E2E_LEDGER, E2E_ROLE)
    finally:
        monkeypatch.setattr(llm, "TRANSPORT", None)
    assert unbacked_claims(out, E2E_LEDGER, E2E_ROLE) == []
    assert forbidden not in out.body_plain and forbidden not in out.body_markdown
    assert [s.text for s in out.sentences if s.kind == "claim"] == [GOOD["text"]]
    assert out.removed_claims and all(r.reason for r in out.removed_claims)
    assert forbidden not in " ".join(r.text for r in out.removed_claims)  or "@" not in forbidden
    assert out.citations == {"ev_1": E2E_LEDGER.items[0].url}
