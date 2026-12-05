"""Claim checker: deterministic, pure code, no LLM (owner: Naman).

`check(raw, ledger, role)` deletes every sentence that is not proven and lists what it deleted. It never adds or
rewrites text; the only text it creates is the rendering (citation links) and, if the model's subject is unusable,
a plain "{role} at {company}" subject built from RoleInfo fields.
"""
from __future__ import annotations

import re
from typing import Optional

from contracts import (
    CheckedDraft,
    DraftRaw,
    DraftSentence,
    EvidenceItem,
    LedgerResult,
    RemovedClaim,
    RoleInfo,
)
from evidence import skills

BANNED_WORDS = ("amazing", "visionary", "huge fan", "passionate", "rockstar", "ninja", "world-class", "world class",
                "incredible", "revolutionary")
SOFT_WORD_CAP = 120
HARD_WORD_CAP = 140
NO_CLAIMS_REASON = "no proven claims left"
# skills too generic to demand evidence for when they show up as ordinary English in a sentence
GENERIC_SKILLS = {"testing", "rest", "linux", "ci/cd", "sql"}

_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+|\b\w+\s*\[at\]\s*\w+|(?<!\w)@[A-Za-z][\w-]*\.[a-z]{2,}", re.IGNORECASE)
SIGN_OFF = re.compile(r"^(?:best|thanks|thank you|regards|best regards|cheers|sincerely),\s*\n", re.IGNORECASE)
_STOP = {"about", "their", "there", "which", "would", "while", "these", "those", "other", "after", "where", "being",
         "building", "using", "team", "role", "work", "with", "that", "this", "from", "have", "your", "great"}
_LANG_BY_EXT = {".py": "python", ".go": "go", ".rs": "rust", ".ts": "typescript", ".tsx": "typescript",
                ".js": "javascript", ".java": "java", ".kt": "kotlin", ".rb": "ruby", ".cpp": "c++", ".sql": "sql"}


def is_sign_off(s: DraftSentence) -> bool:
    return s.kind == "ask" and bool(SIGN_OFF.match(s.text))


def _skill_matches(skill: str, term: str) -> bool:
    return skills.normalize(skill) == skills.normalize(term) or skills.mentions(skill, term, strict=True) \
        or skills.mentions(term, skill, strict=True)


def requirement_keywords(role: RoleInfo) -> set[str]:
    return {skills.normalize(k) for r in role.requirements for k in r.keywords}


def matches_requirement(item: EvidenceItem, role: RoleInfo) -> bool:
    return any(_skill_matches(item.skill, k) for k in requirement_keywords(role))


def _supports(item: EvidenceItem, skill: str) -> bool:
    """Does this evidence item back a sentence's mention of `skill`?"""
    if _skill_matches(item.skill, skill) or skills.mentions(skill, item.excerpt):
        return True
    name = item.path.rsplit("/", 1)[-1]
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return _LANG_BY_EXT.get(ext) == skills.normalize(skill)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z][a-z0-9-]{4,}", text.lower()) if t not in _STOP}


def _first_problem(s: DraftSentence, by_id: dict[str, EvidenceItem], ledger: LedgerResult, role: RoleInfo,
                   allowed_urls: dict[str, str]) -> Optional[str]:
    text = s.text
    low = text.lower()
    for word in BANNED_WORDS:
        if word in low:
            return f"uses the banned word '{word}'"
    if re.search(r"\bev_\d+\b", text, re.IGNORECASE):
        return "shows an internal evidence id in the prose"
    if _EMAIL.search(text):
        return "contains an email address (addresses never go in the body)"
    for skill in ledger.unproven_resume_skills:
        if skills.mentions(skill, text, strict=True):
            return f"no code proof for {skill}"

    if s.kind == "claim":
        if not s.evidence_ids:
            return "claim cites no evidence"
        missing = [e for e in s.evidence_ids if e not in by_id]
        if missing:
            return f"cites {missing[0]}, which does not exist"
        cited = [by_id[e] for e in s.evidence_ids]
        if not any(matches_requirement(i, role) for i in cited):
            return "cited evidence matches no requirement of this role"
        for skill in skills.skills_in(text):
            if skill in GENERIC_SKILLS:
                continue
            if not any(_supports(i, skill) for i in cited):
                return f"mentions {skill}, which the cited evidence does not show"
    elif s.kind == "context":
        if s.source_url not in allowed_urls:
            return "context cites a source that is not the posting or the team news"
        basis = allowed_urls[s.source_url]
        if basis and not (_tokens(text) & _tokens(basis)):
            return "context does not match the source it cites"
    return None


