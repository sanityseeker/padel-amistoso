"""
Tournament CRUD routes — list, delete, and TV settings for tournaments.
"""

from __future__ import annotations

import asyncio

import json
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..auth.deps import get_current_user, get_current_user_optional, require_not_demo
from ..auth.models import User, UserRole
from ..email import (
    _tx,
    is_configured as email_is_configured,
    is_valid_email,
    render_next_round_email,
    render_tournament_message_email,
    render_tournament_results_email,
    render_tournament_started_email,
    send_email,
)
from ..models import GPPhase, MatchStatus, PozoPhase, Sport
from ..tournaments.playoff import bracket_matches
from ..tournaments.pozo import PozoTournament
from .calendar_file import calendar_response
from .event_time import EventDetails, apply_event_patch
from .helpers import (
    _find_match_full,
    _require_club_join_access,
    _require_editor_access,
    _require_owner_or_admin,
    is_league,
    player_visible_matches,
    get_scope_branding as _get_tournament_branding,
    revalidate_scope_for_community,
)
from .db import get_db, get_shared_tournament_ids
from .player_secret_store import (
    delete_secrets_for_tournament,
    extract_history_stats,
    store_playoff_results,
    extract_partner_rival_stats,
    get_secrets_for_tournament,
)
from .player_delivery import (
    PlayerDelivery,
    any_channel_configured,
    ensure_can_send,
    email_settings_of,
    match_info_by_player,
    pozo_info_by_player,
    push_next_round,
    push_results,
    push_started,
)
from .push import is_push_available, subscribed_player_ids
from .rate_limit import BoundedRateLimiter
from .schemas import (
    EventDetailsIn,
    EventDetailsOut,
    TournamentEmailSettings,
    TournamentEmailSettingsOut,
    TournamentEmailSettingsRequest,
    SetAliasRequest,
    SetCommunityRequest,
    SetMatchCommentRequest,
    SetPublicRequest,
    TournamentMessageRequest,
    TournamentNotes,
    TournamentNotesRequest,
    TvSettings,
    TvSettingsRequest,
)
from . import state
from .state import _delete_tournament, _tournaments, save_tournament
from .club_elo import (
    deferred_club_elo,
    elo_scope,
    get_starting_ratings,
    recompute_club_elo,
    start_tournament_from_club_ratings,
)
from .elo_integration import elo_recalculate_tournament, expand_composite_sides
from .community_elo import all_communities, replay_communities, replay_community
from .elo_store import delete_tournament_elos
from .leaderboard_cache import etag_for, get_mini_card_cached, invalidate_cards_after_scope_change
from .player_card import HISTORY_DEFAULT_LIMIT, HISTORY_HARD_CAP
from .tournament_card import build_tournament_player_card
from .routes_announcements import list_announcements
from .routes_admin_players import (
    _purge_profile_record,
    list_ghost_profiles_for_tournament,
)


router = APIRouter(prefix="/api/tournaments", tags=["tournaments"])

_notify_rate_limiter = BoundedRateLimiter(max_attempts=10, window_seconds=60, max_tracked_ips=4096)
_email_send_rate_limiter = BoundedRateLimiter(max_attempts=30, window_seconds=60, max_tracked_ips=4096)


@router.get("")
async def list_tournaments(current_user: User | None = Depends(get_current_user_optional)) -> list[dict]:
    """Return a list of tournaments visible to the caller.

    - **Admin**: all tournaments.
    - **Authenticated user**: only their own tournaments.
    - **Guest (unauthenticated)**: only publicly listed tournaments (``public=True``).
    """
    out = []
    branding_cache: dict[tuple[str, str | None], dict[str, str | None]] = {}
    shared_ids: set[str] = set()
    if current_user is not None and current_user.role != UserRole.ADMIN:
        shared_ids = set(get_shared_tournament_ids(current_user.username))
    # A snapshot: sync routes run in worker threads and can add a tournament while this loop runs.
    for tid, data in list(_tournaments.items()):
        # Visibility filter
        if current_user is None:
            if not data.get("public", True):
                continue
        elif current_user.role != UserRole.ADMIN:
            is_owner = data.get("owner") == current_user.username
            if not is_owner and tid not in shared_ids:
                continue

        t = data.get("tournament")
        community_id = data.get("community_id", "open")
        club_id = data.get("club_id")
        branding = _get_tournament_branding(community_id, club_id, branding_cache)
        out.append(
            {
                "id": tid,
                "name": data["name"],
                "type": data["type"],
                "league": is_league(t),
                "alias": data.get("alias"),
                "team_mode": t.team_mode if t else False,
                "has_team_roster": bool(t.team_roster) if t and hasattr(t, "team_roster") else False,
                "phase": t.phase if t else GPPhase.SETUP,
                "owner": data.get("owner"),
                "public": data.get("public", True),
                "sport": data.get("sport", Sport.PADEL),
                "shared": current_user is not None and tid in shared_ids,
                "community_id": community_id,
                "created_at": data.get("created_at", ""),
                "season_id": data.get("season_id"),
                "club_id": club_id,
                "club_logo_url": branding["club_logo_url"],
                "community_name": branding["community_name"],
                "club_name": branding["club_name"],
                **EventDetails.from_row(data).model_dump(),
            }
        )
    # Sort by created_at descending (newest first); empty strings sort last.
    out.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return out


