from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httplib2
import pytest
from googleapiclient.errors import HttpError

import db
import llm
from concierge import state
from contracts import ColdProofError, Slot
from mailroom import calendar, gmail, scheduler
from tests.fakes import FakeCalendarService, FakeGmailService, FakeReplyBrain, seed_item, utc

LA = ZoneInfo("America/Los_Angeles")
DEMO = "demo-inbox@example.test"


class ExplodingService:
    """Any use of this Gmail client fails the test: proves a code path never touches Gmail."""

    def __getattr__(self, name):
        raise AssertionError(f"Gmail client was used ({name})")


async def approved_and_sent(svc: FakeGmailService, **kw):
    target_id, item = seed_item(**kw)
    assert state.approve(item).ok
    outcome = await gmail.execute(item, service=svc)
    return target_id, item, outcome


def out_row(item: int):
    return db.fetchone("SELECT * FROM messages WHERE draft_id = ? AND direction = 'out'", (item,))


def http_error(status: int) -> HttpError:
    return HttpError(httplib2.Response({"status": status}), b'{"error": {"message": "Invalid To header"}}')


@pytest.fixture
def reply_model(monkeypatch):
    """Naman's real mailroom.replies with a scripted model (no network): every reply is wants_chat."""
    calls: list[str] = []

    async def model(system, user, model, temperature, max_tokens):
        calls.append(system)
        assert system.startswith("Classify one reply"), f"unexpected model call: {system[:60]}"
        return json.dumps({"label": "wants_chat", "confidence": 0.9, "rationale": "asks to talk"}), 1, 1

    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_MODEL_FAST", "m")
    monkeypatch.setattr(llm, "TRANSPORT", model)
    return calls


# ---------- send gate ----------
async def test_bs06_review_gate_without_approval_gmail_is_never_called():
    target_id, item = seed_item()
    outcome = await gmail.execute(item, service=ExplodingService())
    assert outcome.send.status == "refused"
    assert outcome.send.error == f"Item {item} isn't approved yet. Type approve {item} to send it."
    assert outcome.send.gmail_message_id is None and outcome.new_state == "awaiting_review"
    assert out_row(item) is None


async def test_bs08_demo_mode_always_sends_to_demo_inbox():
    svc = FakeGmailService()
    target_id, item, outcome = await approved_and_sent(svc)
    assert outcome.send.status == "sent" and outcome.send.gmail_message_id == "out0001"
    assert outcome.send.recipient_actual == DEMO and outcome.send.demo_redirected
    assert [m["to"] for m in svc.sent] == [DEMO]
    assert svc.sent[0]["subject"] == "[ColdProof demo → would go to p***@acme.com] Backend Engineer role at Acme"
    assert outcome.new_state == "sent" and db.get_target_state(target_id) == "sent"
    row = out_row(item)
    assert (row["send_status"], row["gmail_message_id"], row["recipient"]) == ("sent", "out0001", DEMO)
    moves = [r["detail_json"] for r in db.fetchall("SELECT detail_json FROM audit WHERE action = 'transition'")]
    assert any('"from": "awaiting_review", "to": "approved"' in m for m in moves)
    assert any('"from": "approved", "to": "sent"' in m and "out0001" in m for m in moves)


