# contracts.py (repo root = the coldproof/ project in BUILD_SPEC section 9)
# CONTRACT_VERSION 1.0. Shared by all three owners. Change only by the rule at the bottom.
from __future__ import annotations

from datetime import date, datetime
from typing import Awaitable, Callable, Literal, Optional, Protocol

from pydantic import BaseModel, Field

CONTRACT_VERSION = "1.0"

# ---------- enums ----------
TargetState = Literal[
    "new", "researched", "contact_found", "drafted", "awaiting_review",
    "approved", "sent", "replied", "chat_booked", "closed",
    "skipped", "stopped", "failed",            # "failed" is an addition to BUILD_SPEC (needed for honest recovery)
]
Confidence = Literal["very_high", "high", "medium_high", "medium", "low"]
CheckResult = Literal["valid", "invalid", "catch_all", "unknown", "not_checked"]
Origin = Literal["found_on_page", "generated"]
PostingSource = Literal["greenhouse", "lever", "ashby", "page", "text"]
ReplyLabel = Literal["wants_chat", "wants_resume", "wrong_person", "not_hiring", "stop", "auto_reply"]
DraftKind = Literal["initial", "reply", "followup"]
Stage = Literal["setup", "evidence", "role", "news", "people", "email", "draft", "card", "send", "reply"]

# ---------- evidence (owner: Naman) ----------
class EvidenceItem(BaseModel):
    id: str                       # "ev_12"; stable within one ledger build
    skill: str                    # lowercase canonical, e.g. "postgresql"
    repo: str                     # "owner/name"
    path: str
    commit_sha: str               # 40-char sha the excerpt was read at
    line_start: int
    line_end: int
    url: str                      # https://github.com/{repo}/blob/{sha}/{path}#L{start}-L{end}
    excerpt: str                  # verbatim lines, <= 20 lines

class LedgerResult(BaseModel):
    github_user: str
    items: list[EvidenceItem]
    unproven_resume_skills: list[str]   # on resume, no code proof -> never cited
    repos_scanned: int
    warnings: list[str] = []

# ---------- role (fetch: Pratham, understanding: Naman) ----------
class PostingRaw(BaseModel):          # produced by scout/ats.py (Pratham)
    source: PostingSource
    url: Optional[str]
    company_hint: Optional[str]
    role_title_hint: Optional[str]
    raw_text: str                     # plain text of the posting, HTML stripped
    live: Optional[bool]              # True = returned by the ATS API right now; None = unknown
    fetched_at: datetime

class Requirement(BaseModel):
    text: str
    keywords: list[str]               # lowercase terms the checker matches against evidence.skill

class TeamNews(BaseModel):
    title: str
    url: str                          # must be a URL returned by Tavily in this run
    published_at: Optional[date]
    summary: str

class RoleInfo(BaseModel):            # produced by scout/research.py (Naman)
    company: str
    domain: str                       # e.g. "acme.com", lowercase, no scheme
    role_title: str
    posting_url: Optional[str]
    source: PostingSource
    live: Optional[bool]
    requirements: list[Requirement] = Field(min_length=1, max_length=8)
    team_news: Optional[TeamNews]

# ---------- people (owner: Naman) ----------
class Person(BaseModel):
    full_name: str
    title: str
    source_url: str                   # search result URL it came from (never fetched if linkedin.com)
    relevance_note: str
    name_variants: list[str]          # ["Robert Lee", "Bob Lee", ...]; first item = full_name
    rank: int                         # 1..3
    confirmed: bool = False           # True only if the user pasted text naming this person

# ---------- email finder (orchestration + code: Pratham, LLM extraction: Naman) ----------
class FoundAddress(BaseModel):
    address: str                      # lowercase
    source_url: str                   # page whose raw text contains `address` verbatim
    person_name: Optional[str]        # who the LLM paired it with, if anyone
    is_shared_inbox: bool             # jobs@, careers@, press@, info@, hello@ ...

class AddressExtractor(Protocol):     # implemented by Naman in finder/extract.py
    async def find_person_addresses(self, person: Person, role: RoleInfo) -> list[FoundAddress]: ...
    async def collect_domain_addresses(self, role: RoleInfo) -> list[FoundAddress]: ...

class DomainInfo(BaseModel):
    domain: str
    mx_host: Optional[str]
    format: Optional[str]             # "first.last" | "firstlast" | "flast" | "first" | "first_last" | "firstl" | "last.first"
    format_support: int = 0
    is_catch_all: Optional[bool]      # None = not tested

class EmailResult(BaseModel):
    address: str
    origin: Origin
    source_url: Optional[str]         # required when origin == "found_on_page"
    format: Optional[str]
    format_support: int = 0
    check_result: CheckResult
    confidence: Confidence
    reason: str                       # built by code from the facts above, never by the LLM

class EmailFinderOutcome(BaseModel):
    person: Person
    best: Optional[EmailResult]
    alternatives: list[EmailResult] = []
    recruiting_fallback: Optional[EmailResult] = None   # published jobs@/recruiting@ when best < medium
    domain_info: DomainInfo

# ---------- drafting (owner: Naman) ----------
class DraftSentence(BaseModel):
    text: str
    kind: Literal["claim", "context", "ask"]
    evidence_ids: list[str] = []      # required non-empty for kind == "claim"
    source_url: Optional[str] = None  # for "context" sentences citing team news / posting

