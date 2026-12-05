"""Google Calendar: free slots and the approved chat event (owner: Pratham).

    free_slots(n=3, days=5) -> list[Slot]
    create_event(slot, attendee, title) -> str      Google event ID; anything else raises CALENDAR_FAILED

Slots are 30 minutes, 10:00-17:00 on business days in USER_TIMEZONE, at least 2 hours from now, never
overlapping a busy block, spread one per day before doubling up (more real choices for the other person).
In DEMO_MODE events are created with sendUpdates="none", so no invitation email leaves.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from typing import Any, Optional

from googleapiclient.errors import HttpError

import db
import settings
from contracts import ColdProofError, Slot
from mailroom import google_api

log = logging.getLogger("coldproof.calendar")

SLOT = timedelta(minutes=30)
DAY_START, DAY_END = time(10, 0), time(17, 0)
MIN_LEAD = timedelta(hours=2)


def _service(service: Any) -> Any:
    return service if service is not None else google_api.build_service("calendar", "v3", "reply")


def business_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    d = start
    while len(days) < count:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


def _day_slots(day: date, tz: Any, earliest: datetime, busy: list[tuple[datetime, datetime]]) -> list[Slot]:
    out: list[Slot] = []
    t, end = datetime.combine(day, DAY_START, tz), datetime.combine(day, DAY_END, tz)
    while t + SLOT <= end:
        if t >= earliest and not any(b0 < t + SLOT and t < b1 for b0, b1 in busy):
            out.append(Slot(start=t, end=t + SLOT))
        t += SLOT
    return out


async def free_slots(n: int = 3, days: int = 5, *, service: Any = None, now: Optional[datetime] = None) -> list[Slot]:
    tz = settings.user_timezone()
    local_now = (now or db.utcnow()).astimezone(tz)
    window = business_days(local_now.date(), days)
    body = {"timeMin": datetime.combine(window[0], DAY_START, tz).isoformat(),
            "timeMax": datetime.combine(window[-1], DAY_END, tz).isoformat(),
            "timeZone": tz.key, "items": [{"id": "primary"}]}
    try:
        svc = _service(service)
        response = await asyncio.to_thread(svc.freebusy().query(body=body).execute)
    except HttpError as exc:
        raise ColdProofError("reply", "CALENDAR_FAILED", f"Couldn't read your calendar ({exc.resp.status}).") from exc
    calendar = (response.get("calendars") or {}).get("primary") or {}
    if calendar.get("errors"):
        raise ColdProofError("reply", "CALENDAR_FAILED", "Google couldn't share your calendar's free/busy times.")
    busy = [(datetime.fromisoformat(b["start"].replace("Z", "+00:00")),
             datetime.fromisoformat(b["end"].replace("Z", "+00:00"))) for b in calendar.get("busy") or []]

    per_day = [_day_slots(day, tz, local_now + MIN_LEAD, busy) for day in window]
    slots: list[Slot] = []
    depth = 0
    while len(slots) < n and any(len(s) > depth for s in per_day):
        slots += [s[depth] for s in per_day if len(s) > depth][: n - len(slots)]
        depth += 1
    return sorted(slots, key=lambda s: s.start)


async def create_event(slot: Slot, attendee: str, title: str, *, target_id: Optional[int] = None,
                       draft_id: Optional[int] = None, service: Any = None) -> str:
    """Create the event (only ever called after the user approved the reply). Returns the Google event ID."""
    tz = settings.user_timezone()
    body = {
        "summary": title,
        "description": "Scheduled with ColdProof after you approved the reply.",
        "start": {"dateTime": slot.start.isoformat(), "timeZone": tz.key},
        "end": {"dateTime": slot.end.isoformat(), "timeZone": tz.key},
        "attendees": [{"email": attendee}] if attendee else [],
    }
    send_updates = "none" if settings.demo_mode() else "all"
    try:
        svc = _service(service)
        response = await asyncio.to_thread(
            svc.events().insert(calendarId="primary", body=body, sendUpdates=send_updates).execute)
    except HttpError as exc:
        raise ColdProofError("reply", "CALENDAR_FAILED", f"Google Calendar refused the event ({exc.resp.status}).") from exc
    event_id = (response or {}).get("id")
    if not event_id:
        raise ColdProofError("reply", "CALENDAR_FAILED", "Google Calendar didn't return an event ID.")
    with db.transaction() as conn:
        conn.execute("INSERT INTO calendar_events (target_id, draft_id, google_event_id, start, \"end\", ts)"
                     " VALUES (?, ?, ?, ?, ?, ?)",
                     (target_id, draft_id, event_id, db.iso(slot.start), db.iso(slot.end), db.now_iso()))
    db.audit("calendar", "create_event", {"target_id": target_id, "draft_id": draft_id, "event_id": event_id})
    return event_id
