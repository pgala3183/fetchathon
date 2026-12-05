"""Candidate address generation (owner: Pratham). THE ONLY PLACE EMAIL ADDRESSES ARE BUILT.

For each name variant, the winning format first, then the next 2 formats in global order. Candidates are
ordered format-first (the winning format for every variant before any second-choice format), deduped,
capped at 9, and each one is registered in finder.provenance so the guard lets it through.
"""
from __future__ import annotations

import re
import secrets
from typing import Optional

from contracts import Person
from finder import formats, provenance

MAX_CANDIDATES = 9
_DOMAIN_RE = re.compile(r"^[a-z0-9\-]+(\.[a-z0-9\-]+)+$")


def probe_address(domain: str) -> str:
    """Random impossible address for the catch-all test. Sent only to the verifier, never registered,
    so the guard can never let it reach the user or Gmail."""
    return f"zq8x7k2m{secrets.token_hex(2)}@{domain.strip().lower()}"


def formats_to_try(winner: Optional[str]) -> list[str]:
    order = [winner] if winner in formats.FORMATS else []
    order += [f for f in formats.GLOBAL_ORDER if f not in order]
    return order[:3]


def _variants(person: Person) -> list[str]:
    names = [person.full_name, *person.name_variants]
    return list(dict.fromkeys(n.strip() for n in names if n and n.strip()))


def candidates(person: Person, domain: str, winner: Optional[str]) -> list[tuple[str, str]]:
    """[(address, format)] best first. Empty if the domain is malformed or no variant has first+last."""
    domain = domain.strip().lower().lstrip("@")
    if not _DOMAIN_RE.match(domain):
        return []
    readings = [r for name in _variants(person) for r in formats.name_parts(name)]
    out: dict[str, str] = {}
    for fmt in formats_to_try(winner):
        for first, last in readings:
            address = f"{formats.build(first, last, fmt)}@{domain}"
            out.setdefault(address, fmt)
            if len(out) == MAX_CANDIDATES:
                break
        if len(out) == MAX_CANDIDATES:
            break
    for address in out:
        provenance.register_generated(address)
    return list(out.items())
