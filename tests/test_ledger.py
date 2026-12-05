"""Evidence ledger: line verification, drops, dedupe, GitHub errors, resume skills."""
from __future__ import annotations

import base64
import json

import httpx
import pytest

import db
import llm
import net
from contracts import ColdProofError, LedgerResult
from evidence import github, ledger, skills

SHA = "a" * 40
DB_PY = "\n".join(["import asyncpg", "", "async def connect(dsn):", "    pool = await asyncpg.create_pool(dsn)",
                   "    return pool", "", "async def claim(pool):",
                   "    return await pool.fetchrow('SELECT * FROM jobs FOR UPDATE SKIP LOCKED')"] + ["# pad"] * 40)
APP_PY = "\n".join(["from fastapi import FastAPI", "app = FastAPI()", "", "@app.get('/health')", "def health():",
                    "    return {'ok': True}"])
REQS = "fastapi==0.110\nasyncpg==0.29\nredis==5.0\n"


def b64(s: str) -> dict:
    return {"encoding": "base64", "size": len(s), "content": base64.b64encode(s.encode()).decode()}


FILES = {"app/db.py": DB_PY, "app/main.py": APP_PY, "requirements.txt": REQS, "README.md": "# Queue\nUses Redis.\n"}


def github_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/users/ghost/repos":
        return httpx.Response(404, json={"message": "Not Found"})
    if path == "/users/empty/repos":
        return httpx.Response(200, json=[])
    if path == "/users/limited/repos":
        return httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1900000000"}, json={})
    if path == "/users/demo/repos":
        return httpx.Response(200, json=[
            {"full_name": "demo/queue", "default_branch": "main", "pushed_at": "2026-12-01T00:00:00Z", "size": 10},
            {"full_name": "demo/forked", "default_branch": "main", "pushed_at": "2026-12-02T00:00:00Z", "fork": True, "size": 5},
            {"full_name": "demo/old", "default_branch": "main", "pushed_at": "2020-01-01T00:00:00Z", "archived": True, "size": 5},
        ])
    if path == "/repos/demo/queue/commits/main":
        return httpx.Response(200, json={"sha": SHA})
    if path == f"/repos/demo/queue/git/trees/{SHA}":
        tree = [{"path": p, "type": "blob", "size": len(t)} for p, t in FILES.items()]
        tree += [{"path": "node_modules/x/index.js", "type": "blob", "size": 999},
                 {"path": "package-lock.json", "type": "blob", "size": 999},
                 {"path": "app/big.py", "type": "blob", "size": 900_000}]
        return httpx.Response(200, json={"tree": tree})
    if path.startswith("/repos/demo/queue/contents/"):
        rel = path.removeprefix("/repos/demo/queue/contents/")
        assert request.url.params["ref"] == SHA
        return httpx.Response(200, json=b64(FILES[rel])) if rel in FILES else httpx.Response(404, json={})
    return httpx.Response(500, json={"path": path})


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_MODEL_FAST", "m")
    monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(github_handler))
    monkeypatch.setattr(net, "BACKOFF", (0.0, 0.0))
    yield
    monkeypatch.setattr(llm, "TRANSPORT", None)


def fake_llm(monkeypatch, evidence_items, resume_skills=None):
    async def transport(system, user, model, temperature, max_tokens):
        if "technical skills this resume" in system:
            return json.dumps({"skills": resume_skills or []}), 1, 1
        return json.dumps({"items": evidence_items}), 1, 1
    monkeypatch.setattr(llm, "TRANSPORT", transport)


GOOD = [
    {"skill": "postgres", "path": "app/db.py", "line_start": 3, "line_end": 5, "why": "pool"},
    {"skill": "fastapi", "path": "app/main.py", "line_start": 1, "line_end": 2, "why": "app"},
    {"skill": "python", "path": "app/db.py", "line_start": 7, "line_end": 8, "why": "async"},
]


async def test_builds_verified_pinned_items(monkeypatch):
    fake_llm(monkeypatch, GOOD)
    result = await ledger.build_ledger("demo", "")
    assert [i.id for i in result.items] == ["ev_1", "ev_2", "ev_3"]
    pg = result.items[0]
    assert pg.skill == "postgresql" and pg.commit_sha == SHA
    assert pg.url == f"https://github.com/demo/queue/blob/{SHA}/app/db.py#L3-L5"
    assert pg.excerpt == "\n".join(DB_PY.splitlines()[2:5])
    assert result.repos_scanned == 1                     # fork and archived dropped
    assert db.load_ledger().items[0].id == "ev_1"        # persisted


async def test_out_of_range_and_missing_path_are_dropped(monkeypatch):
    bad = [{"skill": "python", "path": "app/db.py", "line_start": 500, "line_end": 510, "why": "x"},
           {"skill": "python", "path": "nope/missing.py", "line_start": 1, "line_end": 2, "why": "x"},
           {"skill": "python", "path": "app/db.py", "line_start": 5, "line_end": 3, "why": "x"},
           {"skill": "python", "path": "app/db.py", "line_start": 1, "line_end": 30, "why": "too long"},
           {"skill": "kubernetes", "path": "app/db.py", "line_start": 3, "line_end": 5, "why": "not there"},
           {"skill": "made-up-skill", "path": "app/db.py", "line_start": 3, "line_end": 5, "why": "x"},
           {"path": "app/db.py"}]
    fake_llm(monkeypatch, GOOD[:1] + bad)   # the repo cap (6) applies to what the model proposes
    result = await ledger.build_ledger("demo", "")
    assert [i.skill for i in result.items] == ["postgresql"]
    assert len([w for w in result.warnings if "dropped" in w]) == 5


