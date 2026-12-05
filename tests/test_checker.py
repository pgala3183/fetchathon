"""Claim checker: pure code, table-driven. Includes BUILD_SPEC test 5 and the Kubernetes mismatch."""
from __future__ import annotations

import pytest

from contracts import DraftRaw, DraftSentence, EvidenceItem, LedgerResult, Requirement, TeamNews
from tests.fakes import make_role
from writer.checker import NO_CLAIMS_REASON, check, has_no_claims

SHA = "b" * 40


def ev(i: int, skill: str, path: str = "app/x.py", excerpt: str = "x", a: int = 10, b: int = 14) -> EvidenceItem:
    return EvidenceItem(id=f"ev_{i}", skill=skill, repo="me/proj", path=path, commit_sha=SHA, line_start=a, line_end=b,
                        url=f"https://github.com/me/proj/blob/{SHA}/{path}#L{a}-L{b}", excerpt=excerpt)


LEDGER = LedgerResult(github_user="me", repos_scanned=2, unproven_resume_skills=["kubernetes", "go"], items=[
    ev(1, "postgresql", excerpt="conn = asyncpg.connect(dsn)"),
    ev(2, "python", excerpt="def run(): ..."),
    ev(3, "react", path="web/App.tsx", excerpt="import React from 'react'"),
    ev(4, "kafka", excerpt="consumer = KafkaConsumer()")])
POSTING = "https://boards.greenhouse.io/acme/jobs/1001"
NEWS = "https://acme.com/blog/pipeline"
ROLE = make_role(requirements=[Requirement(text="Build services in Python and PostgreSQL", keywords=["python", "postgresql"]),
                               Requirement(text="Own a Kafka ingestion pipeline", keywords=["kafka"])],
                 team_news=TeamNews(title="Acme open-sources its event pipeline", url=NEWS, published_at=None,
                                    summary="Acme released its Kafka pipeline"))


def S(kind, text, ids=(), url=None):
    return DraftSentence(kind=kind, text=text, evidence_ids=list(ids), source_url=url)


GOOD_CTX = S("context", "Hi Dana, I read that Acme open-sources its event pipeline.", url=NEWS)
GOOD_CLAIM = S("claim", "I built a job queue on PostgreSQL with Python workers.", ["ev_1", "ev_2"])
ASK = S("ask", "Open to a 15-minute chat, or who's the right person?")
SIGN = S("ask", "Best,\nNaman")


def run(*sentences, ledger=LEDGER, role=ROLE, subject="Backend Engineer at Acme"):
    return check(DraftRaw(subject=subject, sentences=list(sentences)), ledger, role)


def reasons(d):
    return [r.reason for r in d.removed_claims]


def test_good_draft_kept_and_rendered_with_links():
    d = run(GOOD_CTX, GOOD_CLAIM, ASK, SIGN)
    assert len(d.sentences) == 4 and d.removed_claims == []
    assert d.citations == {"ev_1": LEDGER.items[0].url, "ev_2": LEDGER.items[1].url}
    assert f"[1]({LEDGER.items[0].url}) [2]({LEDGER.items[1].url})" in d.body_markdown
    assert f"({LEDGER.items[0].url})" in d.body_plain and "[1]" not in d.body_plain
    assert d.body_plain.rstrip().endswith("Best,\nNaman") and d.word_count == sum(len(s.text.split()) for s in d.sentences)


def test_bs05_nonexistent_evidence_id_removed_and_listed():
    d = run(GOOD_CTX, S("claim", "I built a Kafka consumer.", ["ev_999"]), GOOD_CLAIM, ASK)
    assert [s.text for s in d.sentences if s.kind == "claim"] == [GOOD_CLAIM.text]
    assert d.removed_claims[0].reason == "cites ev_999, which does not exist"


def test_claim_without_ids_removed():
    assert "claim cites no evidence" in reasons(run(S("claim", "I know PostgreSQL well."), GOOD_CLAIM))


def test_kubernetes_expert_citing_python_evidence_removed():
    d = run(S("claim", "I am an expert in Kubernetes and Python.", ["ev_2"]), GOOD_CLAIM)
    assert reasons(d)[0] == "no code proof for kubernetes"
    # even if kubernetes were not on the unproven list, the cited evidence does not show it
    ledger = LEDGER.model_copy(update={"unproven_resume_skills": []})
    d = run(S("claim", "I am an expert in Kubernetes and Python.", ["ev_2"]), GOOD_CLAIM, ledger=ledger)
    assert reasons(d)[0] == "mentions kubernetes, which the cited evidence does not show"


def test_unproven_skill_removed_in_any_sentence_kind():
    d = run(S("context", "Hi Dana, Acme open-sources its pipeline; I run Kubernetes clusters.", url=NEWS), GOOD_CLAIM,
            S("ask", "Can we talk Go and Kubernetes?"))
    assert reasons(d)[:2] == ["no code proof for kubernetes", "no code proof for kubernetes"]


def test_go_unproven_not_triggered_by_english_go():
    d = run(GOOD_CTX, GOOD_CLAIM, S("ask", "Happy to go over details in a short chat."))
    assert d.removed_claims == []


