"""Evidence robustness at the edges: empty accounts, tiny repos, many repos, junk files. Fake GitHub, fake LLM."""
from __future__ import annotations

import base64
import json
import re

import httpx
import pytest

import llm
import net
from contracts import ColdProofError
from evidence import ledger

PY5 = ["import asyncpg", "", "async def connect(dsn):", "    pool = await asyncpg.create_pool(dsn)", "    return pool"]
MAIN_PY = "\n".join(PY5)


def sha_for(repo: str) -> str:
    return (re.sub(r"[^0-9a-f]", "", repo.encode().hex()) * 40)[:40]


def b64(raw: bytes, size: int | None = None) -> dict:
    return {"encoding": "base64", "size": len(raw) if size is None else size,
            "content": base64.b64encode(raw).decode()}


class FakeGitHub:
    """users: {user: [repo-meta dicts]}; trees: {repo: [tree entries]}; contents: {repo: {path: bytes|dict}}."""

    def __init__(self, users, trees=None, contents=None):
        self.users, self.trees, self.contents = users, trees or {}, contents or {}
        self.commit_repos: list[str] = []
        self.fetched: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        m = re.fullmatch(r"/users/([^/]+)/repos", path)
        if m:
            if m.group(1) not in self.users:
                return httpx.Response(404, json={})
            return httpx.Response(200, json=self.users[m.group(1)])
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/commits/[^/]+", path)
        if m:
            self.commit_repos.append(m.group(1))
            return httpx.Response(200, json={"sha": sha_for(m.group(1))})
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/git/trees/[0-9a-f]{40}", path)
        if m:
            return httpx.Response(200, json={"tree": self.trees.get(m.group(1), [])})
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)/contents/(.+)", path)
        if m:
            repo, rel = m.group(1), m.group(2)
            self.fetched.append((repo, rel))
            body = self.contents.get(repo, {}).get(rel)
            if body is None:
                return httpx.Response(404, json={})
            return httpx.Response(200, json=body if isinstance(body, dict) else b64(body))
        return httpx.Response(500, json={"path": path})


def repo_meta(full, pushed="2026-12-01T00:00:00Z", **kw):
    return {"full_name": full, "default_branch": "main", "pushed_at": pushed, "size": 10, **kw}


def simple_repo(gh_trees, gh_contents, full, files):
    gh_trees[full] = [{"path": p, "type": "blob", "size": len(t)} for p, t in files.items()]
    gh_contents[full] = {p: t.encode() for p, t in files.items()}


@pytest.fixture
def prompts(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_MODEL_FAST", "m")
    monkeypatch.setattr(net, "BACKOFF", (0.0, 0.0))
    seen: list[str] = []

    def install(proposer):
        async def transport(system, user, model, temperature, max_tokens):
            seen.append(user)
            return json.dumps({"items": proposer(user)}), 1, 1
        monkeypatch.setattr(llm, "TRANSPORT", transport)

    yield seen, install
    monkeypatch.setattr(llm, "TRANSPORT", None)
    monkeypatch.setattr(net, "TRANSPORT", None)


def serve(monkeypatch, gh):
    monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(gh))


def check_invariants(result, gh: FakeGitHub):
    assert result.items
    for n, it in enumerate(result.items, 1):
        assert it.id == f"ev_{n}"
        assert re.fullmatch(r"[0-9a-f]{40}", it.commit_sha)
        text = gh.contents[it.repo][it.path].decode()
        lines = text.splitlines()
        assert it.line_start >= 1 and it.line_end <= len(lines)
        assert it.line_end >= it.line_start
        assert it.line_end - it.line_start + 1 <= 20
        assert it.excerpt == "\n".join(lines[it.line_start - 1:it.line_end])
        assert it.url == f"https://github.com/{it.repo}/blob/{it.commit_sha}/{it.path}#L{it.line_start}-L{it.line_end}"


async def test_zero_repos_is_no_evidence(monkeypatch, prompts):
    _, install = prompts
    install(lambda u: [])
    serve(monkeypatch, FakeGitHub({"nobody": []}))
    with pytest.raises(ColdProofError) as exc:
        await ledger.build_ledger("nobody", persist=False)
    assert exc.value.code == "NO_EVIDENCE"


async def test_only_forks_and_archived_is_no_evidence(monkeypatch, prompts):
    _, install = prompts
    install(lambda u: [])
    serve(monkeypatch, FakeGitHub({"forky": [repo_meta("forky/a", fork=True), repo_meta("forky/b", archived=True),
                                              repo_meta("forky/c", fork=True, archived=True)]}))
    with pytest.raises(ColdProofError) as exc:
        await ledger.build_ledger("forky", persist=False)
    assert exc.value.code == "NO_EVIDENCE"