@router.patch("/{tid}/event-details", response_model=EventDetailsOut)
async def update_event_details(
    tid: str, req: EventDetailsIn, user: User = Depends(get_current_user)
) -> EventDetailsOut:
    """Set the date, time and place. An absent field keeps the value, ``null`` clears it."""
    _require_editor_access(tid, user)
    async with state.get_tournament_lock(tid):
        data = _tournaments.get(tid)
        if data is None:
            raise HTTPException(404, "Tournament not found")
        event = apply_event_patch(EventDetails.from_row(data), req)
        data.update(event.model_dump())
        await save_tournament(tid)
    return EventDetailsOut(**event.model_dump())


@router.patch("/{tid}/community")
async def set_tournament_community(tid: str, req: SetCommunityRequest, user: User = Depends(get_current_user)) -> dict:
    """Reassign a tournament to a different community.

    Auto-clears ``club_id`` and ``season_id`` when they belong to a different
    community (clubs and seasons are community-scoped). Returns the resulting
    scope so the caller can reflect any cleared fields in the UI.
    """
    _require_owner_or_admin(tid, user)
    async with state.get_tournament_lock(tid):
        if tid not in _tournaments:
            raise HTTPException(404, "Tournament not found")
        new_community_id = req.community_id
        existing_club_id = _tournaments[tid].get("club_id")
        existing_season_id = _tournaments[tid].get("season_id")

        # Validate referenced club / season still belong to the new community.
        with get_db() as conn:
            existing_club_id, existing_season_id = revalidate_scope_for_community(
                conn, new_community_id, existing_club_id, existing_season_id
            )

        old_community_id = _tournaments[tid].get("community_id") or "open"
        _tournaments[tid]["community_id"] = new_community_id
        _tournaments[tid]["club_id"] = existing_club_id
        _tournaments[tid]["season_id"] = existing_season_id
        await save_tournament(tid)
        # The tournament's matches leave one community chain and join the other.
        await asyncio.to_thread(replay_communities, {old_community_id, new_community_id or "open"})
    invalidate_cards_after_scope_change()
    return {
        "ok": True,
        "community_id": new_community_id,
        "club_id": existing_club_id,
        "season_id": existing_season_id,
    }


@router.get("/{tournament_id}/ghost-profiles")
async def list_tournament_ghost_profiles(tournament_id: str, user: User = Depends(get_current_user)) -> dict:
    """Return ghost Player Hub profiles linked to this tournament.

    Used by the admin UI to ask the operator whether to also purge them
    when the tournament itself is deleted.
    """
    _require_owner_or_admin(tournament_id, user)
    if tournament_id not in _tournaments:
        raise HTTPException(404, "Tournament not found")
    ghosts = list_ghost_profiles_for_tournament(tournament_id)
    return {"count": len(ghosts), "profiles": ghosts}


@router.delete("/{tournament_id}")
async def delete_tournament(
    tournament_id: str,
    user: User = Depends(get_current_user),
    purge_ghosts: bool = False,
) -> dict:
    _require_owner_or_admin(tournament_id, user)

    def _delete_blocking() -> list[str]:
        t_data = _tournaments[tournament_id]
        entity_name = t_data.get("name", "")
        player_stats = extract_history_stats(t_data)
        ghost_ids: list[str] = []
        if purge_ghosts:
            ghost_ids = [g["id"] for g in list_ghost_profiles_for_tournament(tournament_id)]
        # Snapshot history while player_secrets rows still exist — deleting
        # the tournament first would leave this querying an already-empty
        # table, silently dropping every participant's history (linked or
        # not) instead of preserving it durably in player_history.
        delete_secrets_for_tournament(
            tournament_id,
            entity_name=entity_name,
            player_stats=player_stats,
            sport=t_data.get("sport", Sport.PADEL),
            partner_rival_stats=extract_partner_rival_stats(t_data),
            club_id=t_data.get("club_id"),
            community_id=t_data.get("community_id", "open"),
        )
        # Claimed participations have no secret left, so the call above does not reach their rows.
        store_playoff_results(tournament_id, player_stats)
        del _tournaments[tournament_id]
        _delete_tournament(tournament_id)
        delete_tournament_elos(tournament_id)
        # Later matches of the community (and its clubs) were rated against this tournament's results.
        replay_community(t_data.get("community_id") or "open")
        if t_data.get("club_id"):
            recompute_club_elo(t_data["club_id"])
        purged: list[str] = []
        if purge_ghosts and ghost_ids:
            # ``_delete_tournament`` already wiped ``player_secrets`` rows
            # for this tournament, so we cleanly purge the ghost profile
            # rows themselves (history, club/community ELO, profile row).
            with get_db() as conn:
                for gid in ghost_ids:
                    row = conn.execute(
                        "SELECT 1 FROM player_profiles WHERE id = ? AND is_ghost = 1",
                        (gid,),
                    ).fetchone()
                    if row is None:
                        continue
                    _purge_profile_record(conn, gid, is_ghost=True)
                    purged.append(gid)
        return purged

    async with state.get_tournament_lock(tournament_id):
        if tournament_id not in _tournaments:
            raise HTTPException(404, "Tournament not found")
        # History snapshot + secrets/ELO deletion is a long chain of SQLite
        # work — run it off the event loop so it can't stall other clients.
        purged = await asyncio.to_thread(_delete_blocking)
    return {"ok": True, "ghosts_purged": len(purged)}