def _allowed_context_sources(role: RoleInfo) -> dict[str, str]:
    """url -> text the sentence must overlap with."""
    out: dict[str, str] = {}
    if role.posting_url:
        out[role.posting_url] = " ".join([role.company, role.role_title, *[r.text for r in role.requirements]])
    if role.team_news:
        out[role.team_news.url] = f"{role.team_news.title} {role.team_news.summary}"
    return out


def _words(sentences: list[DraftSentence]) -> int:
    return sum(len(s.text.split()) for s in sentences)


def _safe_subject(subject: str, role: RoleInfo) -> str:
    subject = re.sub(r"\s+", " ", subject or "").strip()
    bad = (not subject or len(subject) > 90 or _EMAIL.search(subject)
           or any(w in subject.lower() for w in BANNED_WORDS))
    return f"{role.role_title} at {role.company}"[:90] if bad else subject


def render(sentences: list[DraftSentence], by_id: dict[str, EvidenceItem]) -> tuple[str, str, dict[str, str]]:
    """(markdown, plain, citations). Evidence ids are numbered in order of first citation."""
    numbers: dict[str, int] = {}
    paragraphs_md: list[str] = []
    paragraphs_plain: list[str] = []
    current: dict[str, list[str]] = {"md": [], "plain": []}
    last_kind: Optional[str] = None

    def flush() -> None:
        if current["md"]:
            paragraphs_md.append(" ".join(current["md"]))
            paragraphs_plain.append(" ".join(current["plain"]))
        current["md"], current["plain"] = [], []

    for s in sentences:
        if is_sign_off(s):
            flush()
            paragraphs_md.append(s.text.replace("\n", "  \n"))
            paragraphs_plain.append(s.text)
            last_kind = "sign"
            continue
        if last_kind is not None and s.kind != last_kind:
            flush()
        last_kind = s.kind
        md, plain = s.text, s.text
        if s.kind == "claim":
            for ev in s.evidence_ids:
                numbers.setdefault(ev, len(numbers) + 1)
                md += f" [{numbers[ev]}]({by_id[ev].url})"
                plain += f" ({by_id[ev].url})"
        elif s.kind == "context" and s.source_url:
            md += f" [source]({s.source_url})"
            plain += f" ({s.source_url})"
        current["md"].append(md)
        current["plain"].append(plain)
    flush()
    citations = {ev: by_id[ev].url for ev in numbers}
    return "\n\n".join(paragraphs_md), "\n\n".join(paragraphs_plain), citations


def check(raw: DraftRaw, ledger: LedgerResult, role: RoleInfo) -> CheckedDraft:
    by_id = {i.id: i for i in ledger.items}
    allowed = _allowed_context_sources(role)
    kept: list[DraftSentence] = []
    removed: list[RemovedClaim] = []
    seen: set[str] = set()
    for s in raw.sentences:
        key = re.sub(r"\s+", " ", s.text).strip().lower()
        problem = "duplicate sentence" if key in seen else _first_problem(s, by_id, ledger, role, allowed)
        seen.add(key)
        if problem:
            removed.append(RemovedClaim(text=_EMAIL.sub("[address removed]", s.text), reason=problem))
        else:
            kept.append(s)

    # keep the draft short: drop the lowest-priority sentences until it is under the hard cap
    while _words(kept) > HARD_WORD_CAP:
        victim = next((s for s in kept if s.kind == "context"), None)
        if victim is None:
            claims = [s for s in kept if s.kind == "claim"]
            victim = claims[-1] if len(claims) > 1 else None
        if victim is None:
            break
        kept.remove(victim)
        removed.append(RemovedClaim(text=_EMAIL.sub("[address removed]", victim.text), reason=f"draft over {HARD_WORD_CAP} words"))

    # only drafts written to carry claims (an initial email: context/claims) can be "missing" them;
    # replies and follow-ups are ask-only and never flagged
    expects_claims = any(s.kind in ("claim", "context") for s in raw.sentences)
    if expects_claims and not any(s.kind == "claim" for s in kept):
        removed.append(RemovedClaim(text="(whole draft)", reason=NO_CLAIMS_REASON))

    # citations are only for kept claims
    body_md, body_plain, citations = render(kept, by_id)
    return CheckedDraft(subject=_safe_subject(raw.subject, role), sentences=kept, body_markdown=body_md,
                        body_plain=body_plain, citations=citations, removed_claims=removed, word_count=_words(kept))


def has_no_claims(draft: CheckedDraft) -> bool:
    return any(r.reason == NO_CLAIMS_REASON for r in draft.removed_claims)
