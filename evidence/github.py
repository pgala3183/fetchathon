"""GitHub REST access for the evidence ledger (owner: Naman).

Reads public repos with GITHUB_TOKEN: repo list, head sha, recursive tree, file contents. Every file the
ledger may cite is fetched here, at a pinned commit sha, so line numbers can never drift.
"""
from __future__ import annotations

import base64
import binascii
import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import quote

import httpx
from pydantic import BaseModel

import net
import settings
from contracts import ColdProofError

log = logging.getLogger("coldproof.github")

API = "https://api.github.com"
MAX_REPOS = 6
MAX_FILE_BYTES = 200_000
MAX_SOURCE_FILES = 5
CONCURRENCY = 6

DEP_FILES = ("requirements.txt", "pyproject.toml", "package.json", "go.mod", "Cargo.toml", "pom.xml")
README_NAMES = ("readme.md", "readme.rst", "readme.txt", "readme")
SOURCE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".rb", ".c", ".cc", ".cpp", ".h",
              ".hpp", ".cs", ".swift", ".scala", ".sql", ".sh", ".tf", ".php", ".ex", ".exs"}
CONFIG_NAMES = {"dockerfile", "docker-compose.yml", "docker-compose.yaml"}
SKIP_DIRS = {"node_modules", "vendor", "vendors", "third_party", "third-party", "dist", "build", "target",
             ".git", ".venv", "venv", "__pycache__", "site-packages", "bower_components", "migrations", "generated",
             ".next", "coverage", "static"}
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "pipfile.lock", "cargo.lock",
             "go.sum", "composer.lock", "gemfile.lock", "uv.lock"}


class Repo(BaseModel):
    full_name: str
    default_branch: str
    pushed_at: str = ""


class TreeEntry(BaseModel):
    path: str
    size: int = 0


class RepoSnapshot(BaseModel):
    repo: str
    sha: str
    files: dict[str, str]          # path -> text (README, deps and source files; everything the LLM may cite)
    dep_text: str                  # concatenated dependency files, lowercase-insensitive checks happen later


def _headers() -> dict[str, str]:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = settings.env_str("GITHUB_TOKEN")
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _reset_text(r: httpx.Response) -> str:
    try:
        when = datetime.fromtimestamp(int(r.headers["x-ratelimit-reset"]), tz=timezone.utc)
    except (KeyError, ValueError):
        return "in a few minutes"
    return when.astimezone(settings.user_timezone()).strftime("%I:%M %p %Z").lstrip("0")


async def _get(c: httpx.AsyncClient, path: str, *, params: Optional[dict[str, Any]] = None,
               allow_404: bool = False) -> Optional[Any]:
    try:
        r = await net.request(c, "GET", f"{API}{path}", params=params, headers=_headers())
    except (httpx.HTTPError, OSError) as exc:
        raise ColdProofError("evidence", "GITHUB_UNAVAILABLE",
                             "I couldn't reach GitHub. Try again in a minute.", retryable=True) from exc
    if r.status_code == 403 and r.headers.get("x-ratelimit-remaining") == "0" or r.status_code == 429:
        raise ColdProofError("evidence", "GITHUB_RATE_LIMIT",
                             f"GitHub's rate limit is used up; it resets at {_reset_text(r)}. "
                             "Your saved evidence is kept.", retryable=True)
    if r.status_code == 404:
        if allow_404:
            return None
        raise ColdProofError("evidence", "GITHUB_NOT_FOUND", "I couldn't find that on GitHub. Check the spelling.")
    if r.status_code == 409:      # empty repository
        return None
    if r.status_code != 200:
        raise ColdProofError("evidence", "GITHUB_UNAVAILABLE",
                             f"GitHub answered with an error ({r.status_code}). Try again shortly.", retryable=True)
    return r.json()


async def list_repos(c: httpx.AsyncClient, user: str) -> list[Repo]:
    """Owner repos by last push, forks and archived dropped, newest MAX_REPOS."""
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", user or ""):
        raise ColdProofError("evidence", "GITHUB_NOT_FOUND", f"'{user}' isn't a valid GitHub username.")
    data = await _get(c, f"/users/{quote(user)}/repos",
                      params={"type": "owner", "sort": "pushed", "per_page": 100}, allow_404=True)
    if data is None:
        raise ColdProofError("evidence", "GITHUB_NOT_FOUND",
                             f"I couldn't find GitHub user {user}. Check the spelling.")
    repos = [Repo(full_name=r["full_name"], default_branch=r.get("default_branch") or "main",
                  pushed_at=r.get("pushed_at") or "")
             for r in data if not r.get("fork") and not r.get("archived") and r.get("size", 1) != 0]
    repos.sort(key=lambda r: r.pushed_at, reverse=True)
    return repos[:MAX_REPOS]


