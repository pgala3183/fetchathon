"""Where every email address came from (owner: Pratham). Hard rule 1 support.

`record_page(url, raw_text)` must be called for every page fetched in this run (Naman's extractor and
research code, and `scout/ats.py`). An address counts as "on a page" only if it appears verbatim, as a
whole address, in a recorded page's raw text: `a@acme.com` does not match inside `ba@acme.com`.

`generate.py` is the only caller of `register_generated`.
"""
from __future__ import annotations

import re
import threading
from collections import OrderedDict

MAX_PAGES = 200

_lock = threading.Lock()
_pages: "OrderedDict[str, str]" = OrderedDict()   # url -> lowercased raw text, LRU order
_generated: set[str] = set()

# Characters that may sit directly before/after an address without being part of it.
_LOCAL_CHARS = r"A-Za-z0-9._%+\-"
_DOMAIN_CHARS = r"A-Za-z0-9\-"


def _pattern(address: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?<![{_LOCAL_CHARS}]){re.escape(address)}(?![{_DOMAIN_CHARS}])(?!\.[{_DOMAIN_CHARS}])",
        re.IGNORECASE,
    )


def normalize(address: str) -> str:
    return address.strip().strip("<>").lower()


def record_page(url: str, raw_text: str) -> None:
    """Remember a fetched page's raw text (LRU, at most MAX_PAGES pages)."""
    if not url or raw_text is None:
        return
    with _lock:
        _pages[url] = raw_text.lower()
        _pages.move_to_end(url)
        while len(_pages) > MAX_PAGES:
            _pages.popitem(last=False)


def page_contains(address: str) -> list[str]:
    """URLs of recorded pages whose raw text contains `address` verbatim (case-insensitive)."""
    addr = normalize(address)
    if "@" not in addr:
        return []
    pattern = _pattern(addr)
    with _lock:
        snapshot = list(_pages.items())
    return [url for url, text in snapshot if addr in text and pattern.search(text)]


def register_generated(address: str) -> None:
    with _lock:
        _generated.add(normalize(address))


def is_generated(address: str) -> bool:
    with _lock:
        return normalize(address) in _generated


def clear() -> None:
    """Forget everything (tests; a fresh run)."""
    with _lock:
        _pages.clear()
        _generated.clear()
