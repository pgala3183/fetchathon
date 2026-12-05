"""Test doubles that implement the contract seams (shared file: add freely, edit others' fakes by asking).

Everything here is for tests only. Runtime code never imports this module.
"""
from __future__ import annotations

import base64
import time
from datetime import datetime, timezone
from email import message_from_bytes
from email.message import EmailMessage
from typing import Any, Callable, Optional

from contracts import (
    CheckedDraft,
    CheckResult,
    DraftRaw,
    DraftSentence,
    EvidenceItem,
    FoundAddress,
    LedgerResult,
    Person,
    ReplyClassification,
    ReplyEvent,
    ReplyLabel,
    Requirement,
    RoleInfo,
    Slot,
)
from finder import provenance


# ---------- model factories ----------
def make_role(company: str = "Acme", domain: str = "acme.com", **overrides: Any) -> RoleInfo:
    data: dict[str, Any] = dict(
        company=company,
        domain=domain,
        role_title="Backend Engineer",
        posting_url=f"https://boards.greenhouse.io/{company.lower()}/jobs/1001",
        source="greenhouse",
        live=True,
        requirements=[Requirement(text="Build services in Python and PostgreSQL",
                                  keywords=["python", "postgresql"])],
        team_news=None,
    )
    data.update(overrides)
    return RoleInfo(**data)


def make_person(full_name: str = "Priya Raman", variants: Optional[list[str]] = None, **overrides: Any) -> Person:
    data: dict[str, Any] = dict(
        full_name=full_name,
        title="Engineering Manager, Platform",
        source_url="https://acme.com/team",
        relevance_note="Leads the team that owns this role",
        name_variants=variants or [full_name],
        rank=1,
    )
    data.update(overrides)
    return Person(**data)


def make_checked_draft(subject: str = "Backend Engineer role at Acme",
                       body: str = "Hi Priya, I built a Postgres-backed job queue. Open to a short chat?") -> CheckedDraft:
    return CheckedDraft(
        subject=subject,
        sentences=[DraftSentence(text=body, kind="ask")],
        body_markdown=body,
        body_plain=body,
        citations={},
        removed_claims=[],
        word_count=len(body.split()),
    )


def make_ledger() -> LedgerResult:
    return LedgerResult(
        github_user="demo-user",
        items=[EvidenceItem(
            id="ev_1", skill="postgresql", repo="demo-user/queue", path="queue/db.py",
            commit_sha="a" * 40, line_start=10, line_end=14,
            url="https://github.com/demo-user/queue/blob/" + "a" * 40 + "/queue/db.py#L10-L14",
            excerpt="conn.execute('SELECT ... FOR UPDATE SKIP LOCKED')",
        )],
        unproven_resume_skills=["kubernetes"],
        repos_scanned=3,
    )


# ---------- finder ----------
class FakeExtractor:
    """AddressExtractor double. Pages listed in `pages` are recorded in provenance when queried,
    exactly like the real extractor must do; addresses not on any recorded page are 'invented'."""

    def __init__(self, person_addresses: Optional[list[FoundAddress]] = None,
                 domain_addresses: Optional[list[FoundAddress]] = None,
                 pages: Optional[dict[str, str]] = None) -> None:
        self.person_addresses = person_addresses or []
        self.domain_addresses = domain_addresses or []
        self.pages = pages or {}
        self.calls: list[str] = []

    def _record(self) -> None:
        for url, text in self.pages.items():
            provenance.record_page(url, text)

    async def find_person_addresses(self, person: Person, role: RoleInfo) -> list[FoundAddress]:
        self.calls.append("person")
        self._record()
        return list(self.person_addresses)

    async def collect_domain_addresses(self, role: RoleInfo) -> list[FoundAddress]:
        self.calls.append("domain")
        self._record()
        return list(self.domain_addresses)


class FakeVerifier:
    """VerifyBackend double: fixed results per address, `default` otherwise; counts calls."""

    def __init__(self, results: Optional[dict[str, CheckResult]] = None, default: CheckResult = "unknown",
                 catch_all: Optional[bool] = None) -> None:
        self.results = {k.lower(): v for k, v in (results or {}).items()}
        self.default = default
        self.catch_all = catch_all
        self.checked: list[str] = []

    async def check(self, address: str) -> CheckResult:
        self.checked.append(address.lower())
        local = address.split("@", 1)[0]
        if local.startswith("zq8x7k2m"):          # catch-all probe from verify.catch_all_test
            if self.catch_all is None:
                return "unknown"
            return "catch_all" if self.catch_all else "invalid"
        return self.results.get(address.lower(), self.default)


