"""
Automatic "your event is tomorrow" reminders.

Once an hour, every dated event that starts tomorrow reminds its players, during the day in
the event's own zone. Each player is reminded once per event and start time (table
``event_reminders_sent``). A lobby and the tournaments made from it share the key, so a
player reminded before the conversion does not get the same message again. A new start time
that is still due sends one more message, marked "New time".

A message is claimed before it is sent: a crash in between loses it, which is better than
sending it twice (as for payments).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from ..email import is_configured as email_is_configured
from ..email import is_valid_email, render_event_reminder_email
from ..models import GPPhase
from . import payments_store, player_secret_store
from .calendar_file import calendar_link
from .db import get_db
from .event_time import EventDetails, event_zone, format_when, starts_datetime
from .player_delivery import alert_channels, clip_push, hub_lobby_url
from .push import get_profile_subscriptions, is_push_available, send_push_to_profile, subscribed_player_ids
from .push_events import notify_event_reminder, push_event_reminder
from .routes_registration import (
    _eligible_player_ids,
    _get_reg_email_settings,
    _get_registrants,
    _parse_tids,
    _send_emails_bounded,
)
from .state import _tournaments

logger = logging.getLogger(__name__)

_INTERVAL_SECONDS = 60 * 60
# Wait after a start: a server that restarts in a loop must not send on every attempt.
_FIRST_RUN_DELAY_SECONDS = 60
# Local time of the event. Nobody wants a message at night.
_SEND_HOURS = range(9, 20)
_STORED_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_scheduler_task: asyncio.Task | None = None


def is_due(details: EventDetails, now: datetime) -> bool:
    """``True`` on the day before the start, between 09:00 and 20:00 in the event's zone."""
    start = starts_datetime(details)
    if start is None:
        return False
    zone = event_zone(details)
    local_now = now.astimezone(zone)
    return start.astimezone(zone).date() == local_now.date() + timedelta(days=1) and local_now.hour in _SEND_HOURS


def _claim(kind: str, entity_id: str, player_id: str, starts_at: str) -> bool:
    """Record the message. ``False`` when it was recorded before."""
    with get_db() as conn:
        done = conn.execute(
            """INSERT OR IGNORE INTO event_reminders_sent (entity_type, entity_id, player_id, starts_at)
               VALUES (?, ?, ?, ?)""",
            (kind, entity_id, player_id, starts_at),
        )
        return done.rowcount == 1


def _earlier_starts(kind: str, entity_id: str, player_id: str) -> set[str]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT starts_at FROM event_reminders_sent WHERE entity_type = ? AND entity_id = ? AND player_id = ?",
            (kind, entity_id, player_id),
        ).fetchall()
    return {row["starts_at"] for row in rows}


def _claim_tournament(tid: str, data: dict) -> tuple[set[str], set[str]]:
    """Claim the reachable players of *tid*. Returns ``(claimed, those whose time changed)``."""
    channels = alert_channels(tid, data, "event_reminder", None)
    reachable = set(channels.email_to)
    if channels.push and is_push_available():
        reachable |= subscribed_player_ids(tid) & set(player_secret_store.get_secrets_for_tournament(tid))
    if not reachable:
        return set(), set()

    with get_db() as conn:
        lobby = payments_store.source_registration_id(conn, tid)
    kind, key = ("registration", lobby) if lobby else ("tournament", tid)
    # Start times still in use under this key: a second tournament of one lobby at
    # another hour is not a "new time".
    in_use = {data.get("starts_at")}
    if lobby:
        with get_db() as conn:
            siblings = conn.execute(
                "SELECT tournament_id FROM tournament_payment_settings WHERE registration_id = ?", (lobby,)
            ).fetchall()
        in_use |= {_tournaments.get(row["tournament_id"], {}).get("starts_at") for row in siblings}

    claimed: set[str] = set()
    changed: set[str] = set()
    for pid in sorted(reachable):
        earlier = _earlier_starts(kind, key, pid)
        if not _claim(kind, key, pid, data["starts_at"]):
            continue
        claimed.add(pid)
        if earlier - in_use:
            changed.add(pid)
    return claimed, changed


