"""The address rule, enforced in code (owner: Pratham). BUILD_SPEC hard rule 1.

An address may reach the user or Gmail only if it
  (a) appears verbatim in the raw text of a page recorded in this run (finder.provenance), or
  (b) was built by finder/generate.py in this run, or
  (c) passed (a) or (b) earlier and was stored in `address_provenance` (restarts, send time).
Anything else raises ColdProofError(ADDRESS_RULE_VIOLATION) and writes an audit row.

Called by finder.pipeline.find_email before returning, by mailroom.gmail.send_approved before calling
Gmail, and by the card renderer.
"""
from __future__ import annotations

import logging
import re

import db
import settings
from contracts import ColdProofError
from finder import provenance

log = logging.getLogger("coldproof.guard")

EMAIL_RE = re.compile(r"[a-z0-9._%+\-]+@[a-z0-9\-]+(\.[a-z0-9\-]+)+")


def _violation(address: str, why: str) -> ColdProofError:
    db.audit("guard", "address_rule_violation", {"address": address, "why": why})
    log.warning("address rule violation", extra={"address": settings.log_address(address), "why": why})
    return ColdProofError("email", "ADDRESS_RULE_VIOLATION",
                          "Dropped an email address that wasn't on a fetched page or built by the generator.")


def assert_address_allowed(address: str) -> None:
    addr = provenance.normalize(address)
    if not EMAIL_RE.fullmatch(addr):
        raise _violation(addr, "not a well-formed address")
    pages = provenance.page_contains(addr)
    if pages:
        for url in pages:
            db.record_provenance(addr, "found_on_page", url)
        return
    if provenance.is_generated(addr):
        db.record_provenance(addr, "generated", None)
        return
    if db.has_provenance(addr):
        return
    raise _violation(addr, "not on any fetched page and not generated")


def is_allowed(address: str) -> bool:
    """Same check as `assert_address_allowed`, for filtering lists (violations are still audited)."""
    try:
        assert_address_allowed(address)
    except ColdProofError:
        return False
    return True
