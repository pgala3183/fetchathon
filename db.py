"""SQLite storage for ColdProof (owner: Pratham).

One process-wide connection (`check_same_thread=False`) guarded by one re-entrant lock: every read
and write goes through `transaction()`, `fetchone()` or `fetchall()`, so pipeline steps running in
`asyncio.to_thread` never interleave. Writes run inside `BEGIN IMMEDIATE`, which also protects against
a second process (e.g. scripts/chat_cli.py) on the same file.

Timestamps are UTC ISO-8601 strings with a fixed format, so they compare correctly as text.
Only `concierge/state.py` writes `targets.state`.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal, Optional

from pydantic import BaseModel

import settings
from contracts import (
    CheckedDraft,
    ColdProofError,
    DomainInfo,
    DraftKind,
    DraftSentence,
    EmailResult,
    EvidenceItem,
    LedgerResult,
    Person,
    RemovedClaim,
    Requirement,
    ReviewItem,
    RoleInfo,
    TargetState,
    TeamNews,
)

SCHEMA = """
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS profile (          -- ADDITION: single user per agent instance
  id INTEGER PRIMARY KEY CHECK (id = 1),
  github_user TEXT, resume_text TEXT,
  asi_sender TEXT,                            -- ASI:One sender address, for proactive messages (reply alerts)
  ledger_built_at TEXT,
  ledger_meta_json TEXT                       -- ADDITION: unproven skills, repos_scanned, warnings (LedgerResult round trip)
);
CREATE TABLE IF NOT EXISTS evidence (
  id TEXT PRIMARY KEY, skill TEXT, repo TEXT, path TEXT, commit_sha TEXT,
  line_start INT, line_end INT, url TEXT, excerpt TEXT
);
CREATE TABLE IF NOT EXISTS targets (
  id INTEGER PRIMARY KEY, company TEXT, domain TEXT, role_title TEXT,
  posting_url TEXT, requirements_json TEXT, team_news_json TEXT,
  source TEXT, live INT,                      -- ADDITION: RoleInfo.source / RoleInfo.live round trip
  state TEXT NOT NULL DEFAULT 'new', created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY, target_id INT REFERENCES targets(id), full_name TEXT, title TEXT,
  source_url TEXT, name_variants_json TEXT, relevance_note TEXT, rank INT, confirmed INT DEFAULT 0
);
CREATE TABLE IF NOT EXISTS emails (
  id INTEGER PRIMARY KEY, contact_id INT REFERENCES contacts(id), address TEXT,
  origin TEXT CHECK (origin IN ('found_on_page','generated')),
  source_url TEXT, format TEXT,
  format_support INT DEFAULT 0,               -- ADDITION: EmailResult.format_support round trip
  check_result TEXT CHECK (check_result IN ('valid','invalid','catch_all','unknown','not_checked')),
  confidence TEXT CHECK (confidence IN ('very_high','high','medium_high','medium','low')),
  reason TEXT, checked_at TEXT
);
CREATE TABLE IF NOT EXISTS domains (
  domain TEXT PRIMARY KEY, mx_host TEXT, format TEXT, format_support INT,
  is_catch_all INT, bounces INT DEFAULT 0, replies INT DEFAULT 0, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY, target_id INT REFERENCES targets(id), email_id INT REFERENCES emails(id),
  contact_id INT REFERENCES contacts(id),     -- ADDITION: the person, even when no address was found
  kind TEXT NOT NULL DEFAULT 'initial',       -- ADDITION: 'initial' | 'reply' | 'followup'
  in_reply_to TEXT,                           -- ADDITION: gmail_message_id being answered
  subject TEXT, body TEXT, body_markdown TEXT, citations_json TEXT, removed_claims_json TEXT,
  sentences_json TEXT, word_count INT,        -- ADDITION: CheckedDraft round trip
  approved INT DEFAULT 0, approved_at TEXT, skipped INT DEFAULT 0, superseded INT DEFAULT 0,
  meta_json TEXT                              -- ADDITION: e.g. proposed slots for a wants_chat reply
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, draft_id INT REFERENCES drafts(id),
  gmail_message_id TEXT UNIQUE, thread_id TEXT,
  send_status TEXT,                           -- ADDITION: 'sending' | 'sent' | 'failed' | 'bounced' (idempotency + honest states)
  direction TEXT CHECK (direction IN ('out','in')),
  classification TEXT, recipient TEXT, body_text TEXT, sent_at TEXT
);
CREATE TABLE IF NOT EXISTS address_provenance ( -- ADDITION: lets the guard re-check an address at send time
  address TEXT, origin TEXT, source_url TEXT, ts TEXT, PRIMARY KEY (address, origin, source_url)
);
CREATE TABLE IF NOT EXISTS calendar_events (  -- ADDITION: proof for "chat booked"
  id INTEGER PRIMARY KEY, target_id INT, draft_id INT, google_event_id TEXT UNIQUE, start TEXT, end TEXT, ts TEXT
);
CREATE TABLE IF NOT EXISTS audit (ts TEXT, actor TEXT, action TEXT, detail_json TEXT);
CREATE TABLE IF NOT EXISTS suppressions (     -- ADDITION: stop rule, forever
  address TEXT PRIMARY KEY, domain TEXT, reason TEXT, ts TEXT
);

