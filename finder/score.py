"""Confidence labels and their reasons, computed from facts by code (owner: Pratham).

| Evidence                                                        | Label        |
| --------------------------------------------------------------- | ------------ |
| Found word for word on a public page, linked to that person     | very_high    |
| Published on a page but not tied to the person (shared inbox)   | high         |
| Mailbox check valid on a domain that rejects fake addresses     | high         |
| Catch-all domain, >= 3 real addresses share the format          | medium_high  |
| Catch-all domain, format from 1-2 addresses                     | medium       |
| Not checked / inconclusive, format backed by real addresses     | medium (cap) |
| No company evidence; most common global format only             | low          |

Format support counts only when the candidate uses the domain's winning format. A very common name at a
company known to have > 1,000 staff drops one level; unknown size means no drop (and the reason says so).
`invalid` candidates are discarded (score returns None).
"""
from __future__ import annotations

from typing import Optional

from contracts import CheckResult, Confidence, DomainInfo, Origin

LEVELS: tuple[Confidence, ...] = ("low", "medium", "medium_high", "high", "very_high")


def rank(label: Confidence) -> int:
    return LEVELS.index(label)


def _drop(label: Confidence) -> Confidence:
    return LEVELS[max(0, rank(label) - 1)]


def effective_support(fmt: Optional[str], domain_info: DomainInfo) -> int:
    return domain_info.format_support if fmt and fmt == domain_info.format else 0


def confidence(origin: Origin, check_result: CheckResult, domain_info: DomainInfo, *, fmt: Optional[str] = None,
               linked_to_person: bool = False, is_common_name: bool = False,
               company_large: Optional[bool] = None) -> Optional[Confidence]:
    if check_result == "invalid":
        return None
    support = effective_support(fmt, domain_info)
    catch_all = domain_info.is_catch_all is True or check_result == "catch_all"
    if origin == "found_on_page":
        label: Confidence = "very_high" if linked_to_person else "high"
    elif check_result == "valid" and domain_info.is_catch_all is False:
        label = "high"
    elif catch_all:
        label = "medium_high" if support >= 3 else "medium" if support >= 1 else "low"
    else:   # valid with unknown catch-all status, unknown, not_checked
        label = "medium" if support >= 1 else "low"
    if is_common_name and company_large is True:
        label = _drop(label)
    return label


_CHECK_TEXT = {
    "valid": "mailbox check passed",
    "catch_all": "domain accepts any address (catch-all), so the mailbox can't be confirmed",
    "unknown": "mailbox check was inconclusive",
    "not_checked": "mailbox not checked",
}


def reason(origin: Origin, check_result: CheckResult, domain_info: DomainInfo, *, fmt: Optional[str] = None,
           source_url: Optional[str] = None, linked_to_person: bool = False, is_common_name: bool = False,
           company_large: Optional[bool] = None) -> str:
    """One human line built only from the facts, e.g. 'mailbox check passed; format first.last (5 examples)'."""
    parts: list[str] = []
    if origin == "found_on_page":
        parts.append(f"found on {source_url}" if linked_to_person else f"published on {source_url} (shared inbox)")
    else:
        if check_result == "valid" and domain_info.is_catch_all is not False:
            parts.append("mailbox check passed, but the domain's catch-all status is unknown")
        else:
            parts.append(_CHECK_TEXT.get(check_result, check_result))
        support = effective_support(fmt, domain_info)
        if support:
            parts.append(f"format {fmt} ({support} example{'s' if support != 1 else ''})")
        elif domain_info.format:
            parts.append(f"format {fmt}; the company's addresses mostly use {domain_info.format}")
        else:
            parts.append(f"format {fmt}; no real addresses found at {domain_info.domain}")
    if is_common_name and company_large is True:
        parts.append("common name at a large company (one level lower)")
    elif is_common_name and company_large is None:
        parts.append("common name; company size unknown, so no adjustment")
    return "; ".join(parts)
