"""
Pick the channel of a message to tournament players: push, email or both.

Each notification type of a tournament has its own method (see :class:`NotificationMethods`).
:class:`PlayerDelivery` uses it for the messages the organizer sends, and
:func:`alert_channels` for the alerts the app sends by itself (``push_events.py``).

The server cannot see whether a player installed the app. A push subscription is the signal:
the player turned notifications on in the Player Hub or on the TV page.

Login codes are never sent by push: a player needs them before they can subscribe.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from fastapi import HTTPException
from pydantic import BaseModel

from ..email import _tx, is_valid_email, rest_text, send_email
from ..email import is_configured as email_is_configured
from ..models import Match
from ..tournaments.pozo import PozoTournament
from . import player_secret_store
from .elo_integration import expand_composite_sides
from .push import hub_player_ids, is_push_available, push_ttl, send_push_to_players, subscribed_player_ids
from .schemas import AlertKind, AlertMethod, SendMethod, TournamentEmailSettings

# Push services reject payloads over about 4 KB after encryption; organizer messages can be
# 2000 characters (up to 4 KB of Cyrillic), so the notification body is cut short.
PUSH_BODY_MAX = 400


class DeliveryCounts(BaseModel):
    """What a bulk send did. ``sent`` and ``failed`` count emails, ``pushed`` push notifications."""

    sent: int = 0
    pushed: int = 0
    skipped: int = 0
    failed: int = 0


def _uses_push(method: AlertMethod) -> bool:
    return method in ("push", "push_first", "both")


def _uses_email(method: AlertMethod) -> bool:
    return method in ("email", "push_first", "both")


def ensure_can_send(method: SendMethod) -> None:
    """Raise 400 when *method* has no working channel on this server."""
    if _uses_email(method) and email_is_configured():
        return
    if _uses_push(method) and is_push_available():
        return
    if method == "push":
        raise HTTPException(400, "Notifications are not set up on this server.")
    raise HTTPException(400, "Email is not configured on this server")


def any_channel_configured() -> bool:
    """Cheap pre-check before the tournament is loaded: is either channel set up at all?"""
    return email_is_configured() or is_push_available()


def hub_event_url(tid: str) -> str:
    """The Player Hub event page of a tournament (the React route ``/player/matches/tournament/:id``)."""
    return f"/player/matches/tournament/{tid}"


def hub_lobby_url(rid: str) -> str:
    """The Player Hub page of a registration lobby."""
    return f"/player/matches/registration/{rid}"


def player_url(tid: str, alias: str | None, hub: set[str], pid: str) -> str:
    """Where a notification takes *pid*: their event page in the Hub, or the TV page without an account."""
    return hub_event_url(tid) if pid in hub else f"/tv/{alias or tid}"


def clip_push(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= PUSH_BODY_MAX else text[: PUSH_BODY_MAX - 1].rstrip() + "…"


def email_settings_of(data: dict) -> TournamentEmailSettings:
    """The tournament's email and delivery settings, or the defaults."""
    return TournamentEmailSettings(**(data.get("email_settings") or {}))


@dataclass(frozen=True)
class AlertChannels:
    """How one automatic alert goes out: by push or not, and the players who get an email."""

    settings: TournamentEmailSettings
    push: bool
    email_to: dict[str, dict]
    """Player id -> login record (name, email, token, lang)."""


def alert_channels(tid: str, data: dict, kind: AlertKind, player_ids: set[str] | None) -> AlertChannels:
    """Pick the channels of an alert to *player_ids* (``None``: every player of the tournament).

    With no email on this server an alert that is not off goes by push, so that none is lost.
    """
    es = email_settings_of(data)
    method: AlertMethod = getattr(es.methods, kind)
    if method == "off":
        return AlertChannels(es, False, {})
    if not email_is_configured() or not _uses_email(method):
        return AlertChannels(es, True, {})
    secrets = player_secret_store.get_secrets_for_tournament(tid)
    wanted = set(secrets) if player_ids is None else player_ids & set(secrets)
    if method == "push_first" and is_push_available():
        wanted -= subscribed_player_ids(tid)
    email_to = {pid: secrets[pid] for pid in sorted(wanted) if is_valid_email(secrets[pid].get("email") or "")}
    return AlertChannels(es, _uses_push(method), email_to)