CREATE INDEX IF NOT EXISTS idx_targets_domain ON targets(domain);
CREATE INDEX IF NOT EXISTS idx_drafts_target ON drafts(target_id);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id);
CREATE INDEX IF NOT EXISTS idx_suppressions_domain ON suppressions(domain);
-- At most one outbound message row per draft: the database itself refuses a second send attempt row.
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_out_draft ON messages(draft_id) WHERE direction = 'out';
-- At most one calendar event per approved reply draft.
CREATE UNIQUE INDEX IF NOT EXISTS idx_calendar_draft ON calendar_events(draft_id) WHERE draft_id IS NOT NULL;
"""

_lock = threading.RLock()
_local = threading.local()
_conn: Optional[sqlite3.Connection] = None
_conn_path: Optional[str] = None


# ---------- time ----------
def utcnow() -> datetime:
    """Single clock for the backend; tests monkeypatch `db.utcnow`."""
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("naive datetime; ColdProof stores timezone-aware UTC only")
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def now_iso() -> str:
    return iso(utcnow())


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value) if value else None


# ---------- connection ----------
def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open a configured connection (WAL, foreign keys, Row factory) and make sure the schema exists."""
    target = str(path if path is not None else settings.db_path())
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, check_same_thread=False, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    if target != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def get_conn() -> sqlite3.Connection:
    """The shared connection for the current COLDPROOF_DB (re-opened if the setting changes)."""
    global _conn, _conn_path
    path = str(settings.db_path())
    with _lock:
        if _conn is None or _conn_path != path:
            if _conn is not None:
                _conn.close()
            _conn, _conn_path = connect(path), path
        return _conn


def reset() -> None:
    """Close the shared connection (tests, or before swapping the DB file)."""
    global _conn, _conn_path
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn, _conn_path = None, None


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """`BEGIN IMMEDIATE` ... `COMMIT`, rolled back on any exception. Re-entrant within one thread."""
    conn = get_conn()
    with _lock:
        depth = getattr(_local, "depth", 0)
        if depth:
            _local.depth = depth + 1
            try:
                yield conn
            finally:
                _local.depth = depth
            return
        conn.execute("BEGIN IMMEDIATE")
        _local.depth = 1
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
        finally:
            _local.depth = 0


def fetchone(sql: str, params: tuple | dict = ()) -> Optional[sqlite3.Row]:
    with _lock:
        return get_conn().execute(sql, params).fetchone()