@router.get("/{tid}/calendar.ics")
def get_tournament_calendar(tid: str, request: Request) -> Response:
    """The calendar file of a dated tournament (by id or alias), for anyone who can open its page."""
    if tid not in _tournaments:
        tid = next((key for key, data in list(_tournaments.items()) if data.get("alias") == tid), tid)
    data = _tournaments.get(tid)
    if data is None:
        raise HTTPException(404, "Tournament not found")
    return calendar_response(
        request,
        entity_id=tid,
        name=data["name"],
        details=EventDetails.from_row(data),
        page_path=f"/tv/{data.get('alias') or tid}",
    )


@router.get("/{tid}/version")
async def get_tournament_version(tid: str, request: Request) -> Response:
    """Return a counter bumped on every mutation (score recorded, round advanced, etc.).

    The TV display polls this cheaply (~every 2 s) and triggers a full reload
    only when the value changes, enabling \"on-update\" refresh mode.
    Supports conditional GET via ETag / If-None-Match.
    """
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")
    v = state._tournament_versions.get(tid, 0)
    etag = f'"v{v}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304)
    return Response(
        content=json.dumps({"version": v}),
        media_type="application/json",
        headers={"ETag": etag, "Cache-Control": "private, no-cache, max-age=0, must-revalidate"},
    )


@router.get("/{tid}/notes", response_model=TournamentNotes)
def get_tournament_notes(tid: str, user: User = Depends(get_current_user)) -> TournamentNotes:
    """Return the private organizer notepad. Never part of public, TV, player or share output."""
    _require_editor_access(tid, user)
    with get_db() as conn:
        row = conn.execute("SELECT admin_notes FROM tournaments WHERE id = ?", (tid,)).fetchone()
    return TournamentNotes(admin_notes=row["admin_notes"] if row else None)


@router.put("/{tid}/notes", response_model=TournamentNotes)
def update_tournament_notes(
    tid: str, req: TournamentNotesRequest, user: User = Depends(get_current_user)
) -> TournamentNotes:
    """Replace the organizer notepad (a blank text clears it)."""
    _require_editor_access(tid, user)
    notes = req.admin_notes if req.admin_notes.strip() else None
    with get_db() as conn:
        conn.execute("UPDATE tournaments SET admin_notes = ? WHERE id = ?", (notes, tid))
    return TournamentNotes(admin_notes=notes)


@router.get("/{tid}/tv-settings")
async def get_tv_settings(tid: str) -> dict:
    """Return the current TV display settings for a tournament."""
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")
    stored = _tournaments[tid].get("tv_settings")
    settings = TvSettings(**stored) if stored else TvSettings()
    # The organizer's announcements ride along so the TV and the Player Hub event page
    # read them in the request they already make (no extra round trip per view).
    return {**settings.model_dump(), "announcements": [a.model_dump() for a in list_announcements(tid)]}


@router.patch("/{tid}/tv-settings")
async def update_tv_settings(tid: str, req: TvSettingsRequest, user: User = Depends(get_current_user)) -> dict:
    """Partially update TV display settings (only supplied fields are changed)."""
    _require_editor_access(tid, user)
    async with state.get_tournament_lock(tid):
        if tid not in _tournaments:
            raise HTTPException(404, "Tournament not found")
        stored = _tournaments[tid].get("tv_settings")
        current = TvSettings(**stored) if stored else TvSettings()
        patch = req.model_dump(exclude_none=True)
        # Merge score_mode dict instead of replacing it entirely, so the admin
        # can update a single context at a time.
        if "score_mode" in patch:
            merged = {**current.score_mode, **patch.pop("score_mode")}
            patch["score_mode"] = merged
        if "highlight_places_by_group" in patch:
            groups = getattr(_tournaments[tid].get("tournament"), "groups", None) or []
            unknown = set(patch["highlight_places_by_group"]) - {g.name for g in groups}
            if unknown:
                raise HTTPException(400, f"Unknown group: {', '.join(sorted(unknown))}")
            patch["highlight_places_by_group"] = {
                **current.highlight_places_by_group,
                **patch["highlight_places_by_group"],
            }
        updated = current.model_copy(update=patch)
        _tournaments[tid]["tv_settings"] = updated.model_dump()
        await save_tournament(tid)
    return {**updated.model_dump(), "announcements": [a.model_dump() for a in list_announcements(tid)]}


# ────────────────────────────────────────────────────────────────────────────
# Per-tournament email settings
# ────────────────────────────────────────────────────────────────────────────


def _get_email_settings(tid: str) -> TournamentEmailSettings:
    """Return the current email settings for a tournament, falling back to defaults."""
    return email_settings_of(_tournaments[tid])


def _email_settings_out(tid: str, settings: TournamentEmailSettings) -> dict:
    available = is_push_available()
    return TournamentEmailSettingsOut(
        **settings.model_dump(),
        push_available=available,
        push_subscribers=len(subscribed_player_ids(tid)) if available else 0,
    ).model_dump()


@router.get("/{tid}/email-settings")
async def get_email_settings(tid: str, user: User = Depends(get_current_user)) -> dict:
    """Return the per-tournament email settings, the method of each notification and how many players have push on."""
    _require_editor_access(tid, user)
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")
    return _email_settings_out(tid, _get_email_settings(tid))


