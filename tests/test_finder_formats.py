from __future__ import annotations

import pytest

from finder import formats


def test_bs02_format_counting():
    pairs = [("John Smith", "jsmith"), ("Ana Ruiz", "aruiz"), ("Li Wei", "lwei")]
    assert formats.count(pairs) == ("flast", 3)


@pytest.mark.parametrize("name,local,expected", [
    ("Dana Lee", "dana.lee", "first.last"),
    ("Dana Lee", "danalee", "firstlast"),
    ("Dana Lee", "dlee", "flast"),
    ("Dana Lee", "dana", "first"),
    ("Dana Lee", "dana_lee", "first_last"),
    ("Dana Lee", "danal", "firstl"),
    ("Dana Lee", "lee.dana", "last.first"),
    ("Dana Lee", "dl", None),
    ("José Núñez", "jose.nunez", "first.last"),              # accents folded
    ("Dr. Sarah O'Brien, PhD", "sobrien", "flast"),            # titles + punctuation stripped
    ("Juan de la Cruz", "juan.delacruz", "first.last"),        # particles join the last name
    ("Juan de la Cruz", "jcruz", "flast"),                      # ...or are dropped
    ("Mary Ann Smith", "mary.smith", "first.last"),            # middle name ignored
])
def test_classify(name, local, expected):
    assert formats.classify(name, local) == expected


def test_tie_goes_to_global_order():
    pairs = [("Dana Lee", "dlee"), ("Ana Ruiz", "ana.ruiz")]
    assert formats.count(pairs) == ("first.last", 1)
    assert formats.count([("Dana Lee", "danalee"), ("Ana Ruiz", "ana")]) == ("firstlast", 1)


def test_count_ignores_unclassifiable_pairs():
    assert formats.count([("Dana Lee", "xyz"), ("Cher", "cher")]) == (None, 0)


def test_name_parts():
    assert formats.name_parts("Zoë Ångström") == [("zoe", "angstrom")]
    assert formats.name_parts("Ludwig van Beethoven") == [("ludwig", "vanbeethoven"), ("ludwig", "beethoven")]
    assert formats.name_parts("Madonna") == []