def fetchall(sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
    with _lock:
        return get_conn().execute(sql, params).fetchall()


def _dump(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, BaseModel):
        return value.model_dump_json()
    return json.dumps(value, default=_json_default)


def _json_default(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def _load(value: Optional[str], default: Any = None) -> Any:
    return json.loads(value) if value else default


def _domain_of(address: str) -> str:
    return address.rsplit("@", 1)[-1].lower()


# ---------- audit ----------
def audit(actor: str, action: str, detail: Optional[dict[str, Any]] = None) -> None:
    with transaction() as conn:
        conn.execute(
            "INSERT INTO audit (ts, actor, action, detail_json) VALUES (?, ?, ?, ?)",
            (now_iso(), actor, action, _dump(detail or {})),
        )


# ---------- profile + ledger ----------
class Profile(BaseModel):
    github_user: Optional[str] = None
    resume_text: Optional[str] = None
    asi_sender: Optional[str] = None
    ledger_built_at: Optional[datetime] = None


def save_profile(
    *, github_user: Optional[str] = None, resume_text: Optional[str] = None, asi_sender: Optional[str] = None
) -> None:
    """Upsert the single profile row; only the fields passed (not None) are changed."""
    updates = {k: v for k, v in
               {"github_user": github_user, "resume_text": resume_text, "asi_sender": asi_sender}.items()
               if v is not None}
    with transaction() as conn:
        conn.execute("INSERT INTO profile (id) VALUES (1) ON CONFLICT(id) DO NOTHING")
        if updates:
            cols = ", ".join(f"{k} = :{k}" for k in updates)
            conn.execute(f"UPDATE profile SET {cols} WHERE id = 1", updates)


def get_profile() -> Optional[Profile]:
    row = fetchone("SELECT github_user, resume_text, asi_sender, ledger_built_at FROM profile WHERE id = 1")
    if row is None:
        return None
    return Profile(github_user=row["github_user"], resume_text=row["resume_text"],
                   asi_sender=row["asi_sender"], ledger_built_at=parse_iso(row["ledger_built_at"]))


def save_ledger(ledger: LedgerResult) -> None:
    """Replace the evidence table with this ledger (one ledger per agent instance)."""
    meta = {"unproven_resume_skills": ledger.unproven_resume_skills,
            "repos_scanned": ledger.repos_scanned, "warnings": ledger.warnings}
    with transaction() as conn:
        conn.execute("DELETE FROM evidence")
        conn.executemany(
            "INSERT INTO evidence (id, skill, repo, path, commit_sha, line_start, line_end, url, excerpt)"
            " VALUES (:id, :skill, :repo, :path, :commit_sha, :line_start, :line_end, :url, :excerpt)",
            [item.model_dump() for item in ledger.items],
        )
        conn.execute("INSERT INTO profile (id) VALUES (1) ON CONFLICT(id) DO NOTHING")
        conn.execute(
            "UPDATE profile SET github_user = ?, ledger_built_at = ?, ledger_meta_json = ? WHERE id = 1",
            (ledger.github_user, now_iso(), _dump(meta)),
        )


def load_ledger() -> Optional[LedgerResult]:
    profile = fetchone("SELECT github_user, ledger_meta_json FROM profile WHERE id = 1")
    if profile is None or profile["ledger_meta_json"] is None:
        return None
    meta = _load(profile["ledger_meta_json"], {})
    rows = fetchall("SELECT * FROM evidence ORDER BY rowid")
    return LedgerResult(
        github_user=profile["github_user"] or "",
        items=[EvidenceItem(**dict(r)) for r in rows],
        unproven_resume_skills=meta.get("unproven_resume_skills", []),
        repos_scanned=meta.get("repos_scanned", 0),
        warnings=meta.get("warnings", []),
    )


# ---------- targets (state column is written only by concierge/state.py) ----------
def insert_target(role: RoleInfo) -> int:
    """Insert a target in state `new`. Call through `concierge.state.create_target`."""
    now = now_iso()
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO targets (company, domain, role_title, posting_url, requirements_json, team_news_json,"
            " source, live, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)",
            (role.company, role.domain.lower(), role.role_title, role.posting_url,
             _dump([r.model_dump() for r in role.requirements]),
             role.team_news.model_dump_json() if role.team_news else None,
             role.source, None if role.live is None else int(role.live), now, now),
        )
        return cur.lastrowid


def find_target_by_url(url: str) -> Optional[int]:
    row = fetchone("SELECT id FROM targets WHERE posting_url = ? ORDER BY id DESC LIMIT 1", (url,))
    return row["id"] if row else None


def _role_from_row(row: sqlite3.Row) -> RoleInfo:
    news = _load(row["team_news_json"])
    return RoleInfo(
        company=row["company"],
        domain=row["domain"],
        role_title=row["role_title"],
        posting_url=row["posting_url"],
        source=row["source"] or "text",
        live=None if row["live"] is None else bool(row["live"]),
        requirements=[Requirement(**r) for r in _load(row["requirements_json"], [])],
        team_news=TeamNews(**news) if news else None,
    )


def get_role(target_id: int) -> RoleInfo:
    row = fetchone("SELECT * FROM targets WHERE id = ?", (target_id,))
    if row is None:
        raise ColdProofError("card", "UNKNOWN_ITEM", f"There's no target {target_id}.")
    return _role_from_row(row)


def get_target_state(target_id: int) -> TargetState:
    row = fetchone("SELECT state FROM targets WHERE id = ?", (target_id,))
    if row is None:
        raise ColdProofError("card", "UNKNOWN_ITEM", f"There's no target {target_id}.")
    return row["state"]


# ---------- people + emails ----------
def save_people(target_id: int, people: list[Person]) -> list[int]:
    """Insert the ranked people for a target; returns their contact ids in the same order."""
    ids: list[int] = []
    with transaction() as conn:
        for p in people:
            cur = conn.execute(
                "INSERT INTO contacts (target_id, full_name, title, source_url, name_variants_json,"
                " relevance_note, rank, confirmed) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (target_id, p.full_name, p.title, p.source_url, _dump(p.name_variants),
                 p.relevance_note, p.rank, int(p.confirmed)),
            )
            ids.append(cur.lastrowid)
    return ids


def _person_from_row(row: sqlite3.Row) -> Person:
    return Person(full_name=row["full_name"], title=row["title"] or "", source_url=row["source_url"] or "",
                  relevance_note=row["relevance_note"] or "",
                  name_variants=_load(row["name_variants_json"], [row["full_name"]]),
                  rank=row["rank"] or 1, confirmed=bool(row["confirmed"]))


def get_person(contact_id: int) -> Person:
    row = fetchone("SELECT * FROM contacts WHERE id = ?", (contact_id,))
    if row is None:
        raise ColdProofError("card", "UNKNOWN_ITEM", f"There's no contact {contact_id}.")
    return _person_from_row(row)


def save_email(contact_id: int, result: EmailResult) -> int:
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO emails (contact_id, address, origin, source_url, format, format_support,"
            " check_result, confidence, reason, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (contact_id, result.address.lower(), result.origin, result.source_url, result.format,
             result.format_support, result.check_result, result.confidence, result.reason, now_iso()),
        )
        return cur.lastrowid


