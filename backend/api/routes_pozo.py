"""
Pozo (ladder) tournament routes.

Errors: 404 unknown event or match, 400 a value or state the engine refuses, 409 a
request made against a state that has changed (another round, another score).
Play-off preview and seeding are in ``routes_playoff_start.py``.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from .. import config
from ..auth.deps import PlayerIdentity, get_current_player, get_current_user, get_current_user_optional
from ..auth.models import User
from ..models import (
    Court,
    EliminationType,
    InputFormat,
    Match,
    Player,
    PozoPhase,
    ScoreConfirmation,
    TournamentType,
)
from ..tournaments.playoff import DoubleEliminationBracket, EspejoParallelBracket, bracket_matches
from ..tournaments.pozo import PozoSettingsPatch, PozoTournament
from ..viz import SchemaTheme, render_playoff_schema
from .club_elo import elo_scope, get_tournament_display_elos, resolve_initial_strengths, team_strength
from .elo_integration import elo_after_score, elo_finish_tournament, elo_init_tournament, elo_recalculate_tournament
from .elo_store import has_match_elo_log
from .event_time import EventDetails, apply_event_patch
from .helpers import (
    ROUNDS_PARAM_PATTERN,
    _apply_player_score_metadata,
    _begin_score,
    _build_match_labels,
    _espejo_schema_target,
    _find_match,
    _get_tournament,
    _get_tv_settings,
    _hold_for_format_review,
    _is_bye_match,
    _is_off_format_player_submit,
    _mark_admin_score,
    _prepare_set_score,
    _require_club_join_access,
    _require_demo_can_create_tournament,
    _require_editor_access,
    _sanitize_demo_create_request,
    _schema_cache_get,
    _schema_cache_key,
    _schema_cache_put,
    _schema_image_response,
    _serialize_match,
    _serialize_playoff_matches,
    _store_tournament,
    _visible_match,
    _window_rounds,
    bracket_status_payload,
    schedule_hidden_for,
    stage_progress_payload,
    tournament_winners,
    winners_payload,
)
from .player_delivery import email_settings_of
from .player_secret_store import create_secrets_for_tournament
from .push_events import notify_matches_ready, notify_score_submitted, notify_winners
from .rate_limit import BoundedRateLimiter
from .routes_playoff_start import check_standings, start_errors, start_options
from .routes_withdrawals import withdraw_unavailable_ids, withdrawal_summaries
from .schemas import (
    CreatePozoRequest,
    PozoOptions,
    PozoRoundRequest,
    PozoWalkoverRequest,
    RecordScoreRequest,
    RecordTennisScoreRequest,
    StartGroupPlayoffsRequest,
    UpdateCourtsRequest,
)
from .routes_round_timer import load_timer, reset_timer, set_up_timer
from .state import (
    _tournament_versions,
    _tournaments,
    allocate_tournament_id,
    get_tournament_lock,
    save_tournament,
    update_live_stats,
)

router = APIRouter(prefix="/api/tournaments", tags=["pozo"])

_POZO = TournamentType.POZO.value
_PLAYOFF_STAGE = "pozo-playoff"

_create_rate_limiter = BoundedRateLimiter(
    max_attempts=config.CREATE_RATE_LIMIT,
    window_seconds=60,
    max_tracked_ips=4096,
)


# ── Creation (shared with every other way to make a Pozo) ────────────────────


def build_pozo_engine(
    options: PozoOptions, players: list[Player], courts: list[Court], ratings: dict[str, float] | None = None
) -> PozoTournament:
    """Build the engine from *players*, one per entry.  No round is drawn.

    For fixed teams the caller passes composite players and then fills
    ``team_roster`` and ``team_member_names``.  *ratings* (by entry id) count when the
    first round is by rating.  Raises ``HTTPException(400)`` on invalid settings.
    """
    ids = {p.name: p.id for p in players}
    try:
        return PozoTournament(
            players,
            courts,
            team_mode=options.team_mode,
            unit=options.unit,
            num_rounds=options.num_rounds,
            time_limit_minutes=options.time_limit_minutes,
            shuffle_every=options.shuffle_every,
            first_round=options.first_round,
            # An unknown name stays as it is, and the engine refuses it.
            starting_pairs=[[ids.get(name, name) for name in pair] for pair in options.starting_pairs],
            ratings=ratings if options.first_round == "rating" else None,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))


def _default_playoff_mode(unit: str) -> str:
    """Score input of the play-offs until the organizer chooses one."""
    return InputFormat.SETS.value if unit == "games" else InputFormat.POINTS.value


def apply_pozo_defaults(tid: str) -> None:
    """Give a new Pozo its own settings.  The caller saves.

    A round starts every few minutes, so "match ready" goes by push only: email
    would send one message per player and round.
    """
    data = _tournaments[tid]
    settings = email_settings_of(data)
    methods = settings.methods.model_copy(update={"match_ready": "push"})
    data["email_settings"] = settings.model_copy(update={"methods": methods}).model_dump()
    tv = dict(data.get("tv_settings") or {})
    tv["score_mode"] = {
        **(tv.get("score_mode") or {}),
        _PLAYOFF_STAGE: _default_playoff_mode(data["tournament"].unit),
    }
    data["tv_settings"] = tv


@router.post("/pozo")
async def create_pozo(req: CreatePozoRequest, request: Request, user=Depends(get_current_user)) -> dict:
    """Create a Pozo.  The first round is drawn by ``POST /{tid}/pozo/next-round``."""
    client_ip = request.client.host if request.client else "unknown"
    _create_rate_limiter.check(client_ip, "Too many tournament creation attempts — try again later")
    _create_rate_limiter.record(client_ip)
    _require_demo_can_create_tournament(user)
    _sanitize_demo_create_request(req, user)
    _require_club_join_access(req.club_id, user)
    event = apply_event_patch(EventDetails(), req)
    individuals = [Player(name=n) for n in req.player_names]
    courts = [Court(name=n) for n in req.court_names]

    ratings: dict[str, float] = {}
    if req.first_round == "rating":
        ratings = (
            resolve_initial_strengths(
                [p.id for p in individuals],
                {p.id: req.player_strengths[p.name] for p in individuals if p.name in req.player_strengths},
                {p.id: req.player_profile_ids[p.name] for p in individuals if p.name in req.player_profile_ids},
                req.sport.value,
                req.community_id,
                req.club_id,
            )
            or {}
        )

    players = individuals
    team_roster: dict[str, list[str]] = {}
    team_member_names: dict[str, list[str]] = {}
    if req.teams and req.team_mode:
        name_to_id = {p.name: p.id for p in individuals}
        players = []
        for idx, member_names in enumerate(req.teams):
            label = req.team_names[idx] if idx < len(req.team_names) else ""
            team_pid = uuid.uuid4().hex[:8]
            players.append(Player(name=label.strip() or " & ".join(member_names), id=team_pid))
            team_roster[team_pid] = [name_to_id[n] for n in member_names if n in name_to_id]
            team_member_names[team_pid] = list(member_names)
            ratings[team_pid] = team_strength(ratings, team_roster[team_pid])

    t = build_pozo_engine(req, players, courts, ratings)
    t.team_roster = team_roster
    t.team_member_names = team_member_names

    tid = await allocate_tournament_id()
    await asyncio.to_thread(
        _store_tournament,
        tid,
        name=req.name,
        tournament_type=_POZO,
        tournament=t,
        owner=user.username,
        public=req.public,
        sport=req.sport.value,
        assign_courts=True,
        community_id=req.community_id,
        season_id=req.season_id,
        club_id=req.club_id,
        event=event,
    )
    async with get_tournament_lock(tid):
        apply_pozo_defaults(tid)
        if req.round_timer_minutes is not None:
            set_up_timer(tid, req.round_timer_minutes)
        await save_tournament(tid)
    create_secrets_for_tournament(
        tid,
        [{"id": p.id, "name": p.name} for p in individuals],
        contacts={p.id: req.player_contacts[p.name] for p in individuals if p.name in req.player_contacts} or None,
        emails={p.id: req.player_emails[p.name] for p in individuals if p.name in req.player_emails} or None,
        profile_ids={p.id: req.player_profile_ids[p.name] for p in individuals if p.name in req.player_profile_ids}
        or None,
    )
    elo_init_tournament(tid, [p.id for p in individuals], req.sport.value)
    return {"id": tid, "current_round": t.current_round}


# ── Reads ────────────────────────────────────────────────────────────────────


def _get_pozo(tid: str) -> tuple[dict, PozoTournament]:
    data = _get_tournament(tid, _POZO)
    return data, data["tournament"]


def _serialize_ladder_matches(t: PozoTournament, matches: list[Match]) -> list[dict]:
    """Ladder matches with ``position``: 1 = top court."""
    positions = {m.id: k for round_ in t.rounds for k, m in enumerate(round_, start=1)}
    return [{**_serialize_match(m), "position": positions[m.id]} for m in matches]


def _progress(t: PozoTournament) -> dict:
    if t.phase == PozoPhase.PLAYOFFS and t.playoff_bracket is not None:
        return stage_progress_payload(bracket_matches(t.playoff_bracket))
    if t.phase != PozoPhase.ROUNDS:
        return stage_progress_payload(None)
    if not t.num_rounds:
        return {**stage_progress_payload(t.all_matches()), "stage_total": None}
    per_round = len(t.rounds[0]) if t.rounds else 0
    return stage_progress_payload(t.all_matches(), t.num_rounds * per_round)


@router.get("/{tid}/pozo/status")
async def pozo_status(tid: str, user: User | None = Depends(get_current_user_optional)) -> dict:
    """Return the state of a Pozo: settings, the current round's courts and the table.

    With a hidden schedule, non-editors get nothing about matches still to play.
    """
    data, t = _get_pozo(tid)
    hidden = schedule_hidden_for(tid, user)
    info = t.round_info()
    board = t.leaderboard(current_courts=not hidden)
    elos = get_tournament_display_elos(tid, data.get("sport", "padel"))
    for row in board:
        row["elo"] = round(elos.get(row["player_id"], 0), 1) or None
        if hidden:
            row["path"] = [
                step
                for step in row["path"]
                if step["result"] in ("win", "loss") or (step["result"] == "rest" and step["round"] < t.current_round)
            ]
    now = time.time()
    return {
        "elo_scope": elo_scope(data),
        "sport": data.get("sport", "padel"),
        "phase": t.phase,
        "is_finished": t.is_finished,
        "current_round": t.current_round,
        "num_rounds": t.num_rounds,
        "rolling": t.num_rounds == 0,
        "rounds_ended": t.rounds_ended,
        "can_undo_round": t.can_undo_round(),
        "redraw_due": not hidden and t.redraw_due(),
        "time_limit_minutes": t.time_limit_minutes,
        "started_at": t.started_at,
        "time_left_seconds": t.time_left_seconds(now),
        "end_due": t.end_due(now),
        "unit": t.unit,
        "team_mode": t.team_mode,
        "shuffle_every": t.shuffle_every,
        "first_round": t.first_round,
        "starting_pairs": len(t.first_draw.pairs),
        "round_shuffled": info.shuffled,
        "next_round_shuffled": info.next_round_shuffled,
        "next_shuffle_round": t.upcoming_shuffle_round(),
        "round_players": {} if hidden else {pid: p.model_dump() for pid, p in info.players.items()},
        "resting": [] if hidden else info.resting,
        "return_position": None if hidden else info.return_position,
        "assign_courts": data.get("assign_courts", True),
        "courts": [{"id": c.id, "name": c.name} for c in t.courts],
        "players": [{"id": p.id, "name": p.name} for p in t.players],
        "team_roster": t.team_roster,
        "leaderboard": board,
        "playoff_court_choices": t.playoff_court_choices(),
        "playoff_teams": t.playoff_teams(),
        "final_places": [line.model_dump() for line in t.final_places()],
        **bracket_status_payload(t),
        "double_elimination": isinstance(t.playoff_bracket, DoubleEliminationBracket),
        "withdrawals": withdrawal_summaries(t),
        "withdraw_unavailable_ids": withdraw_unavailable_ids(t),
        **_progress(t),
    }


@router.get("/{tid}/pozo/matches")
async def pozo_matches(tid: str, user: User | None = Depends(get_current_user_optional)) -> dict:
    """Return the ladder matches: the current round, the open ones and all of them."""
    _, t = _get_pozo(tid)
    if schedule_hidden_for(tid, user):
        return {
            "current_round": t.current_round,
            "current_matches": [],
            "pending": [],
            "all_matches": _serialize_ladder_matches(t, [m for m in t.all_matches() if _visible_match(m)]),
        }
    return {
        "current_round": t.current_round,
        "current_matches": _serialize_ladder_matches(t, t.current_round_matches()),
        "pending": _serialize_ladder_matches(t, t.pending_matches()),
        "all_matches": _serialize_ladder_matches(t, t.all_matches()),
    }


# ── Rounds ───────────────────────────────────────────────────────────────────


def _check_expected_round(t: PozoTournament, expected: int) -> None:
    """Refuse a double tap, or the second of two organizers (409)."""
    if expected != t.current_round:
        raise HTTPException(409, "The round changed; look at it again")


def _draw_clock_start(tid: str) -> float | None:
    """When the total time starts at the first draw.

    ``None`` with a round timer: its first start starts the total time, or the draw of round 2.
    """
    return None if load_timer(tid) is not None else time.time()


def _rated_among(tid: str, data: dict, matches: list[Match]) -> bool:
    """Whether a rating depends on one of *matches*."""
    sport = data.get("sport", "padel")
    return any(has_match_elo_log(tid, m.id, sport) for m in matches)


@router.post("/{tid}/pozo/next-round")
async def pozo_next_round(tid: str, req: PozoRoundRequest, user=Depends(get_current_user)) -> dict:
    """Draw the next round (also the first one)."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data, t = _get_pozo(tid)
        _check_expected_round(t, req.expected_round)
        try:
            matches = t.generate_next_round(now=_draw_clock_start(tid))
        except (RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        # A timer that is set up but never started must not stop the total time for good.
        if t.current_round > 1:
            t.start_clock(time.time())
        reset_timer(tid)
        await save_tournament(tid)
    notify_matches_ready(tid, data, matches)
    return {"current_round": t.current_round}


@router.post("/{tid}/pozo/undo-round")
async def pozo_undo_round(tid: str, req: PozoRoundRequest, user=Depends(get_current_user)) -> dict:
    """Remove the latest round while it has no result."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data, t = _get_pozo(tid)
        _check_expected_round(t, req.expected_round)
        rated = _rated_among(tid, data, t.current_round_matches())
        try:
            t.undo_round()
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        reset_timer(tid)
        await save_tournament(tid)
        if rated:
            elo_recalculate_tournament(tid)
    return {"current_round": t.current_round}


@router.post("/{tid}/pozo/redraw-round")
async def pozo_redraw_round(tid: str, req: PozoRoundRequest, user=Depends(get_current_user)) -> dict:
    """Draw the latest round again, after a correction of the round before it."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data, t = _get_pozo(tid)
        _check_expected_round(t, req.expected_round)
        rated = _rated_among(tid, data, t.current_round_matches())
        try:
            matches = t.redraw_round()
        except (RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        reset_timer(tid)
        await save_tournament(tid)
        if rated:
            elo_recalculate_tournament(tid)
    notify_matches_ready(tid, data, matches)
    return {"current_round": t.current_round}


# ── Ladder results ───────────────────────────────────────────────────────────


def _ladder_match(t: PozoTournament, match_id: str) -> Match:
    match = _find_match(t, match_id)
    if match is None or not t.is_ladder_match(match):
        raise HTTPException(404, "Match not found")
    return match


def _keep_play_time(match: Match, first_scored_at: float | None) -> None:
    """Set ``scored_at`` to the time of the first result: the rating replay orders by it.

    A walkover takes the rating of a match away; a later score must go back to its place.
    """
    match.scored_at = first_scored_at or time.time()


@router.post("/{tid}/pozo/record")
async def pozo_record(
    tid: str,
    req: RecordScoreRequest,
    user: User | None = Depends(get_current_user_optional),
    player: PlayerIdentity | None = Depends(get_current_player),
) -> dict:
    """Record (organizer: also correct) the score of a ladder match."""
    async with get_tournament_lock(tid):
        data, t = _get_pozo(tid)
        match = _ladder_match(t, req.match_id)
        if (replay := _begin_score(tid, match, req, user, player)) is not None:
            return replay
        is_player_action = player is not None and user is None
        if is_player_action and match.round_number != t.current_round:
            raise HTTPException(409, "Only the organizer can change an earlier round")
        is_required = (
            is_player_action
            and _get_tv_settings(tid).get("score_confirmation", ScoreConfirmation.IMMEDIATE)
            == ScoreConfirmation.REQUIRED
        )
        first_scored_at = match.scored_at
        redraw = False
        try:
            if is_required:
                t.store_pending_score(req.match_id, (req.score1, req.score2))
            else:
                redraw = t.record_result(req.match_id, (req.score1, req.score2)).next_round_can_be_redrawn
        except KeyError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        if is_player_action:
            _apply_player_score_metadata(
                match,
                player.player_id,
                score=[req.score1, req.score2],
                confirmed=not is_required,
                submission_id=req.submission_id,
            )
        else:
            _mark_admin_score(match, user.username if user else None, submission_id=req.submission_id)
            _keep_play_time(match, first_scored_at)
        await save_tournament(tid)
        if not is_required:
            elo_after_score(tid, data, match)
        await update_live_stats(tid)
    if is_required:
        notify_score_submitted(tid, data, match, player.player_id)
    return {"ok": True, "next_round_can_be_redrawn": redraw}


@router.post("/{tid}/pozo/matches/{mid}/walkover")
async def pozo_walkover(tid: str, mid: str, req: PozoWalkoverRequest, user=Depends(get_current_user)) -> dict:
    """One side did not finish: the other moves up.  Never rated."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data, t = _get_pozo(tid)
        match = _ladder_match(t, mid)
        rated = _rated_among(tid, data, [match])
        first_scored_at = match.scored_at
        try:
            outcome = t.record_walkover(mid, req.winner)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        _mark_admin_score(match, user.username)
        _keep_play_time(match, first_scored_at)
        match.score_history[-1]["action"] = "walkover"
        await save_tournament(tid)
        await update_live_stats(tid)
        if rated:
            elo_recalculate_tournament(tid)
    return {"ok": True, "next_round_can_be_redrawn": outcome.next_round_can_be_redrawn}


# ── Settings ─────────────────────────────────────────────────────────────────


@router.patch("/{tid}/pozo/settings")
async def pozo_update_settings(tid: str, req: PozoSettingsPatch, user=Depends(get_current_user)) -> dict:
    """Change the fields that are sent; ``time_limit_minutes: null`` removes the limit.

    A new ``unit`` changes the rating weight of the scores already entered.
    """
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data, t = _get_pozo(tid)
        old_unit = t.unit
        try:
            t.update_settings(req)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        # The play-off input follows the unit unless the organizer chose another.
        tv = data.get("tv_settings") or {}
        modes = tv.get("score_mode") or {}
        if t.unit != old_unit and modes.get(_PLAYOFF_STAGE) == _default_playoff_mode(old_unit):
            data["tv_settings"] = {**tv, "score_mode": {**modes, _PLAYOFF_STAGE: _default_playoff_mode(t.unit)}}
        await save_tournament(tid)
        if t.unit != old_unit and _rated_among(tid, data, t.all_matches()):
            elo_recalculate_tournament(tid)
    return t.config.model_dump()


@router.patch("/{tid}/pozo/courts")
async def pozo_update_courts(tid: str, req: UpdateCourtsRequest, user=Depends(get_current_user)) -> dict:
    """Replace the courts, top court first; applies from the next draw."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _, t = _get_pozo(tid)
        try:
            t.update_courts([Court(name=n) for n in req.court_names])
        except ValueError as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
    return {"courts": [{"id": c.id, "name": c.name} for c in t.courts]}


# ── End of the rounds and play-offs ──────────────────────────────────────────


@router.post("/{tid}/pozo/end")
async def pozo_end(tid: str, user=Depends(get_current_user)) -> dict:
    """End the rounds; then finish or start play-offs."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _, t = _get_pozo(tid)
        ended_now = not t.rounds_ended
        try:
            t.end_rounds()
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        reset_timer(tid)
        await save_tournament(tid)
    # ``ended_now`` tells a caller whether it may take this end back.
    return {"phase": t.phase, "rounds_ended": t.rounds_ended, "ended_now": ended_now}


@router.post("/{tid}/pozo/undo-end")
async def pozo_undo_end(tid: str, user=Depends(get_current_user)) -> dict:
    """Allow more rounds again."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _, t = _get_pozo(tid)
        try:
            t.undo_end_rounds()
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
    return {"phase": t.phase, "rounds_ended": t.rounds_ended}


@router.post("/{tid}/pozo/finish")
async def pozo_finish(tid: str, user=Depends(get_current_user)) -> dict:
    """Finish without play-offs: the table is the result."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _, t = _get_pozo(tid)
        try:
            t.finish_without_playoffs()
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
    elo_finish_tournament(tid)
    return {"phase": t.phase, "is_finished": t.is_finished}


def _check_playoff_selection(t: PozoTournament, req: StartGroupPlayoffsRequest) -> None:
    """Refuse teams that are not the current ones of the first courts (409)."""
    # In any other state the engine says what is wrong.
    if not t.rounds_ended or t.playoff_bracket is not None:
        return
    pairs = req.playoff_teams if req.playoff_teams is not None else req.seed_order
    ids = [*(req.advancing_player_ids or []), *(req.oro_player_ids or []), *(req.plata_player_ids or [])]
    if not ids:
        ids = [pid for team in req.playoff_teams or [] for pid in team]
    if not t.is_playoff_selection(ids, pairs):
        raise HTTPException(409, "The teams changed; look at them again")


@router.post("/{tid}/pozo/start-playoffs")
async def pozo_start_playoffs(tid: str, req: StartGroupPlayoffsRequest, user=Depends(get_current_user)) -> dict:
    """Start the play-offs.  ``advancing_player_ids``: the entries of the first 1, 2 or 4 courts."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data, t = _get_pozo(tid)
        with start_errors():
            check_standings(t, req)
            _check_playoff_selection(t, req)
            t.start_planned_playoffs(t.plan_playoffs(**start_options(req)))
        await save_tournament(tid)
    notify_matches_ready(tid, data, t.pending_playoff_matches())
    return {"phase": t.phase}


@router.get("/{tid}/pozo/playoffs")
async def pozo_playoffs(tid: str, user: User | None = Depends(get_current_user_optional)) -> dict:
    """Get the play-off matches."""
    _, t = _get_pozo(tid)
    hidden = schedule_hidden_for(tid, user)
    return {
        "phase": t.phase,
        "matches": _serialize_playoff_matches(
            t.playoff_bracket,
            [m for m in t.playoff_matches() if not _is_bye_match(m) and (not hidden or _visible_match(m))],
        ),
        "pending": [] if hidden else _serialize_playoff_matches(t.playoff_bracket, t.pending_playoff_matches()),
        **winners_payload(t),
    }


@router.get("/{tid}/pozo/playoffs-schema")
async def pozo_playoffs_schema(
    tid: str,
    title: str | None = Query(None),
    fmt: Literal["png", "svg", "pdf"] = Query("png"),
    box_scale: float = Query(1.0, ge=0.3, le=3.0),
    line_width: float = Query(1.0, ge=0.3, le=5.0),
    arrow_scale: float = Query(1.0, ge=0.3, le=5.0),
    title_font_scale: float = Query(1.0, ge=0.3, le=5.0),
    output_scale: float = Query(1.0, ge=0.5, le=3.0),
    rounds: str | None = Query(
        None, pattern=ROUNDS_PARAM_PATTERN, description="window:N draws only N consecutive rounds, sliding with play"
    ),
    theme: SchemaTheme = Query("light", description="light, dark, or css (an SVG coloured by CSS variables)"),
    side: Literal["winners", "losers"] | None = Query(None),
    user: User | None = Depends(get_current_user_optional),
) -> Response:
    """Draw the play-off bracket."""
    _, t = _get_pozo(tid)
    if schedule_hidden_for(tid, user):
        raise HTTPException(404, "Play-off bracket is not published")
    if t.playoff_bracket is None:
        raise HTTPException(400, "Play-offs have not started")

    bracket = t.playoff_bracket
    if isinstance(bracket, EspejoParallelBracket):
        bracket, title = _espejo_schema_target(bracket, side, title)
        drawn_side = None
    else:
        drawn_side = side
    names = [" & ".join(p.name for p in team) for team in bracket.original_teams]
    if len(names) < 2:
        raise HTTPException(400, "Need at least 2 participants for play-off schema")

    elim = EliminationType.DOUBLE if isinstance(bracket, DoubleEliminationBracket) else EliminationType.SINGLE
    num_winners = int(getattr(bracket, "num_winners", 1) or 1)
    third_place = bool(getattr(bracket, "third_place", False))
    key = _schema_cache_key(
        "pozo",
        tid,
        _tournament_versions.get(tid, 0),
        side or "default",
        tuple(names),
        elim,
        title,
        fmt,
        theme,
        box_scale,
        line_width,
        arrow_scale,
        title_font_scale,
        output_scale,
        num_winners,
        third_place,
        rounds,
    )
    cached = _schema_cache_get(key)
    if cached:
        return _schema_image_response(cached[0], cached[1], etag=key[:16])

    img = render_playoff_schema(
        participant_names=names,
        elimination=elim,
        match_labels=_build_match_labels(bracket),
        title=title,
        side=drawn_side,
        fmt=fmt,
        theme=theme,
        box_scale=box_scale,
        line_width=line_width,
        arrow_scale=arrow_scale,
        title_font_scale=title_font_scale,
        output_scale=output_scale,
        num_winners=num_winners,
        third_place=third_place,
        window_rounds=_window_rounds(rounds),
    )
    fmt_out = "svg" if theme == "css" else fmt
    _schema_cache_put(key, img, fmt_out)
    return _schema_image_response(img, fmt_out, etag=key[:16])


def _playoff_match(t: PozoTournament, match_id: str) -> Match:
    """A ladder match must not take this way: it has no sets and no format review."""
    match = _find_match(t, match_id)
    if match is None or t.is_ladder_match(match):
        raise HTTPException(404, "Match not found")
    return match


def _ready_playoff_matches(t: PozoTournament) -> dict[tuple[str, ...], Match]:
    """The play-off matches that can be played now, by line-up; this also gives them their courts."""
    return {(m.id, *(p.id for p in m.team1 + m.team2)): m for m in t.pending_playoff_matches()}


def _newly_ready(t: PozoTournament, before: dict[tuple[str, ...], Match]) -> list[Match]:
    return [match for line_up, match in _ready_playoff_matches(t).items() if line_up not in before]


def _finish_if_decided(tid: str, data: dict, t: PozoTournament) -> None:
    winners = tournament_winners(t)
    if winners:
        elo_finish_tournament(tid)
        notify_winners(tid, data, [[p.name for p in team] for team in winners])


@router.post("/{tid}/pozo/record-playoff")
async def pozo_record_playoff(
    tid: str,
    req: RecordScoreRequest,
    user: User | None = Depends(get_current_user_optional),
    player: PlayerIdentity | None = Depends(get_current_player),
) -> dict:
    """Record a play-off match in points."""
    async with get_tournament_lock(tid):
        data, t = _get_pozo(tid)
        match = _playoff_match(t, req.match_id)
        if (replay := _begin_score(tid, match, req, user, player)) is not None:
            return replay
        if _is_off_format_player_submit(data, match, _PLAYOFF_STAGE, InputFormat.POINTS, user, player):
            _hold_for_format_review(match, player.player_id, (req.score1, req.score2), submission_id=req.submission_id)
            await save_tournament(tid)
            return {"ok": True, "review": True}
        first_scored_at = match.scored_at
        before = _ready_playoff_matches(t)
        try:
            t.record_playoff_result(req.match_id, (req.score1, req.score2))
        except (KeyError, RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        if player is not None and user is None:
            _apply_player_score_metadata(
                match, player.player_id, score=[req.score1, req.score2], confirmed=True, submission_id=req.submission_id
            )
        else:
            _mark_admin_score(match, user.username if user else None, submission_id=req.submission_id)
            _keep_play_time(match, first_scored_at)
        ready = _newly_ready(t, before)
        await save_tournament(tid)
        elo_after_score(tid, data, match)
        await update_live_stats(tid)
    notify_matches_ready(tid, data, ready)
    _finish_if_decided(tid, data, t)
    return {"ok": True, "phase": t.phase}


@router.post("/{tid}/pozo/record-playoff-tennis")
async def pozo_record_playoff_tennis(
    tid: str,
    req: RecordTennisScoreRequest,
    user: User | None = Depends(get_current_user_optional),
    player: PlayerIdentity | None = Depends(get_current_player),
) -> dict:
    """Record a play-off match in sets."""
    async with get_tournament_lock(tid):
        data, t = _get_pozo(tid)
        match = _playoff_match(t, req.match_id)
        if (replay := _begin_score(tid, match, req, user, player)) is not None:
            return replay
        total1, total2, sets_tuples, _, decider = _prepare_set_score(
            data, match, req.sets, req.decider if user is None else None
        )
        if _is_off_format_player_submit(data, match, _PLAYOFF_STAGE, InputFormat.SETS, user, player, decider):
            _hold_for_format_review(
                match, player.player_id, (total1, total2), sets_tuples, decider, submission_id=req.submission_id
            )
            await save_tournament(tid)
            return {"ok": True, "review": True}
        first_scored_at = match.scored_at
        before = _ready_playoff_matches(t)
        try:
            t.record_playoff_result(req.match_id, (total1, total2), sets=sets_tuples)
        except (KeyError, RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        match.decider = decider
        if player is not None and user is None:
            _apply_player_score_metadata(
                match,
                player.player_id,
                score=[total1, total2],
                sets=[list(s) for s in sets_tuples],
                confirmed=True,
                submission_id=req.submission_id,
            )
        else:
            _mark_admin_score(match, user.username if user else None, submission_id=req.submission_id)
            _keep_play_time(match, first_scored_at)
        ready = _newly_ready(t, before)
        await save_tournament(tid)
        elo_after_score(tid, data, match)
        await update_live_stats(tid)
    notify_matches_ready(tid, data, ready)
    _finish_if_decided(tid, data, t)
    return {"ok": True, "phase": t.phase, "score": [total1, total2], "sets": [list(s) for s in sets_tuples]}
