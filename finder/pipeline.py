"""Email finder orchestration (owner: Pratham). BUILD_SPEC section 7.4, in order:

1. Direct mention: addresses the extractor found next to the person's name, verbatim on a fetched page.
   A very_high result stops here.
2. MX lookup on the company domain.
3. Real addresses at the domain (shared inboxes and other domains excluded) -> format counting, merged
   with what we learned about the domain before.
4. Candidate generation (finder/generate.py, the only place addresses are built).
5. Catch-all test once per domain (cached), then mailbox checks best-first, at most 3 per person, stopping
   at the first `valid` on a domain that rejects fake addresses. On a catch-all domain no mailbox check is
   spent: every answer would be "accepted".
6. Score every survivor; best = highest label, ties to the higher format support.
7. If nothing reaches medium: offer a published recruiting inbox found on a page at that domain.
8. Save what we learned about the domain. `save_outcome(contact_id, outcome)` stores the email rows and
   returns the best one's id for `db.save_draft`.

Every address in the outcome passed finder.guard.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

import db
import settings
from contracts import (
    AddressExtractor,
    CheckResult,
    ColdProofError,
    DomainInfo,
    EmailFinderOutcome,
    EmailResult,
    FoundAddress,
    Person,
    RoleInfo,
)
from finder import common_names, formats, generate, guard, provenance, score, verify

log = logging.getLogger("coldproof.finder")

MAX_CHECKS_PER_PERSON = 3
CHECK_DEADLINE_S = 25.0
MAX_ALTERNATIVES = 3
RECRUITING_LOCALS: tuple[str, ...] = ("jobs", "careers", "recruiting", "recruiters", "recruitment", "talent", "hiring")
SHARED_LOCALS = frozenset(RECRUITING_LOCALS) | {
    "hr", "people", "info", "hello", "hi", "contact", "press", "media", "pr", "support", "help", "sales", "team",
    "admin", "office", "privacy", "security", "legal", "marketing", "partners", "noreply", "no-reply", "careers-us"}


def _split(address: str) -> tuple[str, str]:
    local, _, domain = provenance.normalize(address).partition("@")
    return local, domain


def _at_domain(address_domain: str, domain: str) -> bool:
    return address_domain == domain or address_domain.endswith("." + domain)


def _is_shared(found: FoundAddress) -> bool:
    return found.is_shared_inbox or _split(found.address)[0] in SHARED_LOCALS


def _same_person(name: Optional[str], person: Person) -> bool:
    if not name:
        return False
    theirs = set(formats.name_parts(name))
    return any(theirs & set(formats.name_parts(v)) for v in (person.full_name, *person.name_variants))


def _merge_format(prior: Optional[DomainInfo], winner: Optional[str], support: int) -> tuple[Optional[str], int]:
    if prior is None or not prior.format:
        return winner, support
    if winner is None:
        return prior.format, prior.format_support
    if winner == prior.format:
        return winner, max(support, prior.format_support)      # same examples seen again: don't double count
    return (winner, support) if support >= prior.format_support else (prior.format, prior.format_support)


async def find_email(person: Person, role: RoleInfo, extractor: AddressExtractor, *,
                     verifier: Optional[verify.VerifyBackend] = None,
                     company_large: Optional[bool] = None) -> EmailFinderOutcome:
    domain = role.domain.strip().lower()
    verifier = verifier or verify.get_backend()
    common = common_names.is_common(person.full_name)
    prior = db.get_domain(domain)
    info = prior.model_copy() if prior else DomainInfo(domain=domain, mx_host=None, format=None, is_catch_all=None)
    facts = dict(is_common_name=common, company_large=company_large)
    shared: list[FoundAddress] = []

    # 1. direct mention
    direct: list[EmailResult] = []
    for found in await extractor.find_person_addresses(person, role):
        if _is_shared(found):
            shared.append(found)
            continue
        addr = provenance.normalize(found.address)
        if not _same_person(found.person_name, person) or not guard.is_allowed(addr):
            continue
        pages = provenance.page_contains(addr)
        if not pages:          # allowed only via generator/DB: not "found on a page" in this run
            continue
        source = found.source_url if found.source_url in pages else pages[0]
        local, addr_domain = _split(addr)
        fmt = formats.classify(person.full_name, local) if _at_domain(addr_domain, domain) else None
        label = score.confidence("found_on_page", "not_checked", info, fmt=fmt, linked_to_person=True, **facts)
        direct.append(EmailResult(
            address=addr, origin="found_on_page", source_url=source, format=fmt,
            format_support=score.effective_support(fmt, info), check_result="not_checked", confidence=label,
            reason=score.reason("found_on_page", "not_checked", info, fmt=fmt, source_url=source,
                                linked_to_person=True, **facts)))
    direct.sort(key=lambda r: (-score.rank(r.confidence), not _at_domain(_split(r.address)[1], domain)))
    if direct and direct[0].confidence == "very_high":
        return _finish(person, info, direct, None, save_domain=False)

    # 2. MX
    takes_mail = True
    try:
        info.mx_host = await verify.mx_lookup(domain)
    except ColdProofError as exc:
        if exc.code != "NO_DOMAIN":
            raise
        takes_mail, info.mx_host = False, None

    # 3. real addresses at the domain -> format
    pairs: list[tuple[str, str]] = []
    for found in await extractor.collect_domain_addresses(role):
        local, addr_domain = _split(found.address)
        if not _at_domain(addr_domain, domain):
            continue
        if _is_shared(found):
            shared.append(found)
        elif found.person_name and guard.is_allowed(found.address) and provenance.page_contains(found.address):
            pairs.append((found.person_name, local))
    info.format, info.format_support = _merge_format(prior, *formats.count(pairs))

    # 4 + 5. generate and check
    scored: list[EmailResult] = list(direct)
    if takes_mail:
        scored += await _check_candidates(person, info, verifier, facts)

    # 6. best
    ranked = sorted(enumerate(scored), key=lambda p: (-score.rank(p[1].confidence), -p[1].format_support, p[0]))
    ordered = [r for _, r in ranked]

    # 7. recruiting fallback
    fallback = None
    if not ordered or score.rank(ordered[0].confidence) < score.rank("medium"):
        fallback = _recruiting_fallback(shared, domain, info)

    return _finish(person, info, ordered, fallback, save_domain=True)


async def _check_candidates(person: Person, info: DomainInfo, verifier: verify.VerifyBackend,
                            facts: dict) -> list[EmailResult]:
    candidates = generate.candidates(person, info.domain, info.format)
    if not candidates:
        return []
    deadline = time.monotonic() + CHECK_DEADLINE_S

    async def timed_check(address: str) -> CheckResult:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "not_checked"
        try:
            return await asyncio.wait_for(verifier.check(address), timeout=remaining)
        except asyncio.TimeoutError:
            return "unknown"

    if info.is_catch_all is None:
        result = await timed_check(generate.probe_address(info.domain))
        info.is_catch_all = True if result in ("valid", "catch_all") else False if result == "invalid" else None

    out: list[EmailResult] = []
    checks = 0
    for address, fmt in candidates:
        if info.is_catch_all:
            result: CheckResult = "catch_all"
        elif checks < MAX_CHECKS_PER_PERSON:
            result = await timed_check(address)
            checks += 1
        else:
            result = "not_checked"
        label = score.confidence("generated", result, info, fmt=fmt, **facts)
        if label is None:          # invalid: discarded
            continue
        out.append(EmailResult(
            address=address, origin="generated", source_url=None, format=fmt,
            format_support=score.effective_support(fmt, info), check_result=result, confidence=label,
            reason=score.reason("generated", result, info, fmt=fmt, **facts)))
        if result == "valid" and info.is_catch_all is False:
            break                  # confirmed mailbox on a domain that rejects fakes: stop here
    return out


def _recruiting_fallback(shared: list[FoundAddress], domain: str, info: DomainInfo) -> Optional[EmailResult]:
    options: list[tuple[int, str, str]] = []
    for found in shared:
        local, addr_domain = _split(found.address)
        if local not in RECRUITING_LOCALS or not _at_domain(addr_domain, domain):
            continue
        pages = provenance.page_contains(found.address)
        if pages and guard.is_allowed(found.address):
            source = found.source_url if found.source_url in pages else pages[0]
            options.append((RECRUITING_LOCALS.index(local), provenance.normalize(found.address), source))
    if not options:
        return None
    _, address, source = min(options)
    return EmailResult(address=address, origin="found_on_page", source_url=source, format=None, format_support=0,
                       check_result="not_checked",
                       confidence=score.confidence("found_on_page", "not_checked", info) or "low",
                       reason=score.reason("found_on_page", "not_checked", info, source_url=source))


def _finish(person: Person, info: DomainInfo, ordered: list[EmailResult], fallback: Optional[EmailResult], *,
            save_domain: bool) -> EmailFinderOutcome:
    # Last line of defense: nothing leaves the finder without passing the address rule.
    ordered = [r for r in ordered if guard.is_allowed(r.address)]
    if fallback is not None and not guard.is_allowed(fallback.address):
        fallback = None
    best, alternatives = (ordered[0], ordered[1:1 + MAX_ALTERNATIVES]) if ordered else (None, [])
    if save_domain:
        db.save_domain(info)
    log.info("find_email done", extra={
        "domain": info.domain, "best": settings.log_address(best.address) if best else None,
        "confidence": best.confidence if best else None, "fallback": bool(fallback)})
    return EmailFinderOutcome(person=person, best=best, alternatives=alternatives, recruiting_fallback=fallback,
                              domain_info=info)


def save_outcome(contact_id: int, outcome: EmailFinderOutcome) -> Optional[int]:
    """Store the best address and its alternatives for a contact; returns the best one's email id
    (pass it to `db.save_draft`), or None when no address was found."""
    best_id = db.save_email(contact_id, outcome.best) if outcome.best else None
    for alternative in outcome.alternatives:
        db.save_email(contact_id, alternative)
    return best_id