def _email_from_row(row: sqlite3.Row) -> EmailResult:
    return EmailResult(address=row["address"], origin=row["origin"], source_url=row["source_url"],
                       format=row["format"], format_support=row["format_support"] or 0,
                       check_result=row["check_result"], confidence=row["confidence"], reason=row["reason"] or "")


def get_email(email_id: int) -> Optional[EmailResult]:
    row = fetchone("SELECT * FROM emails WHERE id = ?", (email_id,))
    return _email_from_row(row) if row else None


# ---------- drafts ----------
def save_draft(
    target_id: int,
    email_id: Optional[int],
    draft: CheckedDraft,
    kind: DraftKind = "initial",
    in_reply_to: Optional[str] = None,
    meta: Optional[dict[str, Any]] = None,
    *,
    contact_id: Optional[int] = None,
    warnings: Optional[list[str]] = None,
    recruiting_fallback: Optional[EmailResult] = None,
) -> int:
    """Store a checked draft; the returned id is the item number the user types in `approve N`.

    `contact_id` defaults to the email's contact, else (reply/follow-up) the contact of the target's
    initial draft. `warnings` and `recruiting_fallback` are kept in `meta_json` so `get_review_item`
    can rebuild the full ReviewItem.
    """
    stored_meta = dict(meta or {})
    if warnings:
        stored_meta["warnings"] = warnings
    if recruiting_fallback is not None:
        stored_meta["recruiting_fallback"] = recruiting_fallback.model_dump(mode="json")
    with transaction() as conn:
        if contact_id is None and email_id is not None:
            row = conn.execute("SELECT contact_id FROM emails WHERE id = ?", (email_id,)).fetchone()
            contact_id = row["contact_id"] if row else None
        if contact_id is None:
            row = conn.execute(
                "SELECT contact_id FROM drafts WHERE target_id = ? AND kind = 'initial'"
                " AND contact_id IS NOT NULL ORDER BY id DESC LIMIT 1", (target_id,)).fetchone()
            contact_id = row["contact_id"] if row else None
        cur = conn.execute(
            "INSERT INTO drafts (target_id, email_id, contact_id, kind, in_reply_to, subject, body,"
            " body_markdown, citations_json, removed_claims_json, sentences_json, word_count, meta_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (target_id, email_id, contact_id, kind, in_reply_to, draft.subject, draft.body_plain,
             draft.body_markdown, _dump(draft.citations),
             _dump([c.model_dump() for c in draft.removed_claims]),
             _dump([s.model_dump() for s in draft.sentences]), draft.word_count,
             _dump(stored_meta) if stored_meta else None),
        )
        return cur.lastrowid


