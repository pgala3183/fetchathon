"""Email format classification and counting (owner: Pratham).

Seven formats: first.last, firstlast, flast, first, first_last, firstl, last.first.
Names are lowercased, ASCII-folded (José -> jose) and stripped of punctuation. Particles stay with the
last name (Juan de la Cruz -> last "delacruz"); middle names are ignored.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Optional

# Global default order; also the tie-break order when counting.
GLOBAL_ORDER: tuple[str, ...] = ("first.last", "flast", "firstlast", "first", "first_last", "firstl", "last.first")
FORMATS = frozenset(GLOBAL_ORDER)

_PARTICLES = {"de", "del", "della", "da", "di", "du", "la", "le", "van", "von", "der", "den", "ter", "st", "dos", "das", "bin", "al"}
_DROP = {"dr", "mr", "mrs", "ms", "mx", "prof", "jr", "sr", "ii", "iii", "iv", "phd", "md", "mba", "esq"}


def fold(text: str) -> str:
    """Lowercase ASCII with accents removed: 'Zoë Ångström' -> 'zoe angstrom'."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).encode("ascii", "ignore").decode().lower()


def name_tokens(full_name: str) -> list[str]:
    raw = re.split(r"[\s,]+", fold(full_name))
    tokens = [re.sub(r"[^a-z]", "", t) for t in raw]   # "o'brien" -> "obrien", "mary-jane" -> "maryjane"
    return [t for t in tokens if t and t not in _DROP]


def name_parts(full_name: str) -> list[tuple[str, str]]:
    """(first, last) readings of a name, most likely first. Empty if there is no usable first+last."""
    tokens = name_tokens(full_name)
    if len(tokens) < 2:
        return []
    first = tokens[0]
    i = len(tokens) - 1
    while i > 1 and tokens[i - 1] in _PARTICLES:
        i -= 1
    last = "".join(tokens[i:])
    readings = [(first, last)]
    if tokens[-1] != last:
        readings.append((first, tokens[-1]))     # "de la Cruz" may be written just "cruz"
    return readings


def build(first: str, last: str, fmt: str) -> str:
    """Local part for a (first, last) pair in a format."""
    return {
        "first.last": f"{first}.{last}",
        "firstlast": f"{first}{last}",
        "flast": f"{first[:1]}{last}",
        "first": first,
        "first_last": f"{first}_{last}",
        "firstl": f"{first}{last[:1]}",
        "last.first": f"{last}.{first}",
    }[fmt]


def classify(full_name: str, local_part: str) -> Optional[str]:
    """Which format a real (name, address local part) pair uses, or None."""
    local = local_part.strip().lower()
    for first, last in name_parts(full_name):
        for fmt in GLOBAL_ORDER:
            if build(first, last, fmt) == local:
                return fmt
    return None


def count(pairs: list[tuple[str, str]]) -> tuple[Optional[str], int]:
    """Winning format and how many real pairs support it. Ties go to the earlier format in GLOBAL_ORDER."""
    counts = Counter(fmt for name, local in pairs if (fmt := classify(name, local)))
    if not counts:
        return None, 0
    winner = max(counts, key=lambda f: (counts[f], -GLOBAL_ORDER.index(f)))
    return winner, counts[winner]