def test_unproven_go_caught_as_a_language_not_as_a_word():
    for text in ("I write Go services.", "I build things in Go.", "Can we talk Go and Python?"):
        assert reasons(run(GOOD_CLAIM, S("ask", text))) == ["no code proof for go"], text
    assert run(GOOD_CLAIM, S("ask", "Go ahead and pick a time; happy to go over details.")).removed_claims == []


def test_evidence_not_matching_any_requirement_removed():
    d = run(GOOD_CTX, S("claim", "I built a React dashboard.", ["ev_3"]), GOOD_CLAIM)
    assert reasons(d) == ["cited evidence matches no requirement of this role"]


def test_one_matching_cite_is_enough_but_sentence_skills_need_support():
    d = run(S("claim", "I built a Kafka consumer in React.", ["ev_4"]), GOOD_CLAIM)
    assert reasons(d) == ["mentions react, which the cited evidence does not show"]
    d = run(S("claim", "I built a Kafka consumer next to a React UI.", ["ev_4", "ev_3"]))
    assert d.removed_claims == []


def test_language_of_the_cited_file_supports_the_language_name():
    assert run(S("claim", "I wrote Python code that locks rows in PostgreSQL.", ["ev_1"])).removed_claims == []


@pytest.mark.parametrize("word", ["amazing", "visionary", "huge fan", "passionate", "rockstar", "ninja",
                                  "world-class", "incredible", "revolutionary"])
def test_banned_words_removed(word):
    d = run(GOOD_CTX, S("claim", f"I am a {word} PostgreSQL engineer.", ["ev_1"]), GOOD_CLAIM)
    assert reasons(d) == [f"uses the banned word '{word}'"]


@pytest.mark.parametrize("text", ["Write me at dana@acme.com please.", "Reach me: me+x@mail.co.uk", "ping @acme.com"])
def test_email_patterns_removed(text):
    assert "contains an email address" in reasons(run(GOOD_CLAIM, S("ask", text)))[0]


def test_context_source_must_be_posting_or_news():
    d = run(S("context", "Hi Dana, Acme open-sources its event pipeline.", url="https://evil.com/x"), GOOD_CLAIM)
    assert reasons(d) == ["context cites a source that is not the posting or the team news"]
    d = run(S("context", "Hi Dana, Acme open-sources its event pipeline."), GOOD_CLAIM)       # no url at all
    assert len(reasons(d)) == 1
    d = run(S("context", "Hi Dana, I saw the Backend Engineer role at Acme needs PostgreSQL.", url=POSTING), GOOD_CLAIM)
    assert d.removed_claims == []


def test_context_must_match_the_source_it_cites():
    d = run(S("context", "Hi Dana, congratulations on your funding round.", url=NEWS), GOOD_CLAIM)
    assert reasons(d) == ["context does not match the source it cites"]


def test_no_claims_left_flags_warning_and_adds_nothing():
    d = run(GOOD_CTX, S("claim", "I am an expert at Rust.", ["ev_999"]), ASK, SIGN)
    assert has_no_claims(d) and NO_CLAIMS_REASON in reasons(d)
    assert not any(s.kind == "claim" for s in d.sentences) and d.citations == {}
    assert {s.text for s in d.sentences} == {GOOD_CTX.text, ASK.text, SIGN.text}   # nothing invented


def test_over_hard_cap_trims_context_first():
    long_ctx = S("context", "Hi Dana, Acme open-sources its event pipeline " + "and more " * 150, url=NEWS)
    d = run(long_ctx, GOOD_CLAIM, ASK)
    assert d.word_count <= 140 and any("over 140 words" in r for r in reasons(d))
    assert [s.kind for s in d.sentences] == ["claim", "ask"]


def test_unusable_subject_replaced_by_code_built_one():
    assert run(GOOD_CLAIM, subject="An amazing offer for dana@acme.com").subject == "Backend Engineer at Acme"
    assert run(GOOD_CLAIM, subject="Backend work at Acme").subject == "Backend work at Acme"


def test_citation_numbers_follow_first_use():
    d = run(S("claim", "I built a Kafka consumer.", ["ev_4"]), S("claim", "I used PostgreSQL and Python.", ["ev_1", "ev_4"]))
    assert "[1](" in d.body_markdown and list(d.citations) == ["ev_4", "ev_1"]


def test_checker_is_deterministic_and_never_mutates_input():
    raw = DraftRaw(subject="s", sentences=[GOOD_CTX, GOOD_CLAIM, ASK])
    before = raw.model_dump()
    assert check(raw, LEDGER, ROLE) == check(raw, LEDGER, ROLE) and raw.model_dump() == before


def test_duplicate_sentences_removed_once():
    d = run(GOOD_CTX, GOOD_CLAIM, GOOD_CLAIM, ASK, S("ask", "open to a 15-minute chat, or who's the right person?"))
    assert [s.kind for s in d.sentences] == ["context", "claim", "ask"]
    assert reasons(d) == ["duplicate sentence", "duplicate sentence"]


def test_internal_evidence_id_never_shown_in_prose():
    leaky = S("claim", "I built a PostgreSQL service. This relies on ev_1.", ["ev_1"])
    d = run(GOOD_CTX, leaky, GOOD_CLAIM, ASK)
    assert "shows an internal evidence id in the prose" in reasons(d)
    assert "ev_1." not in d.body_plain.replace("[ev_1]", "")