def get_draft_meta(item_no: int) -> dict[str, Any]:
    row = fetchone("SELECT meta_json FROM drafts WHERE id = ?", (item_no,))
    return _load(row["meta_json"], {}) if row else {}


def _draft_from_row(row: sqlite3.Row) -> CheckedDraft:
    return CheckedDraft(
        subject=row["subject"] or "",
        sentences=[DraftSentence(**s) for s in _load(row["sentences_json"], [])],
        body_markdown=row["body_markdown"] or "",
        body_plain=row["body"] or "",
        citations=_load(row["citations_json"], {}),
        removed_claims=[RemovedClaim(**c) for c in _load(row["removed_claims_json"], [])],
        word_count=row["word_count"] or 0,
    )


def get_checked_draft(item_no: int) -> CheckedDraft:
    row = fetchone("SELECT * FROM drafts WHERE id = ?", (item_no,))
    if row is None:
        raise unknown_item(item_no)
    return _draft_from_row(row)


def unknown_item(item_no: int) -> ColdProofError:
    return ColdProofError("card", "UNKNOWN_ITEM", f"There's no item {item_no}. Type status to see your items.")


def get_review_item(item_no: int) -> ReviewItem:
    """Rebuild the ReviewItem for a draft (`item_no == drafts.id`); raises UNKNOWN_ITEM if missing."""
    d = fetchone("SELECT * FROM drafts WHERE id = ?", (item_no,))
    if d is None:
        raise unknown_item(item_no)
    t = fetchone("SELECT * FROM targets WHERE id = ?", (d["target_id"],))
    if t is None or d["contact_id"] is None:
        raise unknown_item(item_no)
    meta = _load(d["meta_json"], {})
    fallback = meta.get("recruiting_fallback")
    return ReviewItem(
        item_no=d["id"],
        target_id=t["id"],
        state=t["state"],
        role=_role_from_row(t),
        person=get_person(d["contact_id"]),
        email=get_email(d["email_id"]) if d["email_id"] is not None else None,
        recruiting_fallback=EmailResult(**fallback) if fallback else None,
        draft=_draft_from_row(d),
        warnings=meta.get("warnings", []),
    )