def match_info_by_player(
    matches: list[Match], secrets: dict[str, dict], *, email_as_contact: bool = False
) -> dict[str, list[dict]]:
    """Per player, the matches as ``render_next_round_email`` and ``push_next_round`` take them.

    The other players' shared contacts are included. ``email_as_contact`` shows the email
    address of those who shared none; automatic alerts leave it off, because nobody decided
    to pass those addresses on.
    """

    def contact(pid: str) -> str:
        info = secrets.get(pid) or {}
        return info.get("contact") or (info.get("email") if email_as_contact else "") or ""

    result: dict[str, list[dict]] = {}
    for match in matches:
        everyone = match.team1 + match.team2
        for team, rivals in ((match.team1, match.team2), (match.team2, match.team1)):
            for player in team:
                result.setdefault(player.id, []).append(
                    {
                        # Empty for singles and team mode: there is no partner to show.
                        "teammates": ", ".join(p.name for p in team if p.id != player.id),
                        "opponents": ", ".join(p.name for p in rivals),
                        "court": match.court.name if match.court else "",
                        "comment": match.comment or "",
                        "contacts": [
                            {"name": p.name, "info": contact(p.id)}
                            for p in everyone
                            if p.id != player.id and contact(p.id)
                        ],
                        "round_number": match.round_number,
                        "round_label": match.round_label,
                    }
                )
    return result


def pozo_info_by_player(
    t: PozoTournament, matches: list[Match], secrets: dict[str, dict], *, email_as_contact: bool = False
) -> dict[str, list[dict]]:
    """:func:`match_info_by_player` for a Pozo: per person, with new partners and rests.

    *matches* is a whole ladder round or play-off matches. A fixed team gives one item per
    member, because members log in and subscribe, not the team. With a ladder round each
    player gets one item: their match, or (current round only) that they rest.
    """
    expanded = [expand_composite_sides(t, m) for m in matches]
    infos = match_info_by_player(expanded, secrets, email_as_contact=email_as_contact)
    for items in infos.values():
        for item in items:
            item["pozo"] = True
    if not matches or not t.is_ladder_match(matches[0]):
        return infos

    number = matches[0].round_number
    round_info = t.round_info(number)
    for items in infos.values():
        for item in items:
            item["round_label"] = ""  # "Round N" is written in the reader's language
    for player_id, row in round_info.players.items():
        if row.new_partner and player_id in infos:
            infos[player_id][0]["new_partner"] = True
    if number != t.current_round or not round_info.resting:
        return infos

    back_on = t.rounds[number - 1][round_info.return_position - 1].court
    for entry_id in round_info.resting:
        for player_id in t.team_roster.get(entry_id) or [entry_id]:
            infos[player_id] = [
                {
                    "rest": True,
                    "pozo": True,
                    "court": back_on.name if back_on else "",
                    "round_number": number,
                    "round_label": "",
                }
            ]
    return infos