@router.patch("/{tid}/email-settings")
async def update_email_settings(
    tid: str, req: TournamentEmailSettingsRequest, user: User = Depends(get_current_user)
) -> dict:
    """Partially update per-tournament email customisation settings.

    Only supplied (non-null) fields are changed.
    """
    _require_editor_access(tid, user)
    async with state.get_tournament_lock(tid):
        if tid not in _tournaments:
            raise HTTPException(404, "Tournament not found")
        current = _get_email_settings(tid)
        patch = req.model_dump(exclude_none=True)
        methods = current.methods.model_copy(update=patch.pop("methods", {}))
        updated = current.model_copy(update={**patch, "methods": methods})
        _tournaments[tid]["email_settings"] = updated.model_dump()
        await save_tournament(tid)
    return _email_settings_out(tid, updated)


@router.patch("/{tid}/public")
async def set_public(tid: str, req: SetPublicRequest, user: User = Depends(get_current_user)) -> dict:
    """Set whether the tournament is publicly listed for guests."""
    _require_editor_access(tid, user)
    async with state.get_tournament_lock(tid):
        if tid not in _tournaments:
            raise HTTPException(404, "Tournament not found")
        _tournaments[tid]["public"] = req.public
        await save_tournament(tid)
    invalidate_cards_after_scope_change()
    return {"ok": True, "public": req.public}


@router.post("/{tid}/elo/recalculate")
async def recalculate_elo(
    tid: str,
    from_club_ratings: bool = Query(default=False),
    user: User = Depends(get_current_user),
) -> dict:
    """Recalculate one tournament's ELO from all completed matches.

    Linked players are re-seeded from the cumulative result of their earlier
    tournaments (ELO continuity), and each profile is then rebuilt from its
    chronologically-latest tournament, so recalculating an older event never
    overwrites a newer one.  Restricted to the tournament owner or site admins.

    With ``from_club_ratings`` (club tournaments), tier and manual club ratings
    set after the tournament began apply from its start, so its club matches
    are re-rated from them (see
    :func:`.club_elo.start_tournament_from_club_ratings`).
    """
    _require_owner_or_admin(tid, user)
    async with state.get_tournament_lock(tid):
        data = _tournaments.get(tid)
        if data is None:
            raise HTTPException(404, "Tournament not found")

        sport = data.get("sport", "padel")
        moved = start_tournament_from_club_ratings(tid) if from_club_ratings else 0
        # Replays the tournament's community chain (every tournament in it, in play order).
        elo_recalculate_tournament(tid)

        # Return diagnostic counts so the admin can verify completeness
        from .elo_store import get_tournament_elos

        elos = get_tournament_elos(tid, sport)

    return {"ok": True, "recalculated": True, "players_with_elo": len(elos), "club_ratings_applied": moved}


@router.post("/elo/recalculate-all")
async def recalculate_all_elo(user: User = Depends(get_current_user)) -> dict:
    """Replay every community's rating chain, then every club's.  Site-admin only."""
    if user.role != UserRole.ADMIN:
        raise HTTPException(403, "Admin only")

    communities = all_communities()
    # Replay each club's own rating chain once, after all communities.
    with deferred_club_elo():
        await asyncio.to_thread(replay_communities, communities)

    return {"ok": True, "recalculated_tournaments": len(_tournaments), "total": len(_tournaments)}


@router.put("/{tid}/alias")
async def set_alias(tid: str, req: SetAliasRequest, user: User = Depends(require_not_demo)) -> dict:
    """Set a human-friendly alias for a tournament (used in TV URLs like /tv/my-tourney)."""
    _require_editor_access(tid, user)
    async with state.get_tournament_lock(tid):
        if tid not in _tournaments:
            raise HTTPException(404, "Tournament not found")
        # Check uniqueness: no other tournament should have this alias.
        for other_tid, data in list(_tournaments.items()):
            if other_tid != tid and data.get("alias") == req.alias:
                raise HTTPException(409, f"Alias '{req.alias}' is already used by tournament {other_tid}")
        _tournaments[tid]["alias"] = req.alias
        await save_tournament(tid)
    return {"ok": True, "alias": req.alias}


@router.delete("/{tid}/alias")
async def delete_alias(tid: str, user: User = Depends(require_not_demo)) -> dict:
    """Remove the alias from a tournament."""
    _require_editor_access(tid, user)
    async with state.get_tournament_lock(tid):
        if tid not in _tournaments:
            raise HTTPException(404, "Tournament not found")
        _tournaments[tid].pop("alias", None)
        await save_tournament(tid)
    return {"ok": True}


@router.get("/resolve-alias/{alias}")
async def resolve_alias(alias: str) -> dict:
    """Resolve a tournament alias to its ID. Public (used by TV page).

    A plain tournament ID resolves to itself when no alias matches, so
    ``/tv/<tid>`` links (push notifications, shared links) don't produce a
    404 round-trip before the TV page falls back to the ID.
    """
    for tid, data in list(_tournaments.items()):
        if data.get("alias") == alias:
            return {"id": tid, "name": data["name"], "type": data["type"], "sport": data.get("sport", Sport.PADEL)}
    data = _tournaments.get(alias)
    if data is not None:
        return {"id": alias, "name": data["name"], "type": data["type"], "sport": data.get("sport", Sport.PADEL)}
    raise HTTPException(404, f"No tournament with alias '{alias}'")


