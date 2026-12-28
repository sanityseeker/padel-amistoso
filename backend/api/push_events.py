"""
Player notifications for tournament events.

High-level functions that translate tournament events into push notifications.
Each function extracts the relevant player IDs and dispatches non-blocking
push messages via :mod:`backend.api.push`.

The tournament's notification settings pick the method of each alert: push, email, both
or not sent at all (:func:`_send_alert`).

Design:
- Functions are fire-and-forget — they never raise or block.
- All functions accept the tournament data dict so they can resolve player names
  and tournament names without additional DB lookups.
- Intended to be called from route handlers **after** ``_save_tournament()``
  so the persisted state is consistent with the notification content.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from ..email import (
    OutgoingEmail,
    ScoreEmailReason,
    _tx,
    render_event_reminder_email,
    render_next_round_email,
    render_score_email,
    render_tournament_finished_email,
    render_tournament_message_email,
    send_emails_background,
)
from ..models import Match, MatchStatus
from ..tournaments.pozo import PozoTournament
from .player_delivery import (
    alert_channels,
    hub_event_url,
    hub_lobby_url,
    match_info_by_player,
    player_url,
    pozo_info_by_player,
    push_next_round,
)
from . import player_secret_store
from .calendar_file import calendar_link
from .event_time import EventDetails, format_when
from .push import hub_player_ids, push_ttl, send_push_to_players, send_push_to_profile, send_push_to_tournament
from .schemas import AlertKind

logger = logging.getLogger(__name__)


def _match_player_ids(match: Match) -> set[str]:
    """Extract all player IDs from both teams of a match."""
    ids: set[str] = set()
    for p in match.team1:
        if p.id:
            ids.add(p.id)
    for p in match.team2:
        if p.id:
            ids.add(p.id)
    return ids


def _opponent_player_ids(match: Match, submitter_id: str) -> set[str]:
    """Return player IDs on the opposite team from *submitter_id*."""
    submitter_team1 = any(p.id == submitter_id for p in match.team1)
    opponents = match.team2 if submitter_team1 else match.team1
    return {p.id for p in opponents if p.id}


def _tv_url(tid: str, alias: str | None) -> str:
    """Build the TV page URL for a tournament."""
    slug = alias or tid
    return f"/tv/{slug}"


_ANNOUNCEMENT_PUSH_CHARS = 140
_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")
_MD_LINK_PARTS = re.compile(r"(\[[^\]]*\]\([^)]*\))")
_MD_LINE_PREFIX = re.compile(r"^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)", re.MULTILINE)
_MD_FENCE = re.compile(r"^\s*(```|~~~).*$", re.MULTILINE)
_MD_EMPHASIS = re.compile(r"(\*{1,3}|_{1,3}|~~|`+)")
_HTML_TAG = re.compile(r"<[^>]+>")


def _strip_markdown(text: str, link: str) -> str:
    """Remove Markdown marks line by line. *link* is the replacement for ``[text](url)``."""
    plain = _MD_FENCE.sub("", text)
    plain = _MD_IMAGE.sub(r"\1", plain)
    plain = _MD_LINE_PREFIX.sub("", plain)
    plain = _HTML_TAG.sub("", plain)
    # Links last, so that marks such as "_" inside an address are kept.
    parts = _MD_LINK_PARTS.split(plain)
    return "".join(_MD_LINK.sub(link, p) if n % 2 else _MD_EMPHASIS.sub("", p) for n, p in enumerate(parts))


def markdown_to_plain(text: str, limit: int = _ANNOUNCEMENT_PUSH_CHARS) -> str:
    """Reduce Markdown to one line of plain text for a notification body, cut at *limit* characters."""
    plain = " ".join(_MD_EMPHASIS.sub("", _strip_markdown(text, r"\1")).split())
    if len(plain) > limit:
        plain = plain[: limit - 1].rstrip() + "…"
    return plain


def markdown_to_email_text(text: str) -> str:
    """Markdown as plain text for an email: line breaks stay, and links show their address."""
    return _strip_markdown(text, r"\1 (\2)").strip()


# ────────────────────────────────────────────────────────────────────────────
# Sending: push and/or email, per the notification settings
# ────────────────────────────────────────────────────────────────────────────


def _send_alert(
    tid: str,
    data: dict,
    kind: AlertKind,
    player_ids: set[str] | None,
    *,
    body: str,
    tag: str,
    render_email: Callable[[str, dict], tuple[str, str]],
    url: str | None = None,
    body_in: Callable[[str, str], str] | None = None,
) -> None:
    """Send an alert to *player_ids* (``None``: everyone) by the method set for *kind*.

    ``render_email`` gets a player id and that player's login record and returns
    ``(subject, html)``. ``body_in`` gets a player id and their language and returns the push text
    (*body* is the English one). Without *url* a player with a Hub account lands on the event page
    in the Hub, the others on the TV page. Emails go out in the background as one batch. A failure there is
    logged: it must never fail the request that triggered the alert.
    """
    channels = alert_channels(tid, data, kind, player_ids)
    if channels.push:
        hub = set() if url else hub_player_ids(tid)
        secrets = player_secret_store.get_secrets_for_tournament(tid) if body_in else {}
        alias = data.get("alias")
        message = {
            "tournament_id": tid,
            "title": data.get("name", "Tournament"),
            "body": body,
            "url": url or _tv_url(tid, alias),
            "tag": tag,
            "ttl": push_ttl(data),
            "url_for": None if url else (lambda pid: player_url(tid, alias, hub, pid)),
            "body_for": (lambda pid: body_in(pid, secrets.get(pid, {}).get("lang") or "en")) if body_in else None,
        }
        if player_ids is None:
            send_push_to_tournament(**message)
        else:
            send_push_to_players(player_ids=player_ids, **message)
    if not channels.email_to:
        return
    try:
        emails: list[OutgoingEmail] = []
        for pid, info in channels.email_to.items():
            subject, html = render_email(pid, info)
            emails.append(
                OutgoingEmail(
                    to=info["email"],
                    subject=subject,
                    html_body=html,
                    sender_name=channels.settings.sender_name,
                    reply_to=channels.settings.reply_to,
                )
            )
        send_emails_background(emails)
    except Exception:  # noqa: BLE001 - an alert email must never fail the request
        logger.exception("Failed to email a player alert in %s", tid)


def _email_context(tid: str, data: dict, info: dict) -> dict[str, str | None]:
    """The arguments every player email template takes."""
    return {
        "tournament_name": data.get("name", "Tournament"),
        "player_name": info["name"],
        "token": info["token"],
        "tournament_id": tid,
        "tournament_alias": data.get("alias"),
        "reply_to": (data.get("email_settings") or {}).get("reply_to", ""),
        "lang": info.get("lang", "en"),
    }


# ────────────────────────────────────────────────────────────────────────────
# Event: the tournament is tomorrow (sent by event_reminders.py)
# ────────────────────────────────────────────────────────────────────────────


def push_event_reminder(lang: str, when: str, location: str, changed: bool) -> str:
    lead = (
        _tx(lang, "New time", "Nuevo horario", "Новое время") if changed else _tx(lang, "Tomorrow", "Mañana", "Завтра")
    )
    text = f"{lead}: {when}"
    return f"{text}, {location}" if location else text


def notify_event_reminder(tid: str, data: dict, player_ids: set[str], changed: set[str]) -> None:
    """Remind *player_ids* of the start. Those in *changed* were reminded of another time before."""
    details = EventDetails.from_row(data)
    location = details.location or ""

    def render(pid: str, info: dict) -> tuple[str, str]:
        lang = info.get("lang") or "en"
        slug = data.get("alias") or tid
        return render_event_reminder_email(
            event_name=data.get("name", "Tournament"),
            player_name=info["name"],
            when=format_when(details, lang),
            location=location,
            calendar_url=calendar_link("tournaments", tid),
            open_path=f"/tv/{slug}?player_token={info['token']}",
            changed=pid in changed,
            reply_to=(data.get("email_settings") or {}).get("reply_to", ""),
            lang=lang,
        )

    _send_alert(
        tid,
        data,
        "event_reminder",
        player_ids,
        body=push_event_reminder("en", format_when(details, "en"), location, False),
        tag=f"{tid}-event-reminder",
        render_email=render,
        body_in=lambda pid, lang: push_event_reminder(lang, format_when(details, lang), location, pid in changed),
    )


# ────────────────────────────────────────────────────────────────────────────
# Event: new round / matches ready
# ────────────────────────────────────────────────────────────────────────────


def notify_matches_ready(tid: str, data: dict, matches: list[Match]) -> None:
    """Tell all players in the given matches that their match is ready.

    Called after admin generates a new round (Mexicano, Pozo) or starts playoffs
    (Group+Playoff, Mexicano, Playoff, Pozo). A new Pozo round also tells the resting
    players, so *matches* must then be the whole round. Each player gets one alert.
    """
    if not matches:
        return
    if (data.get("tv_settings") or {}).get("hide_schedule", False):
        return

    open_matches = [m for m in matches if m.status != MatchStatus.COMPLETED]
    if not open_matches:
        return
    tournament = data.get("tournament")
    secrets = player_secret_store.get_secrets_for_tournament(tid)
    if isinstance(tournament, PozoTournament):
        infos = pozo_info_by_player(tournament, open_matches, secrets)
        player_ids = set(infos)
    else:
        infos = match_info_by_player(open_matches, secrets)
        player_ids = set().union(*(_match_player_ids(m) for m in open_matches))

    if not player_ids:
        return

    def render_email(pid: str, info: dict) -> tuple[str, str]:
        mine = infos[pid]
        return render_next_round_email(
            round_number=mine[0]["round_number"], matches_info=mine, **_email_context(tid, data, info)
        )

    _send_alert(
        tid,
        data,
        "match_ready",
        player_ids,
        body="Your match is ready. Tap to see your court and opponents.",
        tag=f"{tid}-match-ready",
        render_email=render_email,
        body_in=lambda pid, lang: push_next_round(lang, infos[pid][0]["round_number"], infos[pid]),
    )


# ────────────────────────────────────────────────────────────────────────────
# Event: score submitted by opponent (needs your review)
# ────────────────────────────────────────────────────────────────────────────


def _score_email(
    tid: str, data: dict, match: Match, reason: ScoreEmailReason
) -> Callable[[str, dict], tuple[str, str]]:
    """Email renderer for news about a score, with the score as it is now."""
    disputed = reason == "disputed"
    sets = match.dispute_sets if disputed else match.sets
    total = match.dispute_score if disputed else match.score
    if sets:
        score_text = ", ".join(f"{s[0]}–{s[1]}" for s in sets)
    else:
        score_text = f"{total[0]}–{total[1]}" if total else ""
    team1 = " & ".join(p.name for p in match.team1)
    team2 = " & ".join(p.name for p in match.team2)

    def render(_pid: str, info: dict) -> tuple[str, str]:
        return render_score_email(
            team1=team1, team2=team2, score_text=score_text, reason=reason, **_email_context(tid, data, info)
        )

    return render


def notify_score_submitted(tid: str, data: dict, match: Match, submitter_id: str) -> None:
    """Tell the opposing team that a score waits for their review.

    Called after a player submits a score that requires confirmation.
    """
    opponents = _opponent_player_ids(match, submitter_id)
    if not opponents:
        return

    score_text = f"{match.score[0]}–{match.score[1]}" if match.score else ""
    _send_alert(
        tid,
        data,
        "score_review",
        opponents,
        body=f"Score submitted ({score_text}) — tap to review.",
        body_in=lambda _pid, lang: _tx(
            lang,
            f"Score submitted ({score_text}). Tap to review.",
            f"Resultado enviado ({score_text}). Toca para revisarlo.",
            f"Счёт отправлен ({score_text}). Нажмите, чтобы проверить.",
        ),
        tag=f"{tid}-score-{match.id}",
        render_email=_score_email(tid, data, match, "review"),
    )


def notify_score_accepted(tid: str, data: dict, match: Match, accepter_id: str) -> None:
    """Tell the submitting team that their score was accepted."""
    submitter_team_ids = _opponent_player_ids(match, accepter_id)
    if not submitter_team_ids:
        return

    _send_alert(
        tid,
        data,
        "score_confirmed",
        submitter_team_ids,
        body="Your score has been confirmed!",
        body_in=lambda _pid, lang: _tx(
            lang, "Your score is confirmed.", "Tu resultado está confirmado.", "Ваш счёт подтверждён."
        ),
        tag=f"{tid}-score-{match.id}",
        render_email=_score_email(tid, data, match, "confirmed"),
    )


def notify_score_disputed(tid: str, data: dict, match: Match, disputer_id: str) -> None:
    """Tell the submitting team that the opponents propose a different score."""
    submitter_team_ids = _opponent_player_ids(match, disputer_id)
    if not submitter_team_ids:
        return

    _send_alert(
        tid,
        data,
        "score_disputed",
        submitter_team_ids,
        body="Your opponent proposes a different score. Tap to review.",
        body_in=lambda _pid, lang: _tx(
            lang,
            "Your opponent proposes a different score. Tap to review.",
            "Tu rival propone otro resultado. Toca para revisarlo.",
            "Соперник предлагает другой счёт. Нажмите, чтобы проверить.",
        ),
        tag=f"{tid}-score-{match.id}",
        render_email=_score_email(tid, data, match, "disputed"),
    )


# ────────────────────────────────────────────────────────────────────────────
# Event: tournament finished
# ────────────────────────────────────────────────────────────────────────────


def notify_winners(tid: str, data: dict, winner_teams: list[list[str]] | list[str]) -> None:
    """Tell every player that the tournament is finished and who won.

    *winner_teams* is a list of teams (each a list of player names).  A flat
    list of names is treated as a single team (legacy ``notify_champion`` form).
    """
    teams: list[list[str]]
    if winner_teams and isinstance(winner_teams[0], str):
        teams = [list(winner_teams)]  # type: ignore[arg-type]
    else:
        teams = [list(t) for t in winner_teams]  # type: ignore[union-attr]
    if len(teams) > 1:
        body = "Tournament finished! Winners: " + "; ".join(" & ".join(t) for t in teams)
    else:
        champ = " & ".join(teams[0]) if teams and teams[0] else "the champions"
        body = f"Tournament finished! Champion: {champ}"
    winners = [" & ".join(t) for t in teams if t]

    def render_email(_pid: str, info: dict) -> tuple[str, str]:
        return render_tournament_finished_email(winners=winners, **_email_context(tid, data, info))

    _send_alert(tid, data, "finished", None, body=body, tag=f"{tid}-champion", render_email=render_email)


def notify_champion(tid: str, data: dict, champion_names: list[str]) -> None:
    """Tell every player about a single champion (wrapper around :func:`notify_winners`)."""
    notify_winners(tid, data, [list(champion_names)] if champion_names else [])


# ────────────────────────────────────────────────────────────────────────────
# Event: organizer announcement
# ────────────────────────────────────────────────────────────────────────────


def notify_announcement(tid: str, data: dict, announcement_id: str, text: str) -> None:
    """Send a new organizer announcement to every player of the tournament.

    The notification opens the Player Hub event page, where the announcement is listed;
    the body is the announcement as plain text, cut to about 140 characters. The email has
    the whole text.
    """
    body = markdown_to_plain(text)
    if not body:
        return
    message = markdown_to_email_text(text)

    def render_email(_pid: str, info: dict) -> tuple[str, str]:
        return render_tournament_message_email(message=message, **_email_context(tid, data, info))

    _send_alert(
        tid,
        data,
        "announcement",
        None,
        body=body,
        tag=f"{tid}-announcement-{announcement_id}",
        render_email=render_email,
        url=hub_event_url(tid),
    )


# ────────────────────────────────────────────────────────────────────────────
# Event: the organizer confirmed a payment
# ────────────────────────────────────────────────────────────────────────────


def _payment_confirmed_text(lang: str) -> str:
    return _tx(
        lang,
        "The organizer confirmed your payment.",
        "El organizador ha confirmado tu pago.",
        "Организатор подтвердил вашу оплату.",
    )


def notify_payment_confirmed(tid: str, data: dict, player_id: str) -> None:
    """Tell a player that the organizer marked their entry fee as paid."""

    def render_email(_pid: str, info: dict) -> tuple[str, str]:
        message = _payment_confirmed_text(info.get("lang") or "en")
        return render_tournament_message_email(message=message, **_email_context(tid, data, info))

    _send_alert(
        tid,
        data,
        "payment_confirmed",
        {player_id},
        body=_payment_confirmed_text("en"),
        body_in=lambda _pid, lang: _payment_confirmed_text(lang),
        tag=f"{tid}-payment",
        render_email=render_email,
    )


def notify_lobby_payment_confirmed(rid: str, name: str, profile_id: str, lang: str) -> None:
    """The same for a registration lobby, which can only reach Hub players with notifications on."""
    send_push_to_profile(
        profile_id, title=name, body=_payment_confirmed_text(lang), url=hub_lobby_url(rid), tag=f"{rid}-payment"
    )
