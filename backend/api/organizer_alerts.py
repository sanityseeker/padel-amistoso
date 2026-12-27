"""Push alerts for organizers: the owner and the co-editors of a tournament or lobby.

Each account has its own switches (all on by default), each browser its own subscription
(``organizer_push_subscriptions``). Recipients are resolved when the message is sent, so lost
access needs no cleanup. Sign-ups, cancellations and reported payments are bundled per event
and kind: the first one goes at once, later ones in one summary per ``BUNDLE_SECONDS``.
Pending summaries live in memory: a clean stop sends them, a crash loses them.

No public function raises: an alert never fails the request that caused it.
Texts never carry emails, notes, references or amounts: they show on a lock screen.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel

from ..auth.models import User
from ..auth.store import user_store
from ..email import _tx
from ..models import Match
from .db import get_co_editors, get_db, get_registration_co_editors
from .push import get_organizer_subscriptions, is_push_available, send_push_to_organizers

logger = logging.getLogger(__name__)

BUNDLE_SECONDS = 600
SWEEP_SECONDS = 30
ALERT_TTL_SECONDS = 24 * 3600
_NAMES_SHOWN = 3


class OrganizerAlertKind(StrEnum):
    SCORE_DISPUTED = "score_disputed"
    SIGNUP = "signup"
    SIGNUP_CANCELLED = "signup_cancelled"
    PAYMENT_REPORTED = "payment_reported"
    LEAGUE_UNAVAILABLE = "league_unavailable"


class OrganizerAlertSettings(BaseModel):
    """One switch per kind of alert."""

    score_disputed: bool = True
    signup: bool = True
    signup_cancelled: bool = True
    payment_reported: bool = True
    league_unavailable: bool = True


@dataclass(frozen=True)
class AlertTarget:
    """The event an alert is about. Its name and organizers are read at send time."""

    kind: Literal["tournament", "registration"]
    id: str


# ────────────────────────────────────────────────────────────────────────────
# Recipients and settings
# ────────────────────────────────────────────────────────────────────────────


def _enabled_users(usernames: Sequence[str | None]) -> list[User]:
    users = [user_store.get(u) for u in dict.fromkeys(u for u in usernames if u)]
    return [u for u in users if u is not None and not u.disabled]


def tournament_organizers(tid: str, data: dict) -> list[User]:
    """The owner and the co-editors of a tournament that can sign in."""
    return _enabled_users([data.get("owner"), *get_co_editors(tid)])


def lobby_organizers(reg: dict) -> list[User]:
    """The owner and the co-editors of a registration lobby that can sign in."""
    return _enabled_users([reg.get("owner"), *get_registration_co_editors(reg["id"])])


def get_settings(username: str) -> OrganizerAlertSettings:
    with get_db() as conn:
        row = conn.execute("SELECT settings FROM organizer_alert_settings WHERE username = ?", (username,)).fetchone()
    return OrganizerAlertSettings(**json.loads(row["settings"])) if row else OrganizerAlertSettings()


def save_settings(username: str, patch: dict[str, bool]) -> OrganizerAlertSettings:
    """Change the given switches and store those that differ from the default."""
    settings = get_settings(username).model_copy(update=patch)
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO organizer_alert_settings (username, settings) VALUES (?, ?)",
            (username, json.dumps(settings.model_dump(exclude_defaults=True))),
        )
    return settings


# ────────────────────────────────────────────────────────────────────────────
# Sending
# ────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Event:
    name: str
    organizers: list[User]


def _load_event(target: AlertTarget) -> _Event | None:
    """Name and organizers of the event now, or ``None`` when it is gone."""
    if target.kind == "tournament":
        from .state import _tournaments  # noqa: PLC0415 — state imports the persistence layer

        data = _tournaments.get(target.id)
        if data is None:
            return None
        return _Event(data.get("name", ""), tournament_organizers(target.id, data))
    with get_db() as conn:
        row = conn.execute("SELECT id, name, owner FROM registrations WHERE id = ?", (target.id,)).fetchone()
    if row is None:
        return None
    return _Event(row["name"], lobby_organizers(dict(row)))


def _send(
    target_users: list[User],
    kind: OrganizerAlertKind,
    text_in: Callable[[str], str],
    title: str,
    url: str,
    tag: str,
) -> None:
    if not is_push_available():
        return
    usernames = [u.username for u in target_users if getattr(get_settings(u.username), kind)]
    subs = get_organizer_subscriptions(usernames)
    if subs:
        send_push_to_organizers(subs, title=title, body_in=text_in, url=url, tag=tag, ttl=ALERT_TTL_SECONDS)


def _summary_text(kind: OrganizerAlertKind, names: list[str], lang: str) -> str:
    if len(names) == 1:
        name = names[0]
        if kind == OrganizerAlertKind.SIGNUP:
            return _tx(lang, f"{name} signed up.", f"{name} se ha apuntado.", f"Новая регистрация: {name}.")
        if kind == OrganizerAlertKind.SIGNUP_CANCELLED:
            return _tx(
                lang,
                f"{name} cancelled the sign-up.",
                f"{name} ha cancelado la inscripción.",
                f"Регистрация отменена: {name}.",
            )
        return _tx(lang, f"{name} reported a payment.", f"{name} ha indicado un pago.", f"Оплата отмечена: {name}.")
    count = len(names)
    shown = ", ".join(names[:_NAMES_SHOWN]) + ("…" if count > _NAMES_SHOWN else "")
    if kind == OrganizerAlertKind.SIGNUP:
        return _tx(
            lang,
            f"{count} new sign-ups: {shown}",
            f"Nuevas inscripciones: {count}. {shown}",
            f"Новых регистраций: {count}. {shown}",
        )
    if kind == OrganizerAlertKind.SIGNUP_CANCELLED:
        return _tx(
            lang,
            f"{count} cancelled sign-ups: {shown}",
            f"Inscripciones canceladas: {count}. {shown}",
            f"Отменённых регистраций: {count}. {shown}",
        )
    return _tx(
        lang,
        f"{count} payments reported: {shown}",
        f"Pagos indicados: {count}. {shown}",
        f"Отмеченных оплат: {count}. {shown}",
    )


def _bundle_url(target: AlertTarget, kind: OrganizerAlertKind) -> str:
    payment = kind == OrganizerAlertKind.PAYMENT_REPORTED
    if target.kind == "registration":
        return f"/admin/lobby/{target.id}" + ("?tab=payments" if payment else "")
    return f"/admin/t/{target.id}" + ("?view=payments" if payment else "")


_TAG_SUFFIX = {
    OrganizerAlertKind.SIGNUP: "signup",
    OrganizerAlertKind.SIGNUP_CANCELLED: "cancel",
    OrganizerAlertKind.PAYMENT_REPORTED: "payment",
}


def _send_bundle(target: AlertTarget, kind: OrganizerAlertKind, names: list[str]) -> None:
    try:
        event = _load_event(target)
        if event is None:
            return
        _send(
            event.organizers,
            kind,
            lambda lang: _summary_text(kind, names, lang),
            event.name,
            _bundle_url(target, kind),
            f"org-{target.id}-{_TAG_SUFFIX[kind]}",
        )
    except Exception:  # noqa: BLE001 - an alert must never fail its caller
        logger.exception("Failed to send a %s alert for %s", kind, target.id)


# ────────────────────────────────────────────────────────────────────────────
# Bundling
# ────────────────────────────────────────────────────────────────────────────


@dataclass
class _Bundle:
    due: float
    names: list[str] = field(default_factory=list)


_bundles: dict[tuple[AlertTarget, OrganizerAlertKind], _Bundle] = {}
# Payment reports of a tournament page arrive from the request thread pool.
_bundles_lock = threading.Lock()


def _add(target: AlertTarget, kind: OrganizerAlertKind, names: list[str], now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    with _bundles_lock:
        bundle = _bundles.get((target, kind))
        if bundle is None:
            _bundles[(target, kind)] = _Bundle(now + BUNDLE_SECONDS)
        else:
            bundle.names += names
    if bundle is None:
        _send_bundle(target, kind, names)


def flush_due(now: float, force: bool = False) -> None:
    """Send the summaries whose window ended (all of them with *force*); close the quiet windows."""
    ready: list[tuple[AlertTarget, OrganizerAlertKind, list[str]]] = []
    with _bundles_lock:
        for key, bundle in list(_bundles.items()):
            if not force and bundle.due > now:
                continue
            if not bundle.names:
                del _bundles[key]
                continue
            ready.append((*key, bundle.names))
            bundle.names = []
            bundle.due = now + BUNDLE_SECONDS
    for target, kind, names in ready:
        _send_bundle(target, kind, names)


# ────────────────────────────────────────────────────────────────────────────
# Events
# ────────────────────────────────────────────────────────────────────────────


def notify_score_dispute(tid: str, data: dict, match: Match, *, escalated: bool) -> None:
    """A player proposed another score, or both sides ask the organizer to decide."""
    try:
        teams = " - ".join(" & ".join(p.name for p in side) for side in (match.team1, match.team2))

        def text_in(lang: str) -> str:
            if escalated:
                return _tx(
                    lang,
                    f"Players ask you to decide: {teams}.",
                    f"Los jugadores piden que decidas: {teams}.",
                    f"Игроки просят вас принять решение: {teams}.",
                )
            return _tx(lang, f"Score disputed: {teams}.", f"Resultado en disputa: {teams}.", f"Счёт оспорен: {teams}.")

        _send(
            tournament_organizers(tid, data),
            OrganizerAlertKind.SCORE_DISPUTED,
            text_in,
            data.get("name", ""),
            f"/admin/t/{tid}?view=review",
            f"org-{tid}-score-{match.id}",
        )
    except Exception:  # noqa: BLE001
        logger.exception("Failed to send a dispute alert for %s", tid)


def notify_signup(reg: dict, player_name: str) -> None:
    """A player signed up to a lobby."""
    try:
        _add(AlertTarget("registration", reg["id"]), OrganizerAlertKind.SIGNUP, [player_name])
    except Exception:  # noqa: BLE001
        logger.exception("Failed to queue a sign-up alert")


def notify_signup_cancelled(reg: dict, player_name: str) -> None:
    """A player removed their own sign-up."""
    try:
        _add(AlertTarget("registration", reg["id"]), OrganizerAlertKind.SIGNUP_CANCELLED, [player_name])
    except Exception:  # noqa: BLE001
        logger.exception("Failed to queue a cancellation alert")


def notify_payment_reported(kind: Literal["tournament", "registration"], entity_id: str, names: list[str]) -> None:
    """Players reported that they paid; *names* are those whose row just became ``reported``."""
    if not names:
        return
    try:
        _add(AlertTarget(kind, entity_id), OrganizerAlertKind.PAYMENT_REPORTED, names)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to queue a payment alert")


def notify_league_unavailable(tid: str, data: dict, player_name: str, round_number: int) -> None:
    """A Mexicano League player flagged that they cannot play a round."""
    try:
        _send(
            tournament_organizers(tid, data),
            OrganizerAlertKind.LEAGUE_UNAVAILABLE,
            lambda lang: _tx(
                lang,
                f"{player_name} cannot play round {round_number}.",
                f"{player_name} no puede jugar la ronda {round_number}.",
                f"{player_name}: не может играть в раунде {round_number}.",
            ),
            data.get("name", ""),
            f"/admin/t/{tid}",
            f"org-{tid}-unavailable-{round_number}",
        )
    except Exception:  # noqa: BLE001
        logger.exception("Failed to send an availability alert for %s", tid)


# ────────────────────────────────────────────────────────────────────────────
# Scheduler
# ────────────────────────────────────────────────────────────────────────────

_scheduler_task: asyncio.Task[Any] | None = None


async def _loop() -> None:
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            await asyncio.to_thread(flush_due, time.monotonic())
        except Exception:  # noqa: BLE001 - keep the loop alive
            logger.exception("Organizer alert sweep failed")


def start_organizer_alert_scheduler() -> None:
    """Start the background task; a second call while it runs does nothing."""
    global _scheduler_task
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(_loop(), name="organizer-alerts")


def shutdown_organizer_alert_scheduler() -> None:
    """Cancel the background task and send the pending summaries."""
    global _scheduler_task
    if _scheduler_task is not None and not _scheduler_task.done():
        _scheduler_task.cancel()
    _scheduler_task = None
    flush_due(time.monotonic(), force=True)