@router.get("/{tid}/meta")
async def get_tournament_meta(tid: str) -> dict:
    """Return minimal public metadata (name, type) for any tournament by ID.

    No auth or public-flag check — used by the TV page so private tournaments
    are still viewable when accessed directly by ID or alias.
    """
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")
    data = _tournaments[tid]
    t = data.get("tournament")
    community_id = data.get("community_id", "open")
    club_id = data.get("club_id")
    branding = _get_tournament_branding(community_id, club_id)
    return {
        "id": tid,
        "name": data["name"],
        "type": data["type"],
        "league": is_league(t),
        "alias": data.get("alias"),
        "team_mode": t.team_mode if t else False,
        "phase": t.phase if t else GPPhase.SETUP,
        "sport": data.get("sport", Sport.PADEL),
        "community_id": community_id,
        "club_logo_url": branding["club_logo_url"],
        "community_name": branding["community_name"],
        "club_name": branding["club_name"],
        "elo_scope": elo_scope(data),
        **EventDetails.from_row(data).model_dump(),
    }


_CARD_CACHE_CONTROL = "public, no-cache"


@router.get("/{tid}/players/{player_id}/public-card", response_model=None)
async def get_tournament_player_public_card(
    tid: str,
    player_id: str,
    request: Request,
    response: Response,
    limit: int = Query(HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_HARD_CAP),
    stage: Literal["group", "rounds", "playoff"] | None = None,
) -> dict | Response:
    """Public mini-card for a player WITHIN a single tournament.

    Returns name + per-tournament ELO snapshot + W/L/D record + the most
    recent matches (with score and ELO delta) and an ELO sparkline. No auth
    required; mirrors the public TV view's exposure surface (no emails).

    Cached in-memory for ``MINI_CARD_TTL_S`` to absorb repeat clicks, and
    served with ``ETag`` + ``Cache-Control: public, no-cache`` (the card follows live scores,
    so a browser revalidates and the ETag keeps that cheap).
    """
    if tid not in state._tournaments:
        raise HTTPException(404, "Tournament not found")

    payload = get_mini_card_cached(
        ("tournament", tid, player_id, limit, stage),
        lambda: build_tournament_player_card(tid, player_id, limit, stage),
    )
    tag = etag_for(payload)
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={"ETag": tag, "Cache-Control": _CARD_CACHE_CONTROL})
    response.headers["ETag"] = tag
    response.headers["Cache-Control"] = _CARD_CACHE_CONTROL
    return payload


def _collect_tournament_match_round_info(tournament: object) -> dict[str, tuple[int, str]]:
    """Map ``match_id -> (round_number, round_label)`` from the live tournament.

    Used as a fallback for ELO logs stored before round info was persisted in
    ``match_payload``. Walks every container exposed by the format.
    """
    info: dict[str, tuple[int, str]] = {}

    def _ingest(matches: list) -> None:
        for m in matches or []:
            mid = getattr(m, "id", None)
            if mid:
                info[mid] = (int(getattr(m, "round_number", 0) or 0), str(getattr(m, "round_label", "") or ""))

    if tournament is None:
        return info
    all_matches_fn = getattr(tournament, "all_matches", None)
    if callable(all_matches_fn):
        _ingest(all_matches_fn())
    for g in getattr(tournament, "groups", []) or []:
        _ingest(getattr(g, "matches", []))
    bracket = getattr(tournament, "playoff_bracket", None)
    if bracket is not None:
        _ingest(bracket_matches(bracket))
    return info


@router.patch("/{tid}/match-comment")
async def set_match_comment(tid: str, req: SetMatchCommentRequest, user: User = Depends(get_current_user)) -> dict:
    """Set or clear an optional admin comment on a match."""
    _require_editor_access(tid, user)
    async with state.get_tournament_lock(tid):
        if tid not in _tournaments:
            raise HTTPException(404, "Tournament not found")
        tournament = _tournaments[tid]["tournament"]
        # _find_match_full also reaches completed bracket matches, which the
        # basic finder skips for GP / play-off tournaments.
        match = _find_match_full(tournament, req.match_id)
        if match is None:
            raise HTTPException(404, "Match not found")
        match.comment = req.comment.strip()
        await save_tournament(tid)
    return {"ok": True, "match_id": req.match_id, "comment": match.comment}


# ────────────────────────────────────────────────────────────────────────────
# Email status & notifications
# ────────────────────────────────────────────────────────────────────────────


@router.get("/email-status")
async def email_status() -> dict:
    """Return whether the server has email/SMTP configured."""
    return {"configured": email_is_configured()}


class StartingRatingsRequest(BaseModel):
    """Profiles whose starting rating the create form prefills as strength."""

    sport: Sport = Sport.PADEL
    community_id: str = "open"
    club_id: str | None = None
    profile_ids: list[str] = Field(default_factory=list, max_length=512)


class StartingRatingsResponse(BaseModel):
    """``{profile_id: rating}``; profiles without a rating are left out."""

    ratings: dict[str, float]


@router.post("/starting-ratings", response_model=StartingRatingsResponse)
async def starting_ratings(
    req: StartingRatingsRequest, user: User = Depends(get_current_user)
) -> StartingRatingsResponse:
    """The rating each profile would be seeded from in a new tournament of this scope.

    The same lookup the create routes run (club rating, else community, else
    global), so the strengths the form prefills match the server's seeding.
    """
    _require_club_join_access(req.club_id, user)
    profiles = {p: p for p in dict.fromkeys(req.profile_ids) if p}
    ratings = get_starting_ratings(profiles, req.sport.value, req.community_id, req.club_id)
    return StartingRatingsResponse(ratings={p: round(v, 1) for p, v in ratings.items()})