async def test_all_dropped_is_no_evidence(monkeypatch):
    fake_llm(monkeypatch, [{"skill": "python", "path": "ghost.py", "line_start": 1, "line_end": 2, "why": "x"}])
    with pytest.raises(ColdProofError) as exc:
        await ledger.build_ledger("demo", "")
    assert exc.value.code == "NO_EVIDENCE"


async def test_empty_account_is_no_evidence(monkeypatch):
    fake_llm(monkeypatch, [])
    with pytest.raises(ColdProofError) as exc:
        await ledger.build_ledger("empty", "")
    assert exc.value.code == "NO_EVIDENCE" and "empty" in exc.value.user_message


async def test_unknown_user(monkeypatch):
    fake_llm(monkeypatch, [])
    with pytest.raises(ColdProofError) as exc:
        await ledger.build_ledger("ghost", "")
    assert exc.value.code == "GITHUB_NOT_FOUND" and "ghost" in exc.value.user_message


async def test_rate_limit_mentions_reset(monkeypatch):
    fake_llm(monkeypatch, [])
    with pytest.raises(ColdProofError) as exc:
        await ledger.build_ledger("limited", "")
    assert exc.value.code == "GITHUB_RATE_LIMIT" and "resets at" in exc.value.user_message and exc.value.retryable


async def test_dependency_file_supports_import_less_lines(monkeypatch):
    # `pool.fetchrow(...)` alone says nothing about asyncpg, but the file imports it and requirements pins it
    fake_llm(monkeypatch, [{"skill": "postgresql", "path": "app/db.py", "line_start": 7, "line_end": 8, "why": "q"}])
    result = await ledger.build_ledger("demo", "")
    assert result.items[0].skill == "postgresql"


async def test_dedupe_two_per_skill(monkeypatch):
    items = [{"skill": "python", "path": "app/db.py", "line_start": n, "line_end": n + 1, "why": "x"}
             for n in (3, 5, 7, 8)]
    fake_llm(monkeypatch, items)
    result = await ledger.build_ledger("demo", "")
    assert len(result.items) == 2 and {i.skill for i in result.items} == {"python"}


async def test_unproven_resume_skills(monkeypatch):
    fake_llm(monkeypatch, GOOD, resume_skills=["python", "kubernetes", "Postgres", "haskell"])
    resume = "Skills: Python, Kubernetes, Postgres"
    result = await ledger.build_ledger("demo", resume)
    assert result.unproven_resume_skills == ["kubernetes"]        # haskell is not on the resume; python/pg are proven


async def test_ledger_loads_as_contract_model(monkeypatch):
    fake_llm(monkeypatch, GOOD)
    result = await ledger.build_ledger("demo", "")
    LedgerResult.model_validate(json.loads(result.model_dump_json()))


def test_file_selection_skips_vendored_lockfiles_and_big_files():
    tree = [github.TreeEntry(path=p, size=s) for p, s in [
        ("README.md", 10), ("requirements.txt", 5), ("node_modules/a.js", 5), ("package-lock.json", 5),
        ("a.min.js", 5), ("app/big.py", 900_000), ("app/a.py", 100), ("app/b.py", 300), ("c.ts", 200)]]
    readme, deps, source = github.pick_files(tree)
    assert readme == "README.md" and deps == ["requirements.txt"] and source == ["app/b.py", "c.ts", "app/a.py"]


def test_skill_vocabulary():
    assert skills.canonical("Postgres") == "postgresql" and skills.canonical("k8s") == "kubernetes"
    assert skills.mentions("postgresql", "import psycopg2") and not skills.mentions("go", "let's go home", strict=True)
    assert skills.mentions("kubernetes", "runs on K8s", strict=True)


async def test_readme_lines_never_prove_a_skill(monkeypatch):
    fake_llm(monkeypatch, [{"skill": "redis", "path": "README.md", "line_start": 2, "line_end": 2, "why": "mentioned"}])
    with pytest.raises(ColdProofError) as exc:
        await ledger.build_ledger("demo", "")
    assert exc.value.code == "NO_EVIDENCE"


async def test_raw_tls_error_is_retried_then_reported_not_crashed(monkeypatch):
    import ssl
    calls = []

    def flaky(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            raise ssl.SSLError("bad record mac")          # not wrapped by httpx
        return github_handler(request)
    monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(flaky))
    fake_llm(monkeypatch, GOOD)
    result = await ledger.build_ledger("demo", "")
    assert len(result.items) == 3 and len(calls) > 1      # first call failed, retry worked

    def always(request):
        raise ssl.SSLError("bad record mac")
    monkeypatch.setattr(net, "TRANSPORT", httpx.MockTransport(always))
    with pytest.raises(ColdProofError) as exc:
        await ledger.build_ledger("demo", "")
    assert exc.value.code == "GITHUB_UNAVAILABLE" and exc.value.retryable