class DraftRaw(BaseModel):
    subject: str
    sentences: list[DraftSentence]

class RemovedClaim(BaseModel):
    text: str
    reason: str                       # e.g. "cites ev_999, which does not exist"

class CheckedDraft(BaseModel):
    subject: str
    sentences: list[DraftSentence]    # only the kept ones
    body_markdown: str                # rendered; every evidence id -> [n](github line url)
    body_plain: str                   # what Gmail sends (links written out)
    citations: dict[str, str]         # evidence id -> url
    removed_claims: list[RemovedClaim]
    word_count: int

# ---------- review + chat (render: Manav) ----------
class ReviewItem(BaseModel):
    item_no: int                      # == drafts.id; what the user types in "approve N"
    target_id: int
    state: TargetState
    role: RoleInfo
    person: Person
    email: Optional[EmailResult]
    recruiting_fallback: Optional[EmailResult] = None
    draft: CheckedDraft
    warnings: list[str] = []          # e.g. "Low confidence address", "Person not confirmed"

class ProgressEvent(BaseModel):
    stage: Stage
    status: Literal["started", "done", "warning", "failed"]
    text: str                         # one short human line, facts only

Emit = Callable[[ProgressEvent], Awaitable[None]]

class Intent(BaseModel):
    kind: Literal["setup", "new_target", "approve", "edit", "skip", "status", "help", "unknown"]
    item_no: Optional[int] = None
    note: Optional[str] = None        # edit instructions
    url: Optional[str] = None
    role_text: Optional[str] = None   # "Backend Engineer at Acme"
    github_user: Optional[str] = None
    resume_text: Optional[str] = None
    pasted_text: Optional[str] = None # user-pasted profile text (counts as a fetched page)

# ---------- execution (owner: Pratham) ----------
class ApprovalResult(BaseModel):
    ok: bool
    item_no: int
    state: TargetState
    message: str                      # user-facing reason when ok is False, e.g. daily limit

class SendResult(BaseModel):
    status: Literal["sent", "refused", "failed"]
    item_no: int
    gmail_message_id: Optional[str]   # REQUIRED when status == "sent"
    thread_id: Optional[str]
    recipient_actual: Optional[str]   # where it really went (DEMO_INBOX in demo mode)
    demo_redirected: bool = False
    error: Optional[str] = None

class ReplyEvent(BaseModel):
    gmail_message_id: str
    thread_id: str
    draft_id: int                     # the sent draft this reply belongs to (matched by thread_id)
    from_addr: str
    subject: str
    body_text: str
    received_at: datetime

class ReplyClassification(BaseModel):
    label: ReplyLabel
    confidence: float = Field(ge=0, le=1)
    rationale: str

class Slot(BaseModel):
    start: datetime                   # timezone-aware
    end: datetime

class StatusRow(BaseModel):           # produced by state.status_rows() (Pratham), rendered by Manav
    item_no: Optional[int]
    target_id: int
    company: str
    role_title: str
    person: Optional[str]
    confidence: Optional[Confidence]
    state: TargetState
    gmail_message_id: Optional[str]
    calendar_event_id: Optional[str]
    updated_at: datetime

class ReplyNotice(BaseModel):         # produced by mailroom.scheduler.tick() (Pratham), rendered by Manav
    kind: Literal["reply", "followup_due", "bounce"]
    target_id: int
    company: str
    from_addr: Optional[str]
    excerpt: str                      # first 300 chars of the real reply body (or bounce reason)
    classification: Optional[ReplyClassification]
    item_no: Optional[int]            # draft awaiting "approve N", None if nothing to send (e.g. stop)
    draft: Optional[CheckedDraft]
    slots: list[Slot] = []
    state: TargetState

class SendOutcome(BaseModel):         # produced by mailroom.gmail.execute (Pratham) after an approved send
    send: SendResult
    calendar_event_id: Optional[str] = None
    new_state: TargetState

# ---------- errors (everyone) ----------
class ColdProofError(Exception):
    def __init__(self, stage: Stage, code: str, user_message: str, retryable: bool = False):
        super().__init__(f"{stage}:{code}:{user_message}")
        self.stage, self.code, self.user_message, self.retryable = stage, code, user_message, retryable
# Codes in use: GITHUB_NOT_FOUND, GITHUB_RATE_LIMIT, NO_EVIDENCE, POSTING_NOT_FOUND, POSTING_CLOSED,
# LLM_BAD_JSON, LLM_UNAVAILABLE, SEARCH_UNAVAILABLE, NO_PEOPLE, NO_DOMAIN, VERIFY_UNAVAILABLE,
# ADDRESS_RULE_VIOLATION, ILLEGAL_TRANSITION, LIMIT_REACHED, NOT_APPROVED, GMAIL_AUTH, GMAIL_SEND_FAILED,
# CALENDAR_FAILED, UNKNOWN_ITEM

# ---------- change rule ----------
# 1. After CP0, this file changes only by ADDING optional fields or new models. Renaming or removing a
#    field needs all three owners to agree in the team chat, and bumps CONTRACT_VERSION to 1.1.
# 2. Pratham merges contract changes; the person asking writes the one-line reason in the commit message.
# 3. Every owner keeps a test that loads their fixtures through these models (tests/test_contracts.py).
