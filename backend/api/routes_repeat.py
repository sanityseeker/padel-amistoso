"""
Repeat an event: a new lobby or tournament with the settings of an old one.

A lobby is copied on the server. A tournament cannot exist without players, so the organizer's
create form is prefilled from ``repeat-settings`` and, after the create, ``copy-settings`` adds
what the form does not hold. Players, teams, strengths and payment rows are never copied.
"""

from __future__ import annotations

import copy
import json
import secrets
import sqlite3
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth.deps import get_current_user, require_not_demo
from ..auth.models import User
from ..models import Sport, TournamentType
from ..tournaments.mexicano.league import LeagueConfig
from . import payments_store, state
from .db import (
    add_co_editor,
    add_registration_co_editor,
    get_co_editors,
    get_db,
    get_registration_co_editors,
)
from .event_time import EventDetails, apply_event_patch
from .helpers import _is_editor, _require_club_join_access, _require_editor_access, is_league
from .routes_registration import (
    _client_ip,
    _create_rate_limiter,
    _get_registration,
    _next_registration_id,
    _reg_id_allocation_lock,
    _require_registration_editor,
)
from .routes_round_timer import load_timer
from .routes_workspace import _is_owner_or_admin
from .schemas import (
    CopySettingsRequest,
    MexicanoOptions,
    RepeatRegistrationRequest,
    RepeatSettings,
)
from .state import _tournaments, save_tournament

router = APIRouter(prefix="/api", tags=["repeat"])

_JOIN_CODE_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
_JOIN_CODE_LENGTH = 6


def _new_join_code() -> str:
    return "".join(secrets.choice(_JOIN_CODE_ALPHABET) for _ in range(_JOIN_CODE_LENGTH))


def _open_season(conn: sqlite3.Connection, season_id: str | None) -> str | None:
    """*season_id* when that season is not archived, else ``None``."""
    if not season_id:
        return None
    row = conn.execute("SELECT active FROM seasons WHERE id = ?", (season_id,)).fetchone()
    return season_id if row and row["active"] else None


@router.post("/registrations/{rid}/repeat")
async def repeat_registration(
    rid: str, req: RepeatRegistrationRequest, request: Request, user: User = Depends(require_not_demo)
) -> dict:
    """Open a new lobby with the settings of *rid*. The old date is never copied."""
    source = _get_registration(rid)
    _require_registration_editor(source, user)
    client_ip = _client_ip(request)
    _create_rate_limiter.check(client_ip, "Too many registration creation attempts — try again later")
    _create_rate_limiter.record(client_ip)
    # A club changes the ratings, so losing access refuses the copy instead of dropping the club.
    _require_club_join_access(source.get("club_id"), user)

    # Zone and place come from the source; the times only from the request.
    event = apply_event_patch(EventDetails(timezone=source.get("timezone"), location=source.get("location")), req)
    name = (req.name or "").strip() or source["name"]
    payment_raw = source.get("payment_settings")
    if payment_raw:
        settings = payments_store.parse_payment_settings(payment_raw)
        payment_raw = json.dumps(settings.model_copy(update={"due_at": None}).model_dump())

    async with _reg_id_allocation_lock:
        new_id = _next_registration_id()
        with get_db() as conn:
            columns = {
                "id": new_id,
                "name": name,
                "owner": user.username,
                "open": 1,
                # A restricted sign-up stays restricted, with a code nobody has yet.
                "join_code": _new_join_code() if source.get("join_code") else None,
                "sport": source.get("sport"),
                "questions": source.get("questions"),
                "description": source.get("description"),
                "message": source.get("message"),
                "listed": source.get("listed"),
                "auto_send_email": source.get("auto_send_email"),
                "email_requirement": source.get("email_requirement"),
                "participant_filter": source.get("participant_filter"),
                "email_settings": source.get("email_settings"),
                "community_id": source.get("community_id"),
                "club_id": source.get("club_id"),
                "season_id": _open_season(conn, source.get("season_id")),
                "max_players": source.get("max_players"),
                # The switch only; pairs belong to the old lobby's players.
                "partner_signup": source.get("partner_signup"),
                "payment_settings": payment_raw,
                "created_at": datetime.now(timezone.utc).isoformat(),
                **event.model_dump(),
                # Kept without a date too: the next date is entered in the same zone.
                "timezone": event.timezone or source.get("timezone"),
            }
            conn.execute(
                f"INSERT INTO registrations ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",  # noqa: S608
                list(columns.values()),
            )

    for username in [source["owner"], *get_registration_co_editors(source["id"])]:
        if username != user.username:
            add_registration_co_editor(new_id, username)
    return {"id": new_id, "name": name}