@router.post("/{tid}/notify-players")
async def notify_tournament_players(tid: str, request: Request, user: User = Depends(get_current_user)) -> dict:
    """Tell every player the tournament started, by push or email per its method in the notification settings."""
    if not any_channel_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = request.client.host if request.client else "unknown"
    _notify_rate_limiter.check(client_ip, "Too many notification attempts — try again later")
    _notify_rate_limiter.record(client_ip)

    _require_editor_access(tid, user)
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")

    data = _tournaments[tid]
    es = _get_email_settings(tid)
    ensure_can_send(es.methods.started)

    delivery = PlayerDelivery(tid, data, es, es.methods.started)
    for pid, info in get_secrets_for_tournament(tid).items():
        lang = info.get("lang", "en")
        await delivery.deliver(
            pid,
            info.get("email", ""),
            render_email=lambda info=info, lang=lang: render_tournament_started_email(
                tournament_name=data["name"],
                player_name=info["name"],
                passphrase=info["passphrase"],
                token=info["token"],
                tournament_id=tid,
                tournament_alias=data.get("alias"),
                reply_to=es.reply_to,
                lang=lang,
            ),
            push_body=lambda lang=lang: push_started(lang),
            tag=f"{tid}-started",
        )
    return delivery.counts.model_dump()


@router.post("/{tid}/send-email/{player_id}")
async def send_tournament_player_email(
    tid: str, player_id: str, request: Request, user: User = Depends(get_current_user)
) -> dict:
    """Send a credentials email to a single tournament player."""
    if not email_is_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = request.client.host if request.client else "unknown"
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    _require_editor_access(tid, user)
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")

    secrets = get_secrets_for_tournament(tid)
    info = secrets.get(player_id)
    if info is None:
        raise HTTPException(404, "Player not found in this tournament")

    email = info.get("email", "")
    if not email or not is_valid_email(email):
        raise HTTPException(422, "No valid email address on file for this player")

    data = _tournaments[tid]
    es = _get_email_settings(tid)
    subject, body = render_tournament_started_email(
        tournament_name=data["name"],
        player_name=info["name"],
        passphrase=info["passphrase"],
        token=info["token"],
        tournament_id=tid,
        tournament_alias=data.get("alias"),
        reply_to=es.reply_to,
        lang=info.get("lang", "en"),
    )
    ok = await send_email(email, subject, body, sender_name=es.sender_name, reply_to=es.reply_to)
    if not ok:
        raise HTTPException(502, "Failed to send email — check server SMTP configuration")
    return {"sent": True}


@router.post("/{tid}/send-all-emails")
async def send_all_tournament_emails(tid: str, request: Request, user: User = Depends(get_current_user)) -> dict:
    """Send credentials emails to all tournament players that have a valid email address."""
    if not email_is_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = request.client.host if request.client else "unknown"
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    _require_editor_access(tid, user)
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")

    data = _tournaments[tid]
    tournament_name = data["name"]
    alias = data.get("alias")
    es = _get_email_settings(tid)

    secrets = get_secrets_for_tournament(tid)
    sent = 0
    skipped = 0
    failed = 0
    for _pid, info in secrets.items():
        email = info.get("email", "")
        if not email or not is_valid_email(email):
            skipped += 1
            continue
        subject, body = render_tournament_started_email(
            tournament_name=tournament_name,
            player_name=info["name"],
            passphrase=info["passphrase"],
            token=info["token"],
            tournament_id=tid,
            tournament_alias=alias,
            reply_to=es.reply_to,
            lang=info.get("lang", "en"),
        )
        ok = await send_email(email, subject, body, sender_name=es.sender_name, reply_to=es.reply_to)
        if ok:
            sent += 1
        else:
            failed += 1

    return {"sent": sent, "skipped": skipped, "failed": failed}


@router.post("/{tid}/send-message-emails")
async def send_tournament_message_emails(
    tid: str, req: TournamentMessageRequest, request: Request, user: User = Depends(get_current_user)
) -> dict:
    """Send an organizer message to every player, by push or email per its method in the notification settings."""
    if not any_channel_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = request.client.host if request.client else "unknown"
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    _require_editor_access(tid, user)
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")

    data = _tournaments[tid]
    es = _get_email_settings(tid)
    ensure_can_send(es.methods.message)

    delivery = PlayerDelivery(tid, data, es, es.methods.message)
    tag = f"{tid}-message-{int(time.time())}"
    for pid, info in get_secrets_for_tournament(tid).items():
        await delivery.deliver(
            pid,
            info.get("email", ""),
            render_email=lambda info=info: render_tournament_message_email(
                tournament_name=data["name"],
                player_name=info["name"],
                message=req.message,
                token=info["token"],
                tournament_id=tid,
                tournament_alias=data.get("alias"),
                reply_to=es.reply_to,
                lang=info.get("lang", "en"),
            ),
            push_body=lambda: req.message,
            tag=tag,
        )
    return delivery.counts.model_dump()


