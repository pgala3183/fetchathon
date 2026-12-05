from __future__ import annotations

import pytest

from contracts import DomainInfo
from finder import common_names, score


def _domain(fmt="first.last", support=5, catch_all=False) -> DomainInfo:
    return DomainInfo(domain="acme.com", mx_host="mx.acme.com", format=fmt, format_support=support,
                      is_catch_all=catch_all)


def test_bs04_confidence():
    assert score.confidence("found_on_page", "not_checked", _domain(), linked_to_person=True) == "very_high"
    assert score.confidence("generated", "valid", _domain(catch_all=False), fmt="first.last") == "high"


def test_bs03_catch_all_caps_at_medium_high():
    d = _domain(support=9, catch_all=True)
    labels = {score.confidence("generated", r, d, fmt="first.last") for r in ("valid", "catch_all", "unknown")}
    assert labels == {"medium_high"}
    assert score.confidence("generated", "catch_all", _domain(support=2, catch_all=True), fmt="first.last") == "medium"
    assert score.confidence("generated", "catch_all", _domain(support=0, catch_all=True), fmt="first.last") == "low"


def test_support_counts_only_for_the_winning_format():
    d = _domain(fmt="flast", support=5, catch_all=True)
    assert score.confidence("generated", "catch_all", d, fmt="first.last") == "low"
    assert score.effective_support("first.last", d) == 0 and score.effective_support("flast", d) == 5


def test_unchecked_caps_at_medium():
    assert score.confidence("generated", "not_checked", _domain(catch_all=None), fmt="first.last") == "medium"
    assert score.confidence("generated", "unknown", _domain(catch_all=False), fmt="first.last") == "medium"
    assert score.confidence("generated", "not_checked", _domain(fmt=None, support=0, catch_all=None),
                            fmt="first.last") == "low"
    # a pass without knowing whether the domain is catch-all is not "high"
    assert score.confidence("generated", "valid", _domain(catch_all=None), fmt="first.last") == "medium"


def test_invalid_is_discarded():
    assert score.confidence("generated", "invalid", _domain(), fmt="first.last") is None


def test_common_name_drop_only_when_company_is_known_large():
    d = _domain(catch_all=False)
    assert score.confidence("generated", "valid", d, fmt="first.last", is_common_name=True,
                            company_large=True) == "medium_high"
    assert score.confidence("generated", "valid", d, fmt="first.last", is_common_name=True,
                            company_large=None) == "high"
    assert score.confidence("generated", "catch_all", _domain(support=0, catch_all=True), fmt="x",
                            is_common_name=True, company_large=True) == "low"    # never below low


def test_shared_inbox_on_a_page_is_high():
    assert score.confidence("found_on_page", "not_checked", _domain(), linked_to_person=False) == "high"


@pytest.mark.parametrize("kwargs,expected", [
    (dict(origin="generated", check_result="valid", fmt="first.last"),
     "mailbox check passed; format first.last (5 examples)"),
    (dict(origin="found_on_page", check_result="not_checked", source_url="https://acme.com/team",
          linked_to_person=True), "found on https://acme.com/team"),
    (dict(origin="generated", check_result="not_checked", fmt="flast"),
     "mailbox not checked; format flast; the company's addresses mostly use first.last"),
    (dict(origin="generated", check_result="valid", fmt="first.last", is_common_name=True, company_large=None),
     "mailbox check passed; format first.last (5 examples); common name; company size unknown, so no adjustment"),
])
def test_reason_is_built_from_facts(kwargs, expected):
    assert score.reason(domain_info=_domain(), **kwargs) == expected


def test_common_names():
    assert common_names.is_common("John Smith") and common_names.is_common("Maria Garcia")
    assert not common_names.is_common("Priya Raman") and not common_names.is_common("John Zylstra")