async def _remind_lobby(reg: dict, details: EventDetails) -> int:
    """Email (and push to a linked Hub profile) the eligible registrants of one lobby."""
    reg_id = reg["id"]
    es = _get_reg_email_settings(reg)
    registrants = _get_registrants(reg_id)
    eligible = set(_eligible_player_ids(reg, registrants))
    mail_on = email_is_configured()
    base_path = f"/register/{reg.get('alias') or reg_id}"
    sent = 0
    jobs: list[tuple[str, str, str]] = []
    for registrant in registrants:
        pid = registrant["player_id"]
        if pid not in eligible:
            continue
        email = registrant.get("email") or ""
        by_email = mail_on and bool(email) and is_valid_email(email)
        profile_id = registrant.get("profile_id")
        by_push = bool(profile_id) and is_push_available() and bool(get_profile_subscriptions(profile_id))
        if not by_email and not by_push:
            continue
        earlier = _earlier_starts("registration", reg_id, pid)
        if not _claim("registration", reg_id, pid, details.starts_at or ""):
            continue
        sent += 1
        changed = bool(earlier)
        lang = registrant.get("lang") or "en"
        when = format_when(details, lang)
        if by_push:
            send_push_to_profile(
                profile_id,
                title=reg["name"],
                body=clip_push(push_event_reminder(lang, when, details.location or "", changed)),
                url=hub_lobby_url(reg_id),
                tag=f"{reg_id}-event-reminder",
            )
        if by_email:
            subject, body = render_event_reminder_email(
                event_name=reg["name"],
                player_name=registrant["player_name"],
                when=when,
                location=details.location or "",
                calendar_url=calendar_link("registrations", reg_id),
                open_path=f"{base_path}?token={registrant['token']}",
                changed=changed,
                reply_to=es.reply_to,
                lang=lang,
            )
            jobs.append((email, subject, body))
    if jobs:
        await _send_emails_bounded(jobs, es)
    return sent


def _lobbies_starting_soon(now: datetime) -> list[dict]:
    """Lobbies with a start in the next three days that no tournament was made from."""
    utc = now.astimezone(timezone.utc)
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM registrations WHERE archived = 0 AND starts_at BETWEEN ? AND ?",
            (utc.strftime(_STORED_FORMAT), (utc + timedelta(days=3)).strftime(_STORED_FORMAT)),
        ).fetchall()
    return [dict(row) for row in rows if not _parse_tids(row["converted_to_tids"])]


async def run_due_reminders(now: datetime) -> int:
    """Remind the players of every event that is due at *now*. Returns how many players were messaged."""
    total = 0
    for tid, data in list(_tournaments.items()):
        try:
            details = EventDetails.from_row(data)
            if not is_due(details, now):
                continue
            if str(getattr(data.get("tournament"), "phase", "")) == GPPhase.FINISHED:
                continue
            claimed, changed = _claim_tournament(tid, data)
            if claimed:
                notify_event_reminder(tid, data, claimed, changed)
                total += len(claimed)
        except Exception:  # noqa: BLE001 - one event must not stop the others
            logger.exception("Event reminder failed for %s", tid)
    for reg in _lobbies_starting_soon(now):
        try:
            details = EventDetails.from_row(reg)
            if is_due(details, now) and _get_reg_email_settings(reg).event_reminder:
                total += await _remind_lobby(reg, details)
        except Exception:  # noqa: BLE001
            logger.exception("Event reminder failed for lobby %s", reg["id"])
    return total


async def _loop() -> None:
    await asyncio.sleep(_FIRST_RUN_DELAY_SECONDS)
    while True:
        try:
            await run_due_reminders(datetime.now(timezone.utc))
        except Exception:  # noqa: BLE001
            logger.exception("Event reminders failed")
        await asyncio.sleep(_INTERVAL_SECONDS)


def start_event_reminder_scheduler() -> None:
    """Start the background task; a second call while it runs does nothing."""
    global _scheduler_task
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(_loop(), name="event-reminders")


def shutdown_event_reminder_scheduler() -> None:
    """Cancel the background task."""
    global _scheduler_task
    if _scheduler_task is not None and not _scheduler_task.done():
        _scheduler_task.cancel()
    _scheduler_task = None