@router.post("/{tid}/send-next-round-emails")
async def send_next_round_emails(tid: str, request: Request, user: User = Depends(get_current_user)) -> dict:
    """Tell the players in the current round where to go, by push or email per its method in the notification settings."""
    if not any_channel_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = request.client.host if request.client else "unknown"
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    _require_editor_access(tid, user)
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")

    data = _tournaments[tid]
    tournament = data["tournament"]
    tournament_name = data["name"]
    alias = data.get("alias")
    es = _get_email_settings(tid)
    ensure_can_send(es.methods.next_round)

    # Determine current round matches across all tournament types
    current_matches: list = []
    round_number = 0
    stage = ""  # human-readable phase label included in round notification emails
    # Bracket reference — set when using a playoff bracket so bye teams can be detected
    playoff_bracket_ref = None
    pozo = tournament if isinstance(tournament, PozoTournament) else None
    if pozo is not None:
        if pozo.phase == PozoPhase.PLAYOFFS and pozo.playoff_bracket is not None:
            playoff_bracket_ref = pozo.playoff_bracket
            current_matches = playoff_bracket_ref.pending_matches()
            round_number = max((m.round_number for m in current_matches), default=1)
            stage = "Play-offs"
        else:
            current_matches = pozo.current_round_matches()
            round_number = pozo.current_round
            stage = "Pozo"
    elif hasattr(tournament, "current_round_matches"):
        from ..models import MexPhase

        if tournament.phase == MexPhase.PLAYOFFS and tournament.playoff_bracket is not None:
            # Mexicano playoff phase — use bracket pending matches, not last Mexicano round
            playoff_bracket_ref = tournament.playoff_bracket
            current_matches = playoff_bracket_ref.pending_matches()
            round_number = max((m.round_number for m in current_matches), default=1)
            stage = "Play-offs"
        else:
            # Mexicano regular phase (a league draft round is not announced)
            current_matches = player_visible_matches(tournament, tournament.current_round_matches())
            round_number = tournament.current_round
            stage = "Mexicano"
    elif hasattr(tournament, "groups"):
        # Group+Playoff — gather ALL non-completed group matches with real players
        for group in tournament.groups:
            for m in group.matches:
                if m.status != MatchStatus.COMPLETED and m.team1 and m.team2:
                    current_matches.append(m)
        # Use the first upcoming round as the fallback round_number
        if current_matches:
            round_number = min(m.round_number for m in current_matches)
            stage = "Group Stage"
        elif getattr(tournament, "playoff_bracket", None) is not None:
            # Group stage finished — fall back to playoff bracket matches
            playoff_bracket_ref = tournament.playoff_bracket
            current_matches = playoff_bracket_ref.pending_matches()
            round_number = max((m.round_number for m in current_matches), default=1)
            stage = "Play-offs"
    elif hasattr(tournament, "bracket") and tournament.bracket is not None:
        # Standalone Playoff — pending bracket matches with real players on both sides
        playoff_bracket_ref = tournament.bracket
        current_matches = playoff_bracket_ref.pending_matches()
        round_number = max((m.round_number for m in current_matches), default=1)

    if not current_matches and playoff_bracket_ref is None:
        raise HTTPException(400, "No current-round matches to notify about")

    def _bye_feeder_match(bracket, tbd_match_id: str, tbd_slot: int) -> tuple | None:
        """Return (feeder_match, is_loser) for the match feeding the TBD slot, or None."""
        match_map: dict = getattr(bracket, "_match_map", {})
        # SingleEliminationBracket: _next_match[feeder_id] = (target_id, slot)
        # Winners always advance, so is_loser is always False here.
        if hasattr(bracket, "_next_match"):
            for feeder_id, (target_id, slot) in bracket._next_match.items():
                if target_id == tbd_match_id and slot == tbd_slot:
                    feeder = match_map.get(feeder_id)
                    return (feeder, False) if feeder else None
        # DoubleEliminationBracket: _advancement[feeder_id] = [(target_id, slot, is_loser), ...]
        if hasattr(bracket, "_advancement"):
            for feeder_id, advancements in bracket._advancement.items():
                for target_id, slot, is_loser in advancements:
                    if target_id == tbd_match_id and slot == tbd_slot:
                        feeder = match_map.get(feeder_id)
                        return (feeder, is_loser) if feeder else None
        return None

    # Load secrets once for contact/email lookups
    secrets = get_secrets_for_tournament(tid)

    if pozo is not None:
        player_matches = pozo_info_by_player(pozo, current_matches, secrets, email_as_contact=True)
    else:
        player_matches = match_info_by_player(current_matches, secrets, email_as_contact=True)

    # Detect bye teams: players in a TBD match (one team set, opponent still unknown).
    # We find which feeder match is still pending so we can tell them who they're waiting for.
    if playoff_bracket_ref is not None:
        all_bracket_matches = list(getattr(playoff_bracket_ref, "_match_map", {}).values())
        for m in all_bracket_matches:
            if m.status == MatchStatus.COMPLETED:
                continue
            has_t1 = bool(m.team1)
            has_t2 = bool(m.team2)
            if has_t1 == has_t2:
                continue  # both teams known (real match) or both empty (skip)
            bye_team = m.team1 if has_t1 else m.team2
            tbd_slot = 1 if has_t1 else 0  # which slot is waiting on a feeder
            result = _bye_feeder_match(playoff_bracket_ref, m.id, tbd_slot)
            if result and result[0] and result[0].team1 and result[0].team2:
                feeder, is_loser = result
                t1_str = " & ".join(p.name for p in feeder.team1)
                t2_str = " & ".join(p.name for p in feeder.team2)
                winner_or_loser = "loser" if is_loser else "winner"
                waiting_for = f"{winner_or_loser} of {t1_str} vs {t2_str} ({feeder.round_label})"
            else:
                waiting_for = ""
            if pozo is not None:  # a fixed team waits as its members
                bye_team = expand_composite_sides(pozo, m).team1 if has_t1 else expand_composite_sides(pozo, m).team2
            for player in bye_team:
                player_matches.setdefault(player.id, []).append(
                    {
                        "teammates": ", ".join(p.name for p in bye_team if p.id != player.id),
                        "opponents": "",
                        "court": "",
                        "comment": "",
                        "contacts": [],
                        "round_number": m.round_number,
                        "round_label": m.round_label,
                        "bye": True,
                        "waiting_for": waiting_for,
                    }
                )

    if not player_matches:
        raise HTTPException(400, "No current-round matches to notify about")
    delivery = PlayerDelivery(tid, data, es, es.methods.next_round)
    for pid, matches_info in player_matches.items():
        info = secrets.get(pid)
        if not info:
            delivery.counts.skipped += 1
            continue
        lang = info.get("lang", "en")
        await delivery.deliver(
            pid,
            info.get("email", ""),
            render_email=lambda info=info, matches_info=matches_info, lang=lang: render_next_round_email(
                tournament_name=tournament_name,
                player_name=info["name"],
                round_number=round_number,
                matches_info=matches_info,
                stage=_tx(lang, "Pozo", "Pozo", "Лесенка") if stage == "Pozo" else stage,
                token=info["token"],
                tournament_id=tid,
                tournament_alias=alias,
                reply_to=es.reply_to,
                lang=lang,
            ),
            push_body=lambda matches_info=matches_info, lang=lang: push_next_round(lang, round_number, matches_info),
            tag=f"{tid}-next-round",
        )
    return delivery.counts.model_dump()


