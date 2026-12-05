"""Fetch a job posting from its ATS (owner: Pratham).

    fetch_posting(url, role_text) -> PostingRaw

Greenhouse, Lever and Ashby are read through their public job-board APIs (no auth), which also tells us
the posting is live right now. Anything else is read as a page (Tavily extract, then a plain GET) with
`live=None`. A "Role at Company" text is matched against the company's boards on all three ATSs.
linkedin.com is never opened (hard rule 4). Every posting's text is recorded in finder.provenance.

Run `python -m scout.ats <url | "Role at Company">` to see what a link returns.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Literal, Optional
from urllib.parse import parse_qs, urlparse

import httpx

import net
import settings
from contracts import ColdProofError, PostingRaw
from finder import provenance

log = logging.getLogger("coldproof.ats")

ATS_TIMEOUT = 10.0
MATCH_THRESHOLD = 0.6
Provider = Literal["greenhouse", "lever", "ashby"]
PROVIDER_NAMES = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby"}

GREENHOUSE_HOSTS = {"boards.greenhouse.io", "job-boards.greenhouse.io",
                    "boards.eu.greenhouse.io", "job-boards.eu.greenhouse.io"}
LEVER_HOSTS = {"jobs.lever.co": "api.lever.co", "jobs.eu.lever.co": "api.eu.lever.co"}
ASHBY_HOST = "jobs.ashbyhq.com"


# ---------- HTML -> text ----------
class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"}
    SKIP = {"script", "style", "noscript", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n- " if tag == "li" else "\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    """Plain text from HTML (also handles Greenhouse's HTML-escaped HTML)."""
    if "&lt;" in markup and "<" not in markup:
        markup = html.unescape(markup)
    parser = _TextExtractor()
    parser.feed(markup)
    parser.close()
    lines = (re.sub(r"[ \t ]+", " ", line).strip() for line in "".join(parser.parts).splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _compose(*sections: Optional[str]) -> str:
    return "\n\n".join(s.strip() for s in sections if s and s.strip())


# ---------- URL parsing ----------
@dataclass(frozen=True)
class AtsRef:
    provider: Provider
    board: str
    job_id: str
    api_host: str = ""
    guessed: bool = False      # board token inferred from a company domain (a 404 then means "wrong guess")


def _guess_board_from_host(host: str) -> Optional[str]:
    labels = [x for x in host.lower().split(".") if x not in {"www", "careers", "jobs", "boards"}]
    return labels[-2] if len(labels) >= 2 else None


def parse_ats_url(url: str) -> Optional[AtsRef]:
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p]
    query = parse_qs(parsed.query)

    if host in GREENHOUSE_HOSTS:
        if len(parts) >= 3 and parts[1] == "jobs" and parts[2].isdigit():
            return AtsRef("greenhouse", parts[0], parts[2], guessed=".eu." in host)
        if query.get("for") and query.get("token"):                  # /embed/job_app?for=acme&token=123
            return AtsRef("greenhouse", query["for"][0], query["token"][0])
    if query.get("gh_jid") and query["gh_jid"][0].isdigit():
        board = (query.get("for") or query.get("board") or [None])[0] or _guess_board_from_host(host)
        if board:
            return AtsRef("greenhouse", board, query["gh_jid"][0], guessed="for" not in query)
    if host in LEVER_HOSTS and len(parts) >= 2:
        return AtsRef("lever", parts[0], parts[1], api_host=LEVER_HOSTS[host])
    if host == ASHBY_HOST and len(parts) >= 2:
        return AtsRef("ashby", parts[0], parts[1])
    return None


def _is_linkedin(url: str) -> bool:
    host = (urlparse(url if "://" in url else f"https://{url}").hostname or "").lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com") or host == "lnkd.in"


# ---------- providers ----------
def _closed(provider: Provider) -> ColdProofError:
    return ColdProofError("role", "POSTING_CLOSED", f"This posting isn't live anymore on {PROVIDER_NAMES[provider]}.")


def _unreachable(provider: str) -> ColdProofError:
    return ColdProofError("role", "POSTING_NOT_FOUND", f"Couldn't reach {provider} right now. Try again in a minute.",
                          retryable=True)


async def _get_json(c: httpx.AsyncClient, provider: Provider, url: str, **kw: Any) -> Any:
    try:
        r = await net.request(c, "GET", url, **kw)
    except httpx.HTTPError as exc:
        log.warning("ats unreachable", extra={"provider": provider, "error": type(exc).__name__})
        raise _unreachable(PROVIDER_NAMES[provider]) from exc
    if r.status_code == 404:
        raise _closed(provider)
    if r.status_code != 200:
        raise _unreachable(PROVIDER_NAMES[provider])
    try:
        return r.json()
    except ValueError as exc:
        raise _unreachable(PROVIDER_NAMES[provider]) from exc


def _posting(source: Provider | Literal["page", "text"], url: Optional[str], company: Optional[str],
             title: Optional[str], text: str, live: Optional[bool]) -> PostingRaw:
    posting = PostingRaw(source=source, url=url, company_hint=company, role_title_hint=title, raw_text=text,
                         live=live, fetched_at=datetime.now(timezone.utc))
    if url:
        provenance.record_page(url, text)
    return posting


def _slug_company(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


def _greenhouse_posting(job: dict[str, Any], board: str, url: Optional[str]) -> PostingRaw:
    location = (job.get("location") or {}).get("name")
    departments = ", ".join(d["name"] for d in job.get("departments") or [] if d.get("name"))
    company = job.get("company_name") or _slug_company(board)
    text = _compose(job.get("title"), company, location and f"Location: {location}",
                    departments and f"Department: {departments}", html_to_text(job.get("content") or ""))
    return _posting("greenhouse", url or job.get("absolute_url"), company, job.get("title"), text, True)


def _lever_posting(job: dict[str, Any], site: str, url: Optional[str]) -> PostingRaw:
    cats = job.get("categories") or {}
    lists = [_compose(item.get("text"), html_to_text(item.get("content") or "")) for item in job.get("lists") or []]
    text = _compose(job.get("text"), cats.get("location") and f"Location: {cats['location']}",
                    cats.get("team") and f"Team: {cats['team']}", job.get("openingPlain"),
                    job.get("descriptionBodyPlain") or job.get("descriptionPlain"), *lists, job.get("additionalPlain"))
    return _posting("lever", url or job.get("hostedUrl"), _slug_company(site), job.get("text"), text, True)


def _ashby_posting(job: dict[str, Any], board: str, url: Optional[str]) -> PostingRaw:
    title = (job.get("title") or "").strip()
    location = job.get("location")
    team = " / ".join(x for x in (job.get("department"), job.get("team")) if x)
    body = job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml") or "")
    text = _compose(title, location and f"Location: {location}", team and f"Team: {team}", body)
    return _posting("ashby", url or job.get("jobUrl"), _slug_company(board), title, text, True)


async def _fetch_ats(c: httpx.AsyncClient, ref: AtsRef, url: Optional[str]) -> PostingRaw:
    if ref.provider == "greenhouse":
        job = await _get_json(c, "greenhouse",
                              f"https://boards-api.greenhouse.io/v1/boards/{ref.board}/jobs/{ref.job_id}",
                              params={"questions": "true"})
        return _greenhouse_posting(job, ref.board, url)
    if ref.provider == "lever":
        job = await _get_json(c, "lever", f"https://{ref.api_host}/v0/postings/{ref.board}/{ref.job_id}",
                              params={"mode": "json"})
        return _lever_posting(job, ref.board, url)
    board = await _get_json(c, "ashby", f"https://api.ashbyhq.com/posting-api/job-board/{ref.board}",
                            params={"includeCompensation": "true"})
    job = next((j for j in board.get("jobs") or [] if j.get("id") == ref.job_id), None)
    if job is None:
        raise _closed("ashby")
    return _ashby_posting(job, ref.board, url)


# ---------- pages (Tavily extract, then a plain GET) ----------
async def _tavily(c: httpx.AsyncClient, path: str, payload: dict[str, Any]) -> Optional[dict[str, Any]]:
    key = settings.env_str("TAVILY_API_KEY")
    if not key:
        return None
    try:
        r = await net.request(c, "POST", f"https://api.tavily.com/{path}", json=payload,
                              headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        log.warning("tavily unreachable", extra={"path": path, "error": type(exc).__name__})
        return None
    if r.status_code != 200:
        log.warning("tavily error", extra={"path": path, "status": r.status_code})
        return None
    return r.json()


async def _page_text(c: httpx.AsyncClient, url: str) -> Optional[str]:
    data = await _tavily(c, "extract", {"urls": [url]})
    for result in (data or {}).get("results") or []:
        if result.get("raw_content"):
            return result["raw_content"].strip()
    try:
        r = await net.request(c, "GET", url, retries=1)
    except httpx.HTTPError:
        return None
    if r.status_code == 200 and "html" in r.headers.get("content-type", ""):
        text = html_to_text(r.text)
        return text if len(text) >= 200 else None
    return None


async def _fetch_page(c: httpx.AsyncClient, url: str) -> PostingRaw:
    text = await _page_text(c, url)
    if not text:
        raise ColdProofError("role", "POSTING_NOT_FOUND",
                             "Couldn't read that page. Paste the job text, or send a Greenhouse, Lever or Ashby link.")
    return _posting("page", url, None, None, text, None)


# ---------- "Role at Company" ----------
_ABBREV = {"sr": "senior", "jr": "junior", "eng": "engineer", "engr": "engineer", "mgr": "manager",
           "swe": "software engineer", "sde": "software engineer", "ml": "machine learning"}
_STOP = {"at", "the", "and", "of", "a", "an", "for", "to", "in", "role", "position", "job"}


def _tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9+#]+", title.lower())
    expanded = " ".join(_ABBREV.get(w, w) for w in words).split()
    return {w for w in expanded if w not in _STOP}


def title_score(query: str, title: str) -> tuple[float, float]:
    """(share of query tokens found in title, Jaccard) - the second breaks ties toward closer titles."""
    q, t = _tokens(query), _tokens(title)
    if not q or not t:
        return 0.0, 0.0
    common = len(q & t)
    return common / len(q), common / len(q | t)


def parse_role_text(text: str) -> tuple[str, Optional[str]]:
    """'Backend Engineer at Acme' -> ('Backend Engineer', 'Acme')."""
    m = re.match(r"\s*(.+?)\s+(?:at|@)\s+(.+?)\s*$", text, re.IGNORECASE) or \
        re.match(r"\s*(.+?)\s*,\s*(.+?)\s*$", text)
    return (m.group(1).strip(), m.group(2).strip()) if m else (text.strip(), None)


def board_slugs(company: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", company.lower())
    return list(dict.fromkeys(s for s in ("".join(words), "-".join(words)) if s))


async def _board_jobs(c: httpx.AsyncClient, provider: Provider, slug: str) -> list[dict[str, Any]]:
    url = {"greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
           "lever": f"https://api.lever.co/v0/postings/{slug}",
           "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}"}[provider]
    params = {"mode": "json"} if provider == "lever" else None
    try:
        data = await _get_json(c, provider, url, params=params, retries=1)
    except ColdProofError:
        return []          # no board under this slug on this ATS: an expected miss, not an error
    jobs = data if isinstance(data, list) else data.get("jobs") or []
    return [j for j in jobs if isinstance(j, dict)]


def _job_title(provider: Provider, job: dict[str, Any]) -> str:
    return (job.get("text") if provider == "lever" else job.get("title")) or ""


async def _from_role_text(c: httpx.AsyncClient, role_text: str) -> PostingRaw:
    role, company = parse_role_text(role_text)
    if company:
        probes = [(p, s) for s in board_slugs(company) for p in ("greenhouse", "lever", "ashby")]
        boards = await asyncio.gather(*(_board_jobs(c, p, s) for p, s in probes))
        best: Optional[tuple[tuple[float, float], Provider, str, dict[str, Any]]] = None
        for (provider, slug), jobs in zip(probes, boards):
            for job in jobs:
                score = title_score(role, _job_title(provider, job))
                if score[0] >= MATCH_THRESHOLD and (best is None or score > best[0]):
                    best = (score, provider, slug, job)
        if best:
            _, provider, slug, job = best
            if provider == "greenhouse":
                return await _fetch_ats(c, AtsRef("greenhouse", slug, str(job["id"])), job.get("absolute_url"))
            if provider == "lever":
                return _lever_posting(job, slug, None)
            return _ashby_posting(job, slug, None)

        found = await _tavily(c, "search", {"query": f'"{role}" "{company}" careers', "max_results": 5})
        for result in (found or {}).get("results") or []:
            url = result.get("url") or ""
            if url and not _is_linkedin(url):
                text = await _page_text(c, url)
                if text:
                    return _posting("page", url, company, role, text, None)
    return _posting("text", None, company, role, role_text.strip(), None)


# ---------- entry point ----------
async def fetch_posting(url: Optional[str], role_text: Optional[str]) -> PostingRaw:
    """Read one job posting from a URL, or find it from "Role at Company"."""
    url = (url or "").strip() or None
    if url and _is_linkedin(url):
        raise ColdProofError("role", "POSTING_NOT_FOUND",
                             "ColdProof doesn't open LinkedIn. Send the company's own job link, or paste the job text.")
    async with net.client(ATS_TIMEOUT) as c:
        if url:
            ref = parse_ats_url(url)
            if ref:
                try:
                    return await _fetch_ats(c, ref, url)
                except ColdProofError as exc:
                    if not (ref.guessed and exc.code == "POSTING_CLOSED"):
                        raise
                    log.info("guessed greenhouse board missed; reading the page instead")
            return await _fetch_page(c, url)
        if role_text and role_text.strip():
            return await _from_role_text(c, role_text)
    raise ColdProofError("role", "POSTING_NOT_FOUND", "Send a job link, or a role like 'Backend Engineer at Acme'.")


def _main(argv: list[str]) -> int:
    if not argv:
        print('usage: python -m scout.ats <job url | "Role at Company">')
        return 2
    arg = " ".join(argv)
    is_url = arg.startswith("http") or ("/" in arg and " " not in arg)
    try:
        posting = asyncio.run(fetch_posting(arg if is_url else None, None if is_url else arg))
    except ColdProofError as exc:
        print(f"{exc.code}: {exc.user_message}")
        return 1
    print(f"source={posting.source} live={posting.live} company={posting.company_hint!r} "
          f"title={posting.role_title_hint!r}\nurl={posting.url}\nchars={len(posting.raw_text)}\n")
    print(posting.raw_text[:800])
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