async def get_head_sha(c: httpx.AsyncClient, repo: str, branch: str) -> Optional[str]:
    data = await _get(c, f"/repos/{repo}/commits/{quote(branch, safe='')}", allow_404=True)
    sha = (data or {}).get("sha")
    return sha if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) else None


async def get_tree(c: httpx.AsyncClient, repo: str, sha: str) -> list[TreeEntry]:
    data = await _get(c, f"/repos/{repo}/git/trees/{sha}", params={"recursive": "1"}, allow_404=True)
    return [TreeEntry(path=e["path"], size=e.get("size") or 0)
            for e in (data or {}).get("tree", []) if e.get("type") == "blob"]


async def get_file(c: httpx.AsyncClient, repo: str, sha: str, path: str) -> Optional[str]:
    """UTF-8 text of one file at `sha`, or None for missing, oversized or binary files."""
    data = await _get(c, f"/repos/{repo}/contents/{quote(path)}", params={"ref": sha}, allow_404=True)
    if not isinstance(data, dict) or data.get("encoding") != "base64" or (data.get("size") or 0) > MAX_FILE_BYTES:
        return None
    try:
        raw = base64.b64decode(data.get("content") or "")
        if b"\x00" in raw[:8000]:
            return None
        return raw.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None


# ---------- choosing files ----------
def _skippable(path: str) -> bool:
    parts = [p.lower() for p in path.split("/")]
    name = parts[-1]
    if any(p in SKIP_DIRS for p in parts[:-1]):
        return True
    return name in LOCKFILES or name.endswith((".min.js", ".min.css", ".map", ".lock", ".d.ts")) or ".min." in name


def _is_test(path: str) -> bool:
    p = path.lower()
    return any(x in p for x in ("/tests/", "/test/", "__tests__")) or p.startswith(("tests/", "test/")) \
        or p.rsplit("/", 1)[-1].startswith("test_") or ".test." in p or ".spec." in p


def pick_files(tree: list[TreeEntry]) -> tuple[Optional[str], list[str], list[str]]:
    """(readme path, dependency file paths, up to MAX_SOURCE_FILES largest source paths)."""
    readme = next((e.path for e in tree if e.path.lower() in README_NAMES and e.size <= MAX_FILE_BYTES), None)
    deps = [e.path for e in tree if e.path.count("/") <= 1 and e.path.split("/")[-1] in DEP_FILES
            and not _skippable(e.path) and e.size <= MAX_FILE_BYTES]
    source = [e for e in tree if not _skippable(e.path) and 0 < e.size <= MAX_FILE_BYTES
              and (("." + e.path.rsplit(".", 1)[-1].lower() if "." in e.path.split("/")[-1] else "") in SOURCE_EXT
                   or e.path.split("/")[-1].lower() in CONFIG_NAMES)]
    source.sort(key=lambda e: (_is_test(e.path), -e.size))      # real code first, tests only to fill the 5
    return readme, deps[:4], [e.path for e in source[:MAX_SOURCE_FILES]]


async def snapshot_repo(c: httpx.AsyncClient, repo: Repo) -> Optional[RepoSnapshot]:
    """Everything the ledger may cite for one repo, read at its current head sha."""
    sha = await get_head_sha(c, repo.full_name, repo.default_branch)
    if sha is None:
        return None
    tree = await get_tree(c, repo.full_name, sha)
    readme, deps, source = pick_files(tree)
    wanted = [p for p in [readme, *deps, *source] if p]
    texts = await _gather_files(c, repo.full_name, sha, wanted)
    files = {p: t for p, t in texts.items() if t is not None and t.strip()}
    if not files:
        return None
    dep_text = "\n".join(files[p] for p in deps if p in files)
    return RepoSnapshot(repo=repo.full_name, sha=sha, files=files, dep_text=dep_text)


async def _gather_files(c: httpx.AsyncClient, repo: str, sha: str, paths: list[str]) -> dict[str, Optional[str]]:
    import asyncio
    results = await asyncio.gather(*(get_file(c, repo, sha, p) for p in paths))
    return dict(zip(paths, results))


async def user_display_name(c: httpx.AsyncClient, user: str) -> Optional[str]:
    data = await _get(c, f"/users/{quote(user)}", allow_404=True)
    name = (data or {}).get("name")
    return name.strip() if isinstance(name, str) and name.strip() else None