async def test_single_tiny_repo(monkeypatch, prompts):
    _, install = prompts
    install(lambda u: [{"skill": "python", "path": "main.py", "line_start": 3, "line_end": 5, "why": "x"}])
    trees, contents = {}, {}
    simple_repo(trees, contents, "tiny/app", {"main.py": MAIN_PY})
    gh = FakeGitHub({"tiny": [repo_meta("tiny/app")]}, trees, contents)
    serve(monkeypatch, gh)
    result = await ledger.build_ledger("tiny", persist=False)
    assert len(result.items) >= 1
    it = result.items[0]
    sha = sha_for("tiny/app")
    assert it.excerpt == "\n".join(PY5[2:5])
    assert it.url == f"https://github.com/tiny/app/blob/{sha}/main.py#L3-L5"
    assert result.repos_scanned == 1
    check_invariants(result, gh)


async def test_twelve_repos_only_six_newest_and_two_per_skill(monkeypatch, prompts):
    _, install = prompts

    def proposer(user):
        return [{"skill": "python", "path": "main.py", "line_start": 1, "line_end": 5, "why": "x"},
                {"skill": "postgresql", "path": "main.py", "line_start": 4, "line_end": 4, "why": "x"},
                {"skill": "python", "path": "main.py", "line_start": 3, "line_end": 5, "why": "x"}]

    install(proposer)
    metas, trees, contents = [], {}, {}
    for i in range(12):                      # r0 oldest ... r11 newest; API order deliberately scrambled
        full = f"big/r{i}"
        metas.append(repo_meta(full, pushed=f"2026-{i + 1:02d}-01T00:00:00Z"))
        simple_repo(trees, contents, full, {"main.py": MAIN_PY})
    metas = metas[6:] + metas[:6]
    gh = FakeGitHub({"big": metas}, trees, contents)
    serve(monkeypatch, gh)
    result = await ledger.build_ledger("big", persist=False)
    assert set(gh.commit_repos) == {f"big/r{i}" for i in range(6, 12)}
    assert result.repos_scanned == 6
    per_skill: dict[str, int] = {}
    for it in result.items:
        per_skill[it.skill] = per_skill.get(it.skill, 0) + 1
    assert per_skill and max(per_skill.values()) <= 2
    assert all(int(it.repo.removeprefix("big/r")) >= 6 for it in result.items)
    check_invariants(result, gh)


async def test_junk_files_never_reach_the_llm(monkeypatch, prompts):
    seen, install = prompts
    install(lambda u: [{"skill": "python", "path": "main.py", "line_start": 3, "line_end": 5, "why": "x"}])
    repo = "junk/app"
    tree = [
        {"path": "main.py", "type": "blob", "size": len(MAIN_PY)},
        {"path": "huge.py", "type": "blob", "size": 900_000},                 # too big per the tree
        {"path": "sneaky_big.py", "type": "blob", "size": 100},              # tree lies; contents say >200KB
        {"path": "blob.py", "type": "blob", "size": 100},                    # NUL bytes
        {"path": "node_modules/lib/index.js", "type": "blob", "size": 100},
        {"path": "package-lock.json", "type": "blob", "size": 100},
        {"path": "yarn.lock", "type": "blob", "size": 100},
        {"path": "poetry.lock", "type": "blob", "size": 100},
    ]
    contents = {
        "main.py": MAIN_PY.encode(),
        "huge.py": b"HUGE_MARKER = 1\n" * 10,
        "sneaky_big.py": b64(b"SNEAKY_MARKER = 1\n" * 10, size=300_000),
        "blob.py": b"BINARY_MARKER = 1\n\x00\x01\x02\n",
        "node_modules/lib/index.js": b"NODEMOD_MARKER = 1\n",
        "package-lock.json": b'{"LOCK_MARKER": 1}',
        "yarn.lock": b"LOCK_MARKER2\n",
        "poetry.lock": b"LOCK_MARKER3\n",
    }
    gh = FakeGitHub({"junk": [repo_meta(repo)]}, {repo: tree}, {repo: contents})
    serve(monkeypatch, gh)
    result = await ledger.build_ledger("junk", persist=False)
    prompt = "\n".join(seen)
    for marker in ("HUGE_MARKER", "SNEAKY_MARKER", "BINARY_MARKER", "NODEMOD_MARKER", "LOCK_MARKER"):
        assert marker not in prompt
    for name in ("huge.py", "sneaky_big.py", "blob.py", "node_modules", "package-lock.json", "yarn.lock", "poetry.lock"):
        assert f"=== {name}" not in prompt and f"=== node_modules" not in prompt
    assert "=== main.py ===" in prompt
    fetched = {p for _, p in gh.fetched}
    assert "node_modules/lib/index.js" not in fetched and "package-lock.json" not in fetched
    assert "huge.py" not in fetched
    check_invariants(result, FakeGitHub({}, contents={repo: {"main.py": MAIN_PY.encode()}}))