async def test_real_mode_sends_to_the_person(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    svc = FakeGmailService()
    _, _, outcome = await approved_and_sent(svc)
    assert svc.sent[0]["to"] == "priya.raman@acme.com" and svc.sent[0]["subject"] == "Backend Engineer role at Acme"
    assert outcome.send.demo_redirected is False


async def test_demo_mode_without_inbox_refuses(monkeypatch):
    monkeypatch.setenv("DEMO_INBOX", "")
    _, item = seed_item()
    state.approve(item)
    outcome = await gmail.execute(item, service=ExplodingService())
    assert outcome.send.status == "refused" and "DEMO_INBOX" in outcome.send.error


async def test_send_disabled_is_an_honest_refusal(monkeypatch):
    monkeypatch.setenv("SEND_ENABLED", "false")
    _, item = seed_item()
    state.approve(item)
    outcome = await gmail.execute(item, service=ExplodingService())
    assert outcome.send.status == "refused"
    assert outcome.send.error == "Sending is turned off; your draft is approved and saved."
    assert outcome.new_state == "approved"


@pytest.mark.parametrize("value", [None, "", "maybe"])
async def test_send_is_off_unless_send_enabled_is_true(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SEND_ENABLED", raising=False)
    else:
        monkeypatch.setenv("SEND_ENABLED", value)
    _, item = seed_item()
    state.approve(item)
    outcome = await gmail.execute(item, service=ExplodingService())   # Gmail is never touched
    assert outcome.send.status == "refused" and outcome.send.gmail_message_id is None
    assert outcome.new_state == "approved"


async def test_guard_runs_again_at_send_time():
    _, item = seed_item()
    state.approve(item)
    with db.transaction() as conn:
        conn.execute("DELETE FROM address_provenance")     # no proof left for this address
    outcome = await gmail.execute(item, service=ExplodingService())
    assert outcome.send.status == "refused" and "fetched page" in outcome.send.error


async def test_suppressed_address_is_never_sent():
    _, item = seed_item()
    state.approve(item)
    db.add_suppression("x@acme.com", "acme.com", "stop")
    outcome = await gmail.execute(item, service=ExplodingService())
    assert outcome.send.status == "refused" and "won't email them again" in outcome.send.error


# ---------- idempotency ----------
async def test_double_approve_sends_once():
    svc = FakeGmailService()
    _, item, first = await approved_and_sent(svc)
    assert state.approve(item).message == f"Item {item} was already approved."
    second = await gmail.execute(item, service=svc)
    assert len(svc.sent) == 1
    assert second.send.status == "sent" and second.send.gmail_message_id == first.send.gmail_message_id


async def test_concurrent_executes_send_exactly_once():
    svc = FakeGmailService()
    svc.send_delay = 0.2
    _, item = seed_item()
    state.approve(item)
    results = await asyncio.gather(gmail.execute(item, service=svc), gmail.execute(item, service=svc))
    assert len(svc.sent) == 1
    assert sorted(r.send.status for r in results) == ["refused", "sent"]


async def test_crash_after_send_never_resends(monkeypatch):
    monkeypatch.setattr(gmail, "SEND_TIMEOUT_S", 0.05)
    svc = FakeGmailService()
    svc.send_delay = 0.4
    _, item = seed_item()
    state.approve(item)
    first = await gmail.execute(item, service=svc)
    assert first.send.status == "failed" and "may have gone out" in first.send.error
    assert out_row(item)["send_status"] == "sending" and first.new_state == "approved"
    again = await gmail.execute(item, service=svc)            # worker thread still running: refused
    assert again.send.status == "refused"
    for _ in range(50):                                        # the late Gmail answer is still recorded honestly
        if out_row(item)["send_status"] == "sent":
            break
        await asyncio.sleep(0.05)
    assert out_row(item)["gmail_message_id"] == "out0001" and len(svc.sent) == 1


async def test_stuck_sending_row_is_not_resent():
    _, item = seed_item()
    state.approve(item)
    with db.transaction() as conn:
        conn.execute("INSERT INTO messages (draft_id, direction, send_status) VALUES (?, 'out', 'sending')", (item,))
    outcome = await gmail.execute(item, service=ExplodingService())
    assert outcome.send.status == "failed" and "check your Gmail Sent folder" in outcome.send.error


async def test_gmail_rejection_is_definite_and_retryable(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    svc = FakeGmailService()
    svc.send_error = http_error(400)
    _, item = seed_item()
    state.approve(item)
    first = await gmail.execute(item, service=svc)
    assert first.send.status == "failed" and "rejected" in first.send.error
    assert out_row(item)["send_status"] == "failed"
    assert db.fetchone("SELECT bounces FROM domains WHERE domain = 'acme.com'")["bounces"] == 1
    svc.send_error = None
    retry = await gmail.execute(item, service=svc)
    assert retry.send.status == "sent" and retry.new_state == "sent"


async def test_gmail_server_error_is_ambiguous():
    svc = FakeGmailService()
    svc.send_error = http_error(503)
    _, item = seed_item()
    state.approve(item)
    outcome = await gmail.execute(item, service=svc)
    assert outcome.send.status == "failed" and out_row(item)["send_status"] == "sending"


async def test_missing_message_id_is_not_reported_as_sent():
    svc = FakeGmailService()
    svc.empty_response = True
    _, item = seed_item()
    state.approve(item)
    outcome = await gmail.execute(item, service=svc)
    assert outcome.send.status == "failed" and outcome.send.gmail_message_id is None
    assert outcome.new_state == "approved"


async def test_missing_google_token_is_definite(monkeypatch, tmp_path):
    monkeypatch.setenv("GOOGLE_TOKEN_FILE", str(tmp_path / "missing.json"))
    _, item = seed_item()
    state.approve(item)
    outcome = await gmail.execute(item)          # real client path, no token on disk
    assert outcome.send.status == "failed" and "scripts/google_auth.py" in outcome.send.error
    assert out_row(item)["send_status"] == "failed"


# ---------- replies ----------
async def test_reply_detected_once_and_classified():
    svc, brain = FakeGmailService(), FakeReplyBrain()
    target_id, item, out = await approved_and_sent(svc)
    svc.add_inbound(out.send.thread_id, "Dana <dana@acme.com>", "Thanks! Could you send your resume?")
    notices = await scheduler.tick(brain=brain, gmail_service=svc, calendar_service=FakeCalendarService())
    assert len(notices) == 1
    n = notices[0]
    assert (n.kind, n.classification.label, n.from_addr, n.state) == ("reply", "wants_resume", "dana@acme.com", "replied")
    assert n.excerpt == "Thanks! Could you send your resume?" and n.item_no is not None and n.draft is not None
    assert await scheduler.tick(brain=brain, gmail_service=svc) == []           # already seen: no duplicate
    assert brain.classified == ["in0002"]
    reply_draft = db.fetchone("SELECT kind, in_reply_to, approved FROM drafts WHERE id = ?", (n.item_no,))
    assert tuple(reply_draft) == ("reply", "in0002", 0)                          # waits for approve N


async def test_own_messages_and_drafts_are_not_replies():
    svc = FakeGmailService()
    _, _, out = await approved_and_sent(svc)
    svc.add_inbound(out.send.thread_id, "me@example.test", "note to self")
    svc.add_inbound(out.send.thread_id, "dana@acme.com", "draft", labels=["DRAFT"])
    assert await scheduler.tick(brain=FakeReplyBrain(), gmail_service=svc) == []


async def test_wants_chat_reply_approve_books_calendar():
    svc, brain = FakeGmailService(), FakeReplyBrain()
    cal = FakeCalendarService()
    target_id, item, out = await approved_and_sent(svc)
    thread_subject = svc.sent[0]["subject"]          # a real reply keeps the demo-tagged thread subject
    svc.add_inbound(out.send.thread_id, "dana@acme.com", "Thanks, can we chat Tuesday afternoon?\n\n"
                    "On Mon, Dec 7, 2026 at 9:00 AM Me <me@example.test> wrote:\n> Hi Dana",
                    subject=f"Re: {thread_subject}")
    (n,) = await scheduler.tick(brain=brain, gmail_service=svc, calendar_service=cal)
    assert n.classification.label == "wants_chat" and len(n.slots) == 3
    assert n.excerpt == "Thanks, can we chat Tuesday afternoon?"               # quoted original stripped
    assert brain.responses[0][2] == n.slots

    assert state.approve(n.item_no).ok
    outcome = await gmail.execute(n.item_no, service=svc, calendar_service=cal)
    reply_sent = svc.sent[-1]
    assert reply_sent["thread_id"] == out.send.thread_id and reply_sent["in_reply_to"] == "<in0002@mail.test>"
    assert reply_sent["subject"] == f"Re: {thread_subject}" and reply_sent["to"] == DEMO   # no double tag
    assert outcome.calendar_event_id == "evt0001" and outcome.new_state == "chat_booked"
    assert cal.inserted[0]["sendUpdates"] == "none"                             # demo: no invite leaves
    assert cal.inserted[0]["body"]["start"]["dateTime"] == n.slots[0].start.isoformat()
    row = state.status_rows()[0]
    assert row.state == "chat_booked" and row.calendar_event_id == "evt0001"
    again = await gmail.execute(n.item_no, service=svc, calendar_service=cal)    # idempotent: no 2nd event
    assert again.calendar_event_id == "evt0001" and len(cal.inserted) == 1


async def test_calendar_failure_keeps_honest_state():
    svc, cal = FakeGmailService(), FakeCalendarService(fail_insert=True)
    target_id, item, out = await approved_and_sent(svc)
    svc.add_inbound(out.send.thread_id, "dana@acme.com", "Happy to chat!")
    (n,) = await scheduler.tick(brain=FakeReplyBrain(), gmail_service=svc, calendar_service=cal)
    state.approve(n.item_no)
    outcome = await gmail.execute(n.item_no, service=svc, calendar_service=cal)
    assert outcome.send.status == "sent" and outcome.calendar_event_id is None
    assert outcome.new_state == "replied" and "calendar event wasn't created" in outcome.send.error


async def test_bs09_stop_rule():
    svc, brain = FakeGmailService(), FakeReplyBrain()
    target_id, item, out = await approved_and_sent(svc)
    svc.add_inbound(out.send.thread_id, "priya.raman@acme.com", "Please stop emailing me. Unsubscribe.")
    (n,) = await scheduler.tick(brain=brain, gmail_service=svc)
    assert n.classification.label == "stop" and n.item_no is None and n.draft is None
    assert db.get_target_state(target_id) == "stopped"
    assert db.is_suppressed("priya.raman@acme.com") and db.is_suppressed(domain="acme.com")
    # however long we wait, no follow-up is ever drafted, and nothing new can go to acme.com
    db_now = db.utcnow
    try:
        db.utcnow = lambda: db_now() + timedelta(days=30)
        assert await scheduler.tick(brain=brain, gmail_service=svc) == []
    finally:
        db.utcnow = db_now
    assert brain.followups == []
    assert db.fetchone("SELECT COUNT(*) AS n FROM drafts WHERE kind = 'followup'")["n"] == 0
    _, other = seed_item(company="Acme", domain="acme.com", address="dana.lee@acme.com")
    assert not state.approve(other).ok


async def test_auto_reply_is_not_a_reply():
    svc = FakeGmailService()
    target_id, _, out = await approved_and_sent(svc)
    svc.add_inbound(out.send.thread_id, "priya.raman@acme.com", "I am out of office until Monday.")
    (n,) = await scheduler.tick(brain=FakeReplyBrain(), gmail_service=svc)
    assert n.classification.label == "auto_reply" and n.item_no is None
    assert db.get_target_state(target_id) == "sent"


async def test_bounce_is_recorded_never_delivered():
    svc = FakeGmailService()
    target_id, item, out = await approved_and_sent(svc)
    svc.add_inbound(out.send.thread_id, "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
                    "Address not found: the account does not exist.")
    (n,) = await scheduler.tick(brain=FakeReplyBrain(), gmail_service=svc)
    assert n.kind == "bounce" and n.classification is None and "Address not found" in n.excerpt
    assert out_row(item)["send_status"] == "bounced" and n.state == "sent"
    # demo send bounced at the demo inbox: says nothing about acme.com
    assert db.get_domain("acme.com") is None or db.fetchone(
        "SELECT bounces FROM domains WHERE domain = 'acme.com'")["bounces"] == 0
    assert await scheduler.tick(brain=FakeReplyBrain(), gmail_service=svc) == []


async def test_followup_drafted_once_after_five_business_days(monkeypatch):
    friday = utc(2026, 12, 4, 18, 0)                     # Fri 10:00 in Los Angeles
    monkeypatch.setattr(db, "utcnow", lambda: friday)
    svc, brain = FakeGmailService(), FakeReplyBrain()
    target_id, item, _ = await approved_and_sent(svc)
    monkeypatch.setattr(db, "utcnow", lambda: friday + timedelta(days=6))      # Thu: 4 business days
    assert await scheduler.tick(brain=brain, gmail_service=svc) == []
    monkeypatch.setattr(db, "utcnow", lambda: friday + timedelta(days=7))      # Fri: 5 business days
    (n,) = await scheduler.tick(brain=brain, gmail_service=svc)
    assert n.kind == "followup_due" and n.item_no and n.from_addr is None
    assert await scheduler.tick(brain=brain, gmail_service=svc) == []           # never twice
    assert brain.followups == [target_id]

    assert state.approve(n.item_no).ok
    outcome = await gmail.execute(n.item_no, service=svc)
    follow = svc.sent[-1]
    assert follow["thread_id"] == svc.sent[0]["thread_id"] or follow["thread_id"] == "thr0001"
    assert follow["in_reply_to"] == "<out0001@mail.test>" and follow["subject"].startswith("Re: ")
    assert outcome.new_state == "sent"


async def test_followup_not_drafted_after_a_real_reply(monkeypatch):
    friday = utc(2026, 12, 4, 18, 0)
    monkeypatch.setattr(db, "utcnow", lambda: friday)
    svc, brain = FakeGmailService(), FakeReplyBrain()
    _, _, out = await approved_and_sent(svc)
    svc.add_inbound(out.send.thread_id, "dana@acme.com", "Wrong person, sorry - try Sam.")
    await scheduler.tick(brain=brain, gmail_service=svc)
    monkeypatch.setattr(db, "utcnow", lambda: friday + timedelta(days=14))
    assert await scheduler.tick(brain=brain, gmail_service=svc) == []
    assert brain.followups == []


async def test_ticks_never_overlap():
    svc = FakeGmailService()
    await approved_and_sent(svc)
    async with scheduler._tick_lock:
        assert await scheduler.tick(brain=FakeReplyBrain(), gmail_service=svc) == []


async def test_no_sent_threads_means_no_gmail_calls():
    assert await scheduler.tick(brain=FakeReplyBrain(), gmail_service=ExplodingService()) == []


async def test_llm_failure_still_reports_the_reply():
    class Down(FakeReplyBrain):
        async def classify(self, reply):
            raise ColdProofError("reply", "LLM_UNAVAILABLE", "down")
    svc = FakeGmailService()
    target_id, _, out = await approved_and_sent(svc)
    svc.add_inbound(out.send.thread_id, "dana@acme.com", "Let's talk")
    (n,) = await scheduler.tick(brain=Down(), gmail_service=svc)
    assert n.classification is None and n.item_no is None and n.excerpt == "Let's talk"
    assert db.get_target_state(target_id) == "replied"


async def test_default_brain_classifies_with_naman_replies_and_drafts(reply_model):
    svc = FakeGmailService()
    target_id, _, out = await approved_and_sent(svc)
    svc.add_inbound(out.send.thread_id, "dana@acme.com", "Can we chat?")
    (n,) = await scheduler.tick(gmail_service=svc)          # TeamBrain -> mailroom.replies (stub today)
    # Updated (Manav, check/0420): Naman's brain has landed. The reply is classified and gets a draft item.
    assert n.kind == "reply" and n.classification is not None and n.item_no is not None


def test_strip_quoted():
    text = "Sounds good!\r\n\r\nOn Tue, Dec 8, 2026 at 2:00 PM Pat <p@x.com> wrote:\r\n> earlier"
    assert gmail.strip_quoted(text) == "Sounds good!"
    assert gmail.strip_quoted("> only quote") == "> only quote"


# ---------- calendar ----------
async def test_free_slots_skip_busy_weekends_and_short_notice():
    now = datetime(2026, 12, 4, 15, 15, tzinfo=LA)                 # Fri 3:15 pm: today only has 5:15+, closed
    busy = [(datetime(2026, 12, 7, 10, 0, tzinfo=LA), datetime(2026, 12, 7, 11, 0, tzinfo=LA))]
    cal = FakeCalendarService(busy=busy)
    slots = await calendar.free_slots(3, service=cal, now=now)
    assert [s.start for s in slots] == [datetime(2026, 12, 7, 11, 0, tzinfo=LA),      # Mon after the busy hour
                                        datetime(2026, 12, 8, 10, 0, tzinfo=LA),      # Tue
                                        datetime(2026, 12, 9, 10, 0, tzinfo=LA)]      # Wed
    assert all(s.end - s.start == timedelta(minutes=30) for s in slots)
    q = cal.queries[0]
    assert q["timeZone"] == "America/Los_Angeles" and q["items"] == [{"id": "primary"}]


async def test_free_slots_fill_a_single_day_when_needed():
    now = datetime(2026, 12, 7, 6, 0, tzinfo=LA)
    slots = await calendar.free_slots(3, days=1, service=FakeCalendarService(), now=now)
    assert [s.start.hour * 60 + s.start.minute for s in slots] == [600, 630, 660]


async def test_create_event_requires_an_id():
    slot = Slot(start=datetime(2026, 12, 8, 14, 0, tzinfo=LA), end=datetime(2026, 12, 8, 14, 30, tzinfo=LA))
    with pytest.raises(ColdProofError) as exc:
        await calendar.create_event(slot, "dana@acme.com", "Chat", service=FakeCalendarService(fail_insert=True))
    assert exc.value.code == "CALENDAR_FAILED"
    event_id = await calendar.create_event(slot, "dana@acme.com", "Chat", target_id=None, draft_id=None,
                                           service=FakeCalendarService())
    assert event_id == "evt0001"
    assert db.fetchone("SELECT google_event_id FROM calendar_events")["google_event_id"] == "evt0001"


def test_business_days_between():
    fri = datetime(2026, 12, 4).date()
    assert scheduler.business_days_between(fri, fri + timedelta(days=3)) == 1     # Mon
    assert scheduler.business_days_between(fri, fri + timedelta(days=7)) == 5     # next Fri
