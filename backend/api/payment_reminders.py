"""
Automatic payment reminders.

Once an hour, during the day, every event with a fee and a due date of today or tomorrow reminds
its unpaid players. Each player is reminded once per fee and due date
(table ``payment_auto_reminders``). The organizer turns it off with ``auto_remind`` in the payment
settings; a tournament's ``payment_reminder`` method picks the channel, as for the manual button.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta

from fastapi import HTTPException

from . import payments_store as store
from .db import get_db
from .routes_payments import RowFilter, remind_lobby, remind_tournament
from .schemas import PaymentRowOut, PaymentSettings
from .state import _tournaments

logger = logging.getLogger(__name__)

_INTERVAL_SECONDS = 60 * 60
# Wait after a start: a server that restarts in a loop must not send on every attempt.
_FIRST_RUN_DELAY_SECONDS = 60
# Server time. Nobody wants a payment message at night.
_SEND_HOURS = range(9, 20)

_scheduler_task: asyncio.Task | None = None


def is_due(settings: PaymentSettings, today: date) -> bool:
    """``True`` when the unpaid players of this event should be reminded today."""
    if settings.fee_cents <= 0 or not settings.auto_remind or not settings.due_at:
        return False
    try:
        due = date.fromisoformat(settings.due_at[:10])
    except ValueError:
        return False
    return today <= due <= today + timedelta(days=1)


def _claim(kind: store.EntityKind, entity_id: str, due_at: str) -> RowFilter:
    """A filter that keeps a row only the first time, for this fee and due date.

    The key is where the fee is stored: a lobby and the tournaments made from it share one fee.
    """

    def keep(row: PaymentRowOut) -> bool:
        target = store.resolve_target(kind, entity_id, row.player_id)
        target_kind, target_id = target.kind, target.entity_id
        if target_kind == "tournament":
            with get_db() as conn:
                lobby = store.source_registration_id(conn, target_id)
            if lobby and store.get_row("tournament", target_id, row.player_id) is None:
                target_kind, target_id = "registration", lobby
        with get_db() as conn:
            done = conn.execute(
                """INSERT OR IGNORE INTO payment_auto_reminders (entity_type, entity_id, player_id, due_at)
                   VALUES (?, ?, ?, ?)""",
                (target_kind, target_id, row.player_id, due_at[:10]),
            )
            return done.rowcount == 1

    return keep


async def run_due_reminders(today: date) -> int:
    """Remind the unpaid players of every event that is due. Returns how many messages went out."""
    total = 0
    for tid, data in list(_tournaments.items()):
        settings = store.get_tournament_payment_settings(tid)
        if not is_due(settings, today):
            continue
        try:
            out = await remind_tournament(tid, data, keep=_claim("tournament", tid, settings.due_at or ""))
            total += out.sent + out.pushed
        except HTTPException as exc:  # no channel is set up for the chosen method
            logger.info("No automatic payment reminder for %s: %s", tid, exc.detail)
        except Exception:  # noqa: BLE001 - one event must not stop the others
            logger.exception("Automatic payment reminder failed for %s", tid)
    with get_db() as conn:
        lobbies = [dict(r) for r in conn.execute("SELECT * FROM registrations").fetchall()]
    for reg in lobbies:
        settings = store.get_registration_payment_settings(reg)
        if not is_due(settings, today):
            continue
        try:
            out = await remind_lobby(reg, keep=_claim("registration", reg["id"], settings.due_at or ""))
            total += out.sent + out.pushed
        except Exception:  # noqa: BLE001
            logger.exception("Automatic payment reminder failed for lobby %s", reg["id"])
    return total


async def _loop() -> None:
    await asyncio.sleep(_FIRST_RUN_DELAY_SECONDS)
    while True:
        now = datetime.now()
        if now.hour in _SEND_HOURS:
            try:
                await run_due_reminders(now.date())
            except Exception:  # noqa: BLE001
                logger.exception("Automatic payment reminders failed")
        await asyncio.sleep(_INTERVAL_SECONDS)


def start_payment_reminder_scheduler() -> None:
    """Start the background task; a second call while it runs does nothing."""
    global _scheduler_task
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(_loop(), name="payment-reminders")


def shutdown_payment_reminder_scheduler() -> None:
    """Cancel the background task."""
    global _scheduler_task
    if _scheduler_task is not None and not _scheduler_task.done():
        _scheduler_task.cancel()
    _scheduler_task = None