def supersede_draft(item_no: int) -> None:
    """Mark a draft as replaced (after `edit N`); it can no longer be approved."""
    with transaction() as conn:
        cur = conn.execute("UPDATE drafts SET superseded = 1 WHERE id = ?", (item_no,))
        if cur.rowcount == 0:
            raise unknown_item(item_no)


# ---------- domains ----------
def get_domain(domain: str) -> Optional[DomainInfo]:
    row = fetchone("SELECT * FROM domains WHERE domain = ?", (domain.lower(),))
    if row is None:
        return None
    return DomainInfo(domain=row["domain"], mx_host=row["mx_host"], format=row["format"],
                      format_support=row["format_support"] or 0,
                      is_catch_all=None if row["is_catch_all"] is None else bool(row["is_catch_all"]))


def save_domain(info: DomainInfo) -> None:
    """Upsert what we learned about a domain; bounce/reply counters are kept."""
    with transaction() as conn:
        conn.execute(
            "INSERT INTO domains (domain, mx_host, format, format_support, is_catch_all, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(domain) DO UPDATE SET mx_host = excluded.mx_host,"
            " format = excluded.format, format_support = excluded.format_support,"
            " is_catch_all = excluded.is_catch_all, updated_at = excluded.updated_at",
            (info.domain.lower(), info.mx_host, info.format, info.format_support,
             None if info.is_catch_all is None else int(info.is_catch_all), now_iso()),
        )


def bump_domain(domain: str, field: Literal["bounces", "replies"]) -> None:
    if field not in ("bounces", "replies"):
        raise ValueError(field)
    with transaction() as conn:
        conn.execute("INSERT INTO domains (domain, updated_at) VALUES (?, ?) ON CONFLICT(domain) DO NOTHING",
                     (domain.lower(), now_iso()))
        conn.execute(f"UPDATE domains SET {field} = COALESCE({field}, 0) + 1, updated_at = ? WHERE domain = ?",
                     (now_iso(), domain.lower()))


# ---------- suppressions ----------
def add_suppression(address: str, domain: Optional[str], reason: str) -> None:
    address = address.lower()
    with transaction() as conn:
        conn.execute("INSERT INTO suppressions (address, domain, reason, ts) VALUES (?, ?, ?, ?)"
                     " ON CONFLICT(address) DO NOTHING",
                     (address, (domain or _domain_of(address)).lower(), reason, now_iso()))


def is_suppressed(address: Optional[str] = None, domain: Optional[str] = None) -> bool:
    """True if this address, its domain, or the given domain is on the stop list."""
    address = address.lower() if address else None
    domains = {d.lower() for d in (domain, _domain_of(address) if address else None) if d}
    if not address and not domains:
        return False
    marks = ",".join("?" * len(domains)) or "NULL"
    row = fetchone(f"SELECT 1 FROM suppressions WHERE address = ? OR domain IN ({marks}) LIMIT 1",
                   (address, *domains))
    return row is not None


# ---------- address provenance (used by finder/guard.py) ----------
def record_provenance(address: str, origin: str, source_url: Optional[str]) -> None:
    with transaction() as conn:
        conn.execute("INSERT INTO address_provenance (address, origin, source_url, ts) VALUES (?, ?, ?, ?)"
                     " ON CONFLICT DO NOTHING", (address.lower(), origin, source_url or "", now_iso()))


def has_provenance(address: str) -> bool:
    return fetchone("SELECT 1 FROM address_provenance WHERE address = ? LIMIT 1", (address.lower(),)) is not None