# ---------- Google API doubles (googleapiclient call shape: resource().method(...).execute()) ----------
class _Req:
    def __init__(self, fn: Callable[[], Any]) -> None:
        self._fn = fn

    def execute(self) -> Any:
        return self._fn()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def gmail_message(msg_id: str, thread_id: str, from_addr: str, subject: str, body: str, *,
                  internal_ms: Optional[int] = None, labels: Optional[list[str]] = None,
                  mime: str = "text/plain", rfc_id: Optional[str] = None,
                  extra_headers: Optional[dict[str, str]] = None) -> dict[str, Any]:
    headers = {"From": from_addr, "Subject": subject, "Message-ID": rfc_id or f"<{msg_id}@mail.test>"}
    headers.update(extra_headers or {})
    return {
        "id": msg_id,
        "threadId": thread_id,
        "labelIds": labels or ["INBOX"],
        "internalDate": str(internal_ms or int(time.time() * 1000)),
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": k, "value": v} for k, v in headers.items()],
            "body": {"size": 0},
            "parts": [{"mimeType": mime, "headers": [], "body": {"data": _b64(body.encode())}}],
        },
    }


class FakeGmailService:
    def __init__(self, me: str = "me@example.test") -> None:
        self.me = me
        self.sent: list[dict[str, Any]] = []          # parsed outgoing messages
        self.thread_store: dict[str, list[dict[str, Any]]] = {}
        self.message_store: dict[str, dict[str, Any]] = {}
        self.send_error: Optional[BaseException] = None
        self.send_delay = 0.0
        self.empty_response = False
        self._n = 0

    def users(self) -> "_GmailUsers":
        return _GmailUsers(self)

    def _store(self, msg: dict[str, Any]) -> None:
        self.message_store[msg["id"]] = msg
        self.thread_store.setdefault(msg["threadId"], []).append(msg)

    def add_inbound(self, thread_id: str, from_addr: str, body: str, subject: str = "Re: hello", *,
                    msg_id: Optional[str] = None, **kw: Any) -> str:
        self._n += 1
        msg_id = msg_id or f"in{self._n:04d}"
        self._store(gmail_message(msg_id, thread_id, from_addr, subject, body, **kw))
        return msg_id

    def _send(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.send_delay:
            time.sleep(self.send_delay)
        if self.send_error is not None:
            raise self.send_error
        raw = base64.urlsafe_b64decode(body["raw"] + "=" * (-len(body["raw"]) % 4))
        parsed = message_from_bytes(raw)
        self._n += 1
        msg_id = f"out{self._n:04d}"
        thread_id = body.get("threadId") or f"thr{self._n:04d}"
        text = parsed.get_payload(decode=True) if not parsed.is_multipart() else b""
        self.sent.append({"to": parsed["To"], "subject": parsed["Subject"], "thread_id": body.get("threadId"),
                          "in_reply_to": parsed["In-Reply-To"], "references": parsed["References"],
                          "body": (text or b"").decode("utf-8", "replace")})
        self._store(gmail_message(msg_id, thread_id, self.me, parsed["Subject"] or "", "", labels=["SENT"]))
        if self.empty_response:
            return {}
        return {"id": msg_id, "threadId": thread_id, "labelIds": ["SENT"]}


class _GmailUsers:
    def __init__(self, svc: FakeGmailService) -> None:
        self.svc = svc

    def getProfile(self, userId: str) -> _Req:  # noqa: N802 (Google API name)
        return _Req(lambda: {"emailAddress": self.svc.me})

    def messages(self) -> "_GmailMessages":
        return _GmailMessages(self.svc)

    def threads(self) -> "_GmailThreads":
        return _GmailThreads(self.svc)


class _GmailMessages:
    def __init__(self, svc: FakeGmailService) -> None:
        self.svc = svc

    def send(self, userId: str, body: dict[str, Any]) -> _Req:  # noqa: N803
        return _Req(lambda: self.svc._send(body))

    def get(self, userId: str, id: str, format: str = "full", metadataHeaders: Any = None) -> _Req:  # noqa: A002,N803
        return _Req(lambda: self.svc.message_store[id])


class _GmailThreads:
    def __init__(self, svc: FakeGmailService) -> None:
        self.svc = svc

    def get(self, userId: str, id: str, format: str = "full") -> _Req:  # noqa: A002,N803
        return _Req(lambda: {"id": id, "messages": list(self.svc.thread_store.get(id, []))})


class FakeCalendarService:
    def __init__(self, busy: Optional[list[tuple[datetime, datetime]]] = None, fail_insert: bool = False) -> None:
        self.busy = busy or []
        self.fail_insert = fail_insert
        self.inserted: list[dict[str, Any]] = []
        self.queries: list[dict[str, Any]] = []

    def freebusy(self) -> "_FreeBusy":
        return _FreeBusy(self)

    def events(self) -> "_Events":
        return _Events(self)


class _FreeBusy:
    def __init__(self, svc: FakeCalendarService) -> None:
        self.svc = svc

    def query(self, body: dict[str, Any]) -> _Req:
        def run() -> dict[str, Any]:
            self.svc.queries.append(body)
            busy = [{"start": s.astimezone(timezone.utc).isoformat(), "end": e.astimezone(timezone.utc).isoformat()}
                    for s, e in self.svc.busy]
            return {"calendars": {"primary": {"busy": busy}}}
        return _Req(run)


class _Events:
    def __init__(self, svc: FakeCalendarService) -> None:
        self.svc = svc

    def insert(self, calendarId: str, body: dict[str, Any], sendUpdates: str = "none") -> _Req:  # noqa: N803
        def run() -> dict[str, Any]:
            if self.svc.fail_insert:
                return {}
            self.svc.inserted.append({"body": body, "sendUpdates": sendUpdates})
            return {"id": f"evt{len(self.svc.inserted):04d}", "status": "confirmed"}
        return _Req(run)


# ---------- reply brain (Naman's replies.classify / draft_response / draft_followup + checker.check) ----------
class FakeReplyBrain:
    """Keyword stand-in for the LLM reply layer. Tests only."""

    KEYWORDS: list[tuple[str, ReplyLabel]] = [
        ("unsubscribe", "stop"), ("stop emailing", "stop"), ("do not contact", "stop"),
        ("not hiring", "not_hiring"), ("out of office", "auto_reply"), ("resume", "wants_resume"),
        ("wrong person", "wrong_person"), ("chat", "wants_chat"), ("call", "wants_chat"),
    ]

    def __init__(self) -> None:
        self.classified: list[str] = []
        self.responses: list[tuple[str, ReplyLabel, list[Slot]]] = []
        self.followups: list[int] = []

    async def classify(self, reply: ReplyEvent) -> ReplyClassification:
        self.classified.append(reply.gmail_message_id)
        text = reply.body_text.lower()
        label: ReplyLabel = next((lab for kw, lab in self.KEYWORDS if kw in text), "wrong_person")
        return ReplyClassification(label=label, confidence=0.9, rationale=f"keyword match: {label}")

    async def draft_response(self, reply: ReplyEvent, label: ReplyLabel, slots: list[Slot]) -> DraftRaw:
        self.responses.append((reply.gmail_message_id, label, slots))
        return DraftRaw(subject=f"Re: {reply.subject}",
                        sentences=[DraftSentence(text="Thanks! Tuesday at 2pm works for me.", kind="ask")])

    async def draft_followup(self, target_id: int) -> DraftRaw:
        self.followups.append(target_id)
        return DraftRaw(subject="Following up", sentences=[DraftSentence(text="Just following up.", kind="ask")])

    def check(self, raw: DraftRaw, ledger: Optional[LedgerResult], role: RoleInfo) -> CheckedDraft:
        body = " ".join(s.text for s in raw.sentences)
        return CheckedDraft(subject=raw.subject, sentences=raw.sentences, body_markdown=body, body_plain=body,
                            citations={}, removed_claims=[], word_count=len(body.split()))


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


# ---------- DB seeding through the real state machine ----------
def seed_item(company: str = "Acme", domain: str = "acme.com", address: Optional[str] = None,
              person: Optional[Person] = None) -> tuple[int, int]:
    """A target walked new -> awaiting_review with a person, a stored address and an initial draft.
    Returns (target_id, item_no)."""
    import db
    from concierge import state
    from contracts import EmailResult

    role = make_role(company=company, domain=domain)
    target_id = state.create_target(role)
    for step in ("researched", "contact_found", "drafted", "awaiting_review"):
        state.transition(target_id, step)
    (contact_id,) = db.save_people(target_id, [person or make_person()])
    address = (address or f"priya.raman@{domain}").lower()
    db.record_provenance(address, "generated", None)   # as finder/guard would on the way out
    email_id = db.save_email(contact_id, EmailResult(
        address=address, origin="generated", source_url=None, format="first.last", format_support=3,
        check_result="valid", confidence="high", reason="mailbox check passed; format first.last (3 examples)"))
    item_no = db.save_draft(target_id, email_id, make_checked_draft(subject=f"Backend Engineer role at {company}"))
    return target_id, item_no
