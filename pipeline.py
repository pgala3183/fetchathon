"""Pipeline orchestration (owner: Naman).

run_setup(github_user, resume_text, emit) -> LedgerResult
run_new_target(intent | url, role_text, pasted_text, emit) -> list[ReviewItem]
run_edit(item_no, note, emit) -> ReviewItem

Only code in this module calls `state.transition`; the LLM never changes state. Every ProgressEvent describes a
step that really completed. Per-stage budgets (role 20 s, people 15 s, email 30 s, draft 20 s) are clamped to a
85 s total for one new target. On a ColdProofError the target moves to `failed`, a `failed` event is emitted with
the user-safe message, and the error is re-raised for the agent to render.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Optional, TypeVar, Union

import db
from concierge import state
from contracts import (
    CheckedDraft,
    ColdProofError,
    Emit,
    EmailFinderOutcome,
    Intent,
    LedgerResult,
    Person,
    ProgressEvent,
    ReviewItem,
    RoleInfo,
    Stage,
)
from evidence.ledger import build_ledger
from finder import score
from finder.extract import LLMAddressExtractor
from finder.pipeline import find_email, save_outcome
from scout.ats import fetch_posting
from scout.people import find_people
from scout.research import read_role
from writer.checker import check, has_no_claims
from writer.draft import relevant_evidence, write_draft

log = logging.getLogger("coldproof.pipeline")
T = TypeVar("T")

BUDGET = {"fetch": 15.0, "role": 20.0, "people": 15.0, "email": 30.0, "draft": 20.0, "setup": 75.0}
TOTAL_BUDGET = 85.0
MAX_PEOPLE_TRIED = 3
MEDIUM = score.rank("medium")


async def _noop(event: ProgressEvent) -> None:
    return None


async def _write_checked(run, role, person, ledger, note=None):
    """Draft + check. If the checker left no proven claim although matching evidence exists (the model cited
    badly), ask once more; the checker still decides what survives."""
    checked = check(await run.stage("draft", "draft", write_draft(role, person, ledger, note)), ledger, role)
    if has_no_claims(checked) and relevant_evidence(role, ledger):
        checked = check(await run.stage("draft", "draft", write_draft(role, person, ledger, note)), ledger, role)
    return checked


class _Run:
    """One pipeline run: safe emit, stage timeouts, total deadline, failure handling."""

    def __init__(self, emit: Optional[Emit]) -> None:
        self._emit = emit or _noop
        self.started = time.monotonic()
        self.target_id: Optional[int] = None

    async def say(self, stage: Stage, status: str, text: str) -> None:
        try:
            await self._emit(ProgressEvent(stage=stage, status=status, text=text))  # type: ignore[arg-type]
        except Exception:                      # a broken chat connection must not kill the pipeline
            log.exception("emit failed", extra={"stage": stage})

    async def stage(self, stage: Stage, key: str, awaitable: Awaitable[T]) -> T:
        remaining = TOTAL_BUDGET - (time.monotonic() - self.started)
        seconds = max(1.0, min(BUDGET[key], remaining))
        try:
            return await asyncio.wait_for(awaitable, timeout=seconds)
        except asyncio.TimeoutError as exc:
            raise ColdProofError(stage, "TIMEOUT", f"That step ({stage}) took too long. Try again.",
                                 retryable=True) from exc

    def to(self, new_state: Any, **detail: Any) -> None:
        if self.target_id is not None:
            state.transition(self.target_id, new_state, actor="pipeline", detail=detail or None)

    async def fail(self, exc: ColdProofError) -> None:
        if self.target_id is not None:
            try:
                state.transition(self.target_id, "failed", actor="pipeline", detail={"code": exc.code})
            except ColdProofError as inner:      # already failed / past the point where failing is allowed
                log.info("could not mark target failed", extra={"code": inner.code})
        await self.say(exc.stage, "failed", exc.user_message)


def _short(person: Person) -> str:
    parts = person.full_name.split()
    return f"{parts[0]} {parts[-1][0]}." if len(parts) > 1 else person.full_name


def _label(confidence: str) -> str:
    return confidence.replace("_", " ").upper()


async def _guarded(run: _Run, body: Awaitable[T]) -> T:
    try:
        return await body
    except ColdProofError as exc:
        await run.fail(exc)
        raise
    except Exception as exc:                     # unexpected: record, mark failed, surface a safe message
        log.exception("pipeline crashed", extra={"target_id": run.target_id})
        wrapped = ColdProofError("card", "INTERNAL", "Something went wrong on my side. Try again.", retryable=True)
        await run.fail(wrapped)
        raise wrapped from exc


# ---------- setup ----------
async def run_setup(github_user: str, resume_text: str = "", emit: Optional[Emit] = None) -> LedgerResult:
    run = _Run(emit)

    async def body() -> LedgerResult:
        await run.say("evidence", "started", f"Reading {github_user}'s public repos")
        ledger = await run.stage("evidence", "setup", build_ledger(github_user, resume_text))
        db.save_profile(github_user=ledger.github_user, resume_text=resume_text or None)
        skills = sorted({i.skill for i in ledger.items})
        dropped = len([w for w in ledger.warnings if "dropped" in w])
        await run.say("evidence", "done",
                      f"Verified {len(ledger.items)} code citations across {ledger.repos_scanned} repos "
                      f"({len(skills)} skills: {', '.join(skills[:8])}); {dropped} unverifiable claims discarded")
        if ledger.unproven_resume_skills:
            await run.say("evidence", "warning", "On your resume but not provable from code (never cited): "
                          + ", ".join(ledger.unproven_resume_skills))
        return ledger

    return await _guarded(run, body())


# ---------- new target ----------
def _coerce(intent: Union[Intent, str, None], role_text: Any, pasted_text: Any, emit: Any
            ) -> tuple[Optional[str], Optional[str], Optional[str], Optional[Emit]]:
    if callable(role_text) and emit is None:         # run_new_target(intent, emit)
        role_text, emit = None, role_text
    if isinstance(intent, Intent):
        return intent.url, intent.role_text or role_text, intent.pasted_text or pasted_text, emit
    return intent, role_text, pasted_text, emit


def _existing_item(url: Optional[str]) -> Optional[ReviewItem]:
    if not url:
        return None
    target_id = db.find_target_by_url(url)
    if target_id is None or db.get_target_state(target_id) != "awaiting_review":
        return None
    row = db.fetchone("SELECT id FROM drafts WHERE target_id = ? AND kind = 'initial' AND superseded = 0 AND skipped = 0"
                      " ORDER BY id DESC LIMIT 1", (target_id,))
    return db.get_review_item(row["id"]) if row else None


def _pick_outcome(outcomes: list[EmailFinderOutcome]) -> EmailFinderOutcome:
    """Best address wins; ties go to the higher-ranked person (earlier in the list)."""
    def key(o: EmailFinderOutcome) -> tuple[int, int]:
        return (score.rank(o.best.confidence) if o.best else -1, 1 if o.recruiting_fallback else 0)
    best = outcomes[0]
    for o in outcomes[1:]:
        if key(o) > key(best):
            best = o
    return best


def _draft_warnings(outcome: EmailFinderOutcome, role: RoleInfo, checked: CheckedDraft) -> list[str]:
    warnings: list[str] = []
    if outcome.best is None:
        warnings.append("No email address found")
    elif score.rank(outcome.best.confidence) < MEDIUM:
        warnings.append("Low confidence address")
    if has_no_claims(checked):
        warnings.append("No proven claims match this role")
    if role.live is not True:
        warnings.append("Posting not confirmed live")
    return warnings


def _claim_counts(checked: CheckedDraft) -> tuple[int, int]:
    kept = len([s for s in checked.sentences if s.kind == "claim"])
    removed = len([r for r in checked.removed_claims if r.reason != "no proven claims left"])
    return kept, removed


async def run_new_target(intent: Union[Intent, str, None] = None, role_text: Any = None, pasted_text: Any = None,
                         emit: Optional[Emit] = None, *, url: Optional[str] = None) -> list[ReviewItem]:
    url_arg, role_text, pasted_text, emit = _coerce(intent, role_text, pasted_text, emit)
    url = url or url_arg
    run = _Run(emit)

    async def body() -> list[ReviewItem]:
        ledger = db.load_ledger()
        if ledger is None or not ledger.items:
            raise ColdProofError("setup", "NO_EVIDENCE", "Run setup first: send your GitHub username and resume.")
        if (existing := _existing_item(url)) is not None:
            await run.say("card", "done", f"You already have item {existing.item_no} for this posting; showing it.")
            return [existing]

        # 1. role
        await run.say("role", "started", "Fetching the posting")
        posting = await run.stage("role", "fetch", fetch_posting(url, role_text))
        if (existing := _existing_item(posting.url)) is not None:
            await run.say("card", "done", f"You already have item {existing.item_no} for this posting; showing it.")
            return [existing]
        role = await run.stage("role", "role", read_role(posting))
        run.target_id = state.create_target(role)
        run.to("researched")
        where = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby"}.get(posting.source)
        live = f" (live on {where})" if posting.live and where else (" (live)" if posting.live else " (not confirmed live)")
        await run.say("role", "done", f"Read the role: {len(role.requirements)} requirements{live}")
        if role.team_news:
            host = role.team_news.url.split("/")[2] if "//" in role.team_news.url else role.team_news.url
            await run.say("news", "done", f"Team news: {role.team_news.title} ({host.removeprefix('www.')})")
        else:
            await run.say("news", "warning", "No recent team news found; the email will cite the posting")

        # 2. people
        await run.say("people", "started", f"Looking for the right person at {role.company}")
        people = await run.stage("people", "people", find_people(role, pasted_text))
        if not people:
            raise ColdProofError("people", "NO_PEOPLE",
                                 f"I couldn't find a person to contact at {role.company}. "
                                 "Paste a name or their profile text and I'll try again.")
        contact_ids = db.save_people(run.target_id, people)
        await run.say("people", "done", f"Found {len(people)} possible contact{'s' if len(people) != 1 else ''}: "
                      + ", ".join(f"{_short(p)} ({p.title})" for p in people))

        # 3. email: first person with a medium-or-better address, else the best of up to 3
        await run.say("email", "started", "Finding a verified email address")
        outcomes: list[EmailFinderOutcome] = []
        extractor = LLMAddressExtractor()
        for person in people[:MAX_PEOPLE_TRIED]:
            outcome = await run.stage("email", "email", find_email(person, role, extractor))
            outcomes.append(outcome)
            if outcome.best and score.rank(outcome.best.confidence) >= MEDIUM:
                break
        chosen = _pick_outcome(outcomes)
        index = outcomes.index(chosen)
        person, contact_id = chosen.person, contact_ids[index]
        email_id = save_outcome(contact_id, chosen)
        run.to("contact_found")
        if chosen.best:
            await run.say("email", "done", f"Found {_short(person)}, {person.title} · email confidence "
                          f"{_label(chosen.best.confidence)}")
        else:
            await run.say("email", "warning", f"Found {_short(person)}, {person.title}, but no email address I can stand behind")

        # 4. draft
        await run.say("draft", "started", "Writing the draft and checking every claim")
        checked = await _write_checked(run, role, person, ledger)
        warnings = _draft_warnings(chosen, role, checked)
        item_no = db.save_draft(run.target_id, email_id, checked, contact_id=contact_id, warnings=warnings,
                                recruiting_fallback=chosen.recruiting_fallback)
        run.to("drafted", item_no=item_no)
        run.to("awaiting_review", item_no=item_no)
        kept, removed = _claim_counts(checked)
        await run.say("draft", "warning" if kept == 0 else "done",
                      f"Draft ready: {kept} proven claim{'s' if kept != 1 else ''}, {removed} removed")
        return [db.get_review_item(item_no)]

    return await _guarded(run, body())


# ---------- edit ----------
async def run_edit(item_no: int, note: str, emit: Optional[Emit] = None) -> ReviewItem:
    run = _Run(emit)

    async def body() -> ReviewItem:
        item = db.get_review_item(item_no)                     # UNKNOWN_ITEM if it never existed
        run.target_id = None                                   # an edit never moves the target to `failed`
        row = db.fetchone("SELECT email_id, contact_id, superseded, skipped, kind FROM drafts WHERE id = ?", (item_no,))
        if (row["superseded"] or row["skipped"] or item.state != "awaiting_review" or row["kind"] != "initial"):
            raise ColdProofError("draft", "NOT_EDITABLE",
                                 f"Item {item_no} can't be edited any more. Type status to see what's current.")
        ledger = db.load_ledger()
        if ledger is None:
            raise ColdProofError("setup", "NO_EVIDENCE", "Run setup first: send your GitHub username and resume.")
        await run.say("draft", "started", f"Rewriting item {item_no}")
        checked = await _write_checked(run, item.role, item.person, ledger, note)
        kept_warnings = [w for w in item.warnings if "proven claims" not in w]
        warnings = kept_warnings + (["No proven claims match this role"] if has_no_claims(checked) else [])
        new_no = db.save_draft(item.target_id, row["email_id"], checked, contact_id=row["contact_id"],
                               warnings=warnings, recruiting_fallback=item.recruiting_fallback)
        db.supersede_draft(item_no)
        kept, removed = _claim_counts(checked)
        await run.say("draft", "warning" if kept == 0 else "done",
                      f"New draft is item {new_no}: {kept} proven claim{'s' if kept != 1 else ''}, {removed} removed")
        return db.get_review_item(new_no)

    return await _guarded(run, body())