@dataclass
class PlayerDelivery:
    """Send one bulk message to many players of one tournament, choosing the channel per player."""

    tid: str
    data: dict
    es: TournamentEmailSettings
    method: SendMethod
    counts: DeliveryCounts = field(default_factory=DeliveryCounts)

    def __post_init__(self) -> None:
        self._email_on = _uses_email(self.method) and email_is_configured()
        self._push_ids: set[str] = (
            subscribed_player_ids(self.tid) if _uses_push(self.method) and is_push_available() else set()
        )
        self._hub: set[str] = hub_player_ids(self.tid) if self._push_ids else set()

    def reachable(self, pid: str, email: str) -> bool:
        """Return ``True`` when this player can get the message on some channel."""
        return pid in self._push_ids or (self._email_on and bool(email) and is_valid_email(email))

    async def deliver(
        self,
        pid: str,
        email: str,
        *,
        render_email: Callable[[], tuple[str, str]],
        push_body: Callable[[], str],
        tag: str,
        subject: str | None = None,
    ) -> None:
        """Send to one player by the channels the method picks, and count the result.

        ``render_email`` returns ``(subject, html)``; ``subject`` overrides its subject.
        """
        has_email = self._email_on and bool(email) and is_valid_email(email)
        use_push = pid in self._push_ids
        use_email = has_email and (self.method != "push_first" or not use_push)
        if not use_push and not use_email:
            self.counts.skipped += 1
            return
        if use_push:
            send_push_to_players(
                tournament_id=self.tid,
                player_ids={pid},
                title=self.data.get("name", "Tournament"),
                body=clip_push(push_body()),
                url=player_url(self.tid, self.data.get("alias"), self._hub, pid),
                tag=tag,
                ttl=push_ttl(self.data),
            )
            self.counts.pushed += 1
        if use_email:
            rendered_subject, body = render_email()
            ok = await send_email(
                email,
                subject or rendered_subject,
                body,
                sender_name=self.es.sender_name,
                reply_to=self.es.reply_to,
            )
            if ok:
                self.counts.sent += 1
            else:
                self.counts.failed += 1


# ────────────────────────────────────────────────────────────────────────────
# Push texts (the email renderers live in backend/email.py)
# ────────────────────────────────────────────────────────────────────────────


def push_started(lang: str) -> str:
    return _tx(
        lang,
        "The tournament has started. Tap to see your matches.",
        "El torneo ha comenzado. Toca para ver tus partidos.",
        "Турнир начат. Нажмите, чтобы открыть свои матчи.",
    )


def push_results(lang: str, rank: int, total: int) -> str:
    return _tx(
        lang,
        f"Final results are in: you finished {rank} of {total}.",
        f"Resultados finales: terminaste en el puesto {rank} de {total}.",
        f"Итоги турнира: ваше место {rank} из {total}.",
    )


def push_next_round(lang: str, round_number: int, matches_info: list[dict]) -> str:
    """One line per match: opponents and court, or who a bye team waits for."""
    parts: list[str] = []
    for m in matches_info:
        if m.get("rest"):
            parts.append(rest_text(lang, m.get("court", "")))
            continue
        if m.get("bye") or not m.get("opponents"):
            waiting = m.get("waiting_for", "")
            parts.append(
                _tx(lang, f"Next opponent: {waiting}", f"Próximo rival: {waiting}", f"Следующий соперник: {waiting}")
                if waiting
                else _tx(
                    lang,
                    "Your next opponent is to be determined",
                    "Tu próximo rival está por definirse",
                    "Следующий соперник пока не определён",
                )
            )
            continue
        text = f"vs {m.get('opponents', '')}"
        if m.get("new_partner"):
            text = _tx(
                lang,
                f"With {m['teammates']} (new partner) vs {m['opponents']}",
                f"Con {m['teammates']} (nueva pareja) vs {m['opponents']}",
                f"Новый партнёр: {m['teammates']}, соперники: {m['opponents']}",
            )
        elif m.get("teammates"):
            text = _tx(
                lang,
                f"With {m['teammates']} vs {m['opponents']}",
                f"Con {m['teammates']} vs {m['opponents']}",
                f"Партнёр: {m['teammates']}, соперники: {m['opponents']}",
            )
        if m.get("court"):
            court = str(m["court"])
            # "Court 2" already says what it is; a bare "2" or "B" does not.
            named = len(court) > 3
            word_es = "pista" if m.get("pozo") else "cancha"
            text += f", {court}" if named else _tx(lang, f", court {court}", f", {word_es} {court}", f", корт {court}")
        parts.append(text)
    labels = {m.get("round_label", "") for m in matches_info}
    label = labels.pop() if len(labels) == 1 else ""
    label = label or _tx(lang, f"Round {round_number}", f"Ronda {round_number}", f"Раунд {round_number}")
    return f"{label}: " + "; ".join(parts)