@router.get("/tournaments/{tid}/repeat-settings", response_model=RepeatSettings)
def get_repeat_settings(tid: str, user: User = Depends(get_current_user)) -> RepeatSettings:
    """The create-form settings of a tournament, without any player, team or strength."""
    _require_editor_access(tid, user)
    data = _tournaments[tid]
    t = data.get("tournament")
    with get_db() as conn:
        season_id = _open_season(conn, data.get("season_id"))
    event = EventDetails.from_row(data)
    courts = [court.name for court in getattr(t, "courts", [])]
    values: dict = {
        "name": data["name"],
        "type": data["type"],
        "league": is_league(t),
        "sport": data.get("sport", Sport.PADEL),
        "community_id": data.get("community_id", "open"),
        "club_id": data.get("club_id"),
        "season_id": season_id,
        "public": data.get("public", True),
        "assign_courts": data.get("assign_courts", bool(courts)),
        "court_names": courts,
        "team_mode": getattr(t, "team_mode", False),
        "timezone": event.timezone,
        "location": event.location,
        "starts_at": event.starts_at,
        "ends_at": event.ends_at,
    }
    if data["type"] == TournamentType.GROUP_PLAYOFF:
        groups = [group.name for group in getattr(t, "groups", [])]
        values.update(
            num_groups=getattr(t, "num_groups", 2),
            group_names=groups or getattr(t, "group_names", []),
            group_courts=getattr(t, "group_courts", {}),
            top_per_group=getattr(t, "top_per_group", 2),
            double_elimination=getattr(t, "double_elimination", False),
        )
    elif data["type"] == TournamentType.PLAYOFF:
        values.update(
            double_elimination=getattr(t, "double_elimination", False),
            espejo=getattr(t, "espejo", False),
            num_winners=getattr(t, "num_winners", 1),
            third_place=getattr(t, "third_place", False),
            bracket_courts=getattr(t, "bracket_courts", {}),
        )
    elif data["type"] == TournamentType.POZO:
        timer = load_timer(tid)
        values.update(
            assign_courts=True,
            num_rounds=t.num_rounds,
            unit=t.unit,
            shuffle_every=t.shuffle_every,
            first_round=t.first_round,
            has_team_roster=bool(t.team_roster),
            time_limit_minutes=t.time_limit_minutes,
            round_timer_minutes=timer.minutes if timer else None,
        )
    else:
        for name, field in MexicanoOptions.model_fields.items():
            values[name] = getattr(t, name, field.default)
        values["num_rounds"] = getattr(t, "num_rounds", 8)
        values["total_points_per_match"] = getattr(t, "total_points_per_match", 32)
        if is_league(t):
            values["league_config"] = getattr(t, "league_config", None) or LeagueConfig()
    return RepeatSettings(**values)


@router.post("/tournaments/{tid}/copy-settings")
async def copy_settings(tid: str, req: CopySettingsRequest, user: User = Depends(require_not_demo)) -> dict:
    """Copy TV, email and payment settings and co-editors from another tournament.

    The caller must edit both: the payment instructions can hold bank details. Never copied:
    announcements, notes, the alias, the players and their payments.
    """
    _require_editor_access(req.source_id, user)
    _require_editor_access(tid, user)
    if req.source_id == tid:
        raise HTTPException(400, "Choose another tournament to copy from.")
    async with state.get_tournament_lock(tid):
        data = _tournaments.get(tid)
        source = _tournaments.get(req.source_id)
        if data is None or source is None or not _is_editor(tid, user):
            raise HTTPException(404, "Tournament not found")
        tv_settings = copy.deepcopy(source.get("tv_settings"))
        if tv_settings and tv_settings.get("highlight_places_by_group"):
            groups = {g.name for g in getattr(data.get("tournament"), "groups", None) or []}
            tv_settings["highlight_places_by_group"] = {
                name: places for name, places in tv_settings["highlight_places_by_group"].items() if name in groups
            }
        data["tv_settings"] = tv_settings
        data["email_settings"] = copy.deepcopy(source.get("email_settings"))
        await save_tournament(tid)

    payment = payments_store.get_tournament_payment_settings(req.source_id)
    payments_store.set_tournament_payment_settings(tid, payment.model_copy(update={"due_at": None}))

    # Sharing is for owners: a co-editor's copy does not spread access.
    if _is_owner_or_admin(tid, user) and _is_owner_or_admin(req.source_id, user):
        for username in get_co_editors(req.source_id):
            if username != user.username:
                add_co_editor(tid, username)
    return {"ok": True}