@router.post("/{tid}/send-results-emails")
async def send_results_emails(tid: str, request: Request, user: User = Depends(get_current_user)) -> dict:
    """Send the final standings to every player, by push or email per its method in the notification settings."""
    if not any_channel_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = request.client.host if request.client else "unknown"
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    _require_editor_access(tid, user)
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")

    data = _tournaments[tid]
    tournament = data["tournament"]
    tournament_name = data["name"]
    alias = data.get("alias")
    es = _get_email_settings(tid)
    ensure_can_send(es.methods.results)

    # Build leaderboard based on tournament type
    leaderboard: list[dict] = []
    pozo = tournament if isinstance(tournament, PozoTournament) else None
    if pozo is not None:
        # The place is a court, so it goes with won-lost and no points. No places before a round.
        table = pozo.leaderboard() if pozo.current_round else []
        # Finished: the result (the final first), not the ladder place.  Partners share a place.
        if final := pozo.final_places():
            rows = {entry["player_id"]: entry for entry in table}
            table = [{**rows[pid], "rank": line.place} for line in final for pid in line.player_ids]
        for entry in table:
            if entry["removed"]:
                continue
            leaderboard.append(
                {
                    "rank": entry["rank"],
                    "name": entry["player"],
                    "player_id": entry["player_id"],
                    "score": f"{entry['wins']}\u2013{entry['losses']}",
                    "wins": entry["wins"],
                    "losses": entry["losses"],
                    "draws": 0,
                }
            )
    elif hasattr(tournament, "leaderboard"):
        # Mexicano
        lb = tournament.leaderboard()
        for entry in lb:
            if entry.get("removed"):
                continue
            leaderboard.append(
                {
                    "rank": entry["rank"],
                    "name": entry["player"],
                    "player_id": entry["player_id"],
                    "score": entry["total_points"],
                    "wins": entry.get("wins", 0),
                    "losses": entry.get("losses", 0),
                    "draws": entry.get("draws", 0),
                }
            )
    elif hasattr(tournament, "group_standings"):
        # Group+Playoff: the cross-group order of the group tables (withdrawn last).
        all_standings = tournament.recommend_playoff_participants()
        for i, s in enumerate(all_standings):
            leaderboard.append(
                {
                    "rank": i + 1,
                    "name": s["player"],
                    "player_id": s["player_id"],
                    "score": s.get("points_for", 0),
                    "wins": s.get("wins", 0),
                    "losses": s.get("losses", 0),
                    "draws": s.get("draws", 0),
                }
            )
    else:
        raise HTTPException(400, "This tournament type does not support results emails")

    if not leaderboard:
        raise HTTPException(400, "No standings available yet")

    leaderboard_top = leaderboard[:10]
    total_players = len(leaderboard)

    # Build a lookup: player_id -> leaderboard entry
    player_lb = {e["player_id"]: e for e in leaderboard}
    if pozo is not None:  # the members of a fixed team have the logins
        for team_id, members in pozo.team_roster.items():
            if team_id in player_lb:
                player_lb.update(dict.fromkeys(members, player_lb[team_id]))

    delivery = PlayerDelivery(tid, data, es, es.methods.results)
    for pid, info in get_secrets_for_tournament(tid).items():
        entry = player_lb.get(pid)
        if not entry:
            delivery.counts.skipped += 1
            continue
        lang = info.get("lang", "en")
        await delivery.deliver(
            pid,
            info.get("email", ""),
            render_email=lambda info=info, entry=entry, lang=lang: render_tournament_results_email(
                tournament_name=tournament_name,
                player_name=info["name"],
                rank=entry["rank"],
                total_players=total_players,
                stats={
                    "wins": entry.get("wins", 0),
                    "losses": entry.get("losses", 0),
                    "draws": entry.get("draws", 0),
                },
                leaderboard_top=leaderboard_top,
                record_table=pozo is not None,
                token=info["token"],
                tournament_id=tid,
                tournament_alias=alias,
                reply_to=es.reply_to,
                lang=lang,
            ),
            push_body=lambda entry=entry, lang=lang: push_results(lang, entry["rank"], total_players),
            tag=f"{tid}-results",
        )
    return delivery.counts.model_dump()
