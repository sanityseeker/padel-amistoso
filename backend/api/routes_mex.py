"""
Mexicano tournament routes.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from .. import config
from .club_elo import elo_scope, resolve_initial_strengths, team_strength
from .rate_limit import BoundedRateLimiter
from ..auth.deps import get_current_user, get_current_user_optional, get_current_player, PlayerIdentity
from ..auth.models import User
from ..models import Court, EliminationType, InputFormat, MatchStatus, Player, ScoreConfirmation, TournamentType
from ..tournaments import MexicanoLeague, MexicanoTournament
from ..tournaments.mexicano.league import RoundInfo, RoundStatus
from ..tournaments.playoff import DoubleEliminationBracket, EspejoParallelBracket, bracket_matches
from ..viz import SchemaTheme, render_playoff_schema
from .event_time import EventDetails, apply_event_patch
from .helpers import (
    _espejo_schema_target,
    _is_bye_match,
    _require_club_join_access,
    _serialize_playoff_matches,
    bracket_status_payload,
    stage_progress_payload,
    tournament_winners,
    winners_payload,
    _get_tournament,
    _serialize_match,
    _build_match_labels,
    _window_rounds,
    ROUNDS_PARAM_PATTERN,
    _prepare_set_score,
    _schema_cache_get,
    _schema_cache_key,
    _schema_cache_put,
    _schema_image_response,
    _require_demo_can_create_tournament,
    _require_editor_access,
    _visible_match,
    schedule_hidden_for,
    _begin_score,
    _sanitize_demo_create_request,
    _find_match,
    _store_tournament,
    _get_tv_settings,
    _apply_player_score_metadata,
    _hold_for_format_review,
    _is_off_format_player_submit,
    _mark_admin_score,
    _is_editor,
    is_league,
    is_league_draft_match,
    player_visible_matches,
)
from .schemas import (
    AdminUnavailableRequest,
    CloseRoundRequest,
    ConvertRegistrationRequest,
    CreateMexicanoRequest,
    CustomRoundRequest,
    DraftRoundRequest,
    NextRoundRequest,
    PatchMexSettingsRequest,
    PlayerUnavailableRequest,
    LeagueSettingsRequest,
    PostponeMatchRequest,
    RecordScoreRequest,
    RecordTennisScoreRequest,
    RegenerateRoundRequest,
    RoundWindowRequest,
    StartMexicanoPlayoffsRequest,
    UpdateCourtsRequest,
)
from .league_alerts import email_organizers_unavailable
from .organizer_alerts import notify_league_unavailable
from .routes_playoff_start import check_standings, start_errors, start_options
from .routes_withdrawals import withdraw_unavailable_ids, withdrawal_summaries
from .state import (
    _tournament_versions,
    allocate_tournament_id,
    get_tournament_lock,
    save_tournament,
    update_live_stats,
)
from .player_secret_store import create_secrets_for_tournament
from .push_events import notify_matches_ready, notify_winners, notify_score_submitted
from .elo_integration import elo_after_score, elo_finish_tournament, elo_init_tournament
from .club_elo import get_tournament_display_elos

router = APIRouter(prefix="/api/tournaments", tags=["mexicano"])

_MEX = TournamentType.MEXICANO.value

_CREATE_MAX_ATTEMPTS = config.CREATE_RATE_LIMIT
_CREATE_WINDOW_SECONDS = 60
_CREATE_MAX_TRACKED_IPS = 4096

_create_rate_limiter = BoundedRateLimiter(
    max_attempts=_CREATE_MAX_ATTEMPTS,
    window_seconds=_CREATE_WINDOW_SECONDS,
    max_tracked_ips=_CREATE_MAX_TRACKED_IPS,
)


# Player "can't play" flags: per tournament + player, not per IP (players share venue Wi-Fi).
_FLAG_MAX_ATTEMPTS = 10
_FLAG_WINDOW_SECONDS = 60
_flag_rate_limiter = BoundedRateLimiter(
    max_attempts=_FLAG_MAX_ATTEMPTS,
    window_seconds=_FLAG_WINDOW_SECONDS,
    max_tracked_ips=_CREATE_MAX_TRACKED_IPS,
)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def build_mexicano_engine(
    req: CreateMexicanoRequest | ConvertRegistrationRequest,
    players: list[Player],
    courts: list[Court],
    initial_strength: dict[str, float] | None,
) -> MexicanoTournament:
    """Build the Mexicano engine for a create or convert request: a session or a league.

    A league never has courts.  Raises ``HTTPException(400)`` on invalid settings.
    """
    kwargs: dict[str, Any] = dict(
        total_points_per_match=req.total_points_per_match,
        num_rounds=req.num_rounds,
        skill_gap=req.skill_gap,
        win_bonus=req.win_bonus,
        strength_weight=req.strength_weight,
        loss_discount=req.loss_discount,
        balance_tolerance=req.balance_tolerance,
        team_mode=req.team_mode,
        initial_strength=initial_strength,
        teammate_repeat_weight=req.teammate_repeat_weight,
        opponent_repeat_weight=req.opponent_repeat_weight,
        repeat_decay=req.repeat_decay,
        partner_balance_weight=req.partner_balance_weight,
        strength_min_matches=req.strength_min_matches,
        strength_win_factor=req.strength_win_factor,
        strength_draw_factor=req.strength_draw_factor,
        strength_loss_factor=req.strength_loss_factor,
    )
    try:
        if req.league:
            return MexicanoLeague(players, [], league_config=req.league_config, **kwargs)
        return MexicanoTournament(players=players, courts=courts, **kwargs)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/mexicano")
async def create_mexicano(req: CreateMexicanoRequest, request: Request, user=Depends(get_current_user)) -> dict:
    """Create a new Mexicano tournament and generate the first round of matches."""
    client_ip = _client_ip(request)
    _create_rate_limiter.check(client_ip, "Too many tournament creation attempts — try again later")
    _create_rate_limiter.record(client_ip)
    _require_demo_can_create_tournament(user)
    _sanitize_demo_create_request(req, user)
    _require_club_join_access(req.club_id, user)
    event = apply_event_patch(EventDetails(), req)
    individual_players = [Player(name=n) for n in req.player_names]
    courts = [Court(name=n) for n in req.court_names] if req.assign_courts else []

    # Build initial_strength mapping keyed by player id
    initial_strength: dict[str, float] | None = None
    if req.player_strengths:
        name_to_id = {p.name: p.id for p in individual_players}
        initial_strength = {
            name_to_id[name]: score for name, score in req.player_strengths.items() if name in name_to_id
        } or None
    # Players linked to a Hub profile without a manual strength are seeded from
    # their club rating (club tournaments) or community rating; others start at 1000.
    initial_strength = resolve_initial_strengths(
        [p.id for p in individual_players],
        initial_strength,
        {p.id: req.player_profile_ids[p.name] for p in individual_players if p.name in req.player_profile_ids},
        req.sport.value,
        req.community_id,
        req.club_id,
        req.seeding,
    )

    team_roster: dict[str, list[str]] = {}
    team_member_names: dict[str, list[str]] = {}

    if req.teams and req.team_mode:
        # Composite teams: create synthetic team Player for each pair
        name_to_id = {p.name: p.id for p in individual_players}
        team_players: list[Player] = []
        for idx, member_names in enumerate(req.teams):
            team_label = (
                req.team_names[idx]
                if idx < len(req.team_names) and req.team_names[idx].strip()
                else " & ".join(member_names)
            )
            team_pid = uuid.uuid4().hex[:8]
            team_players.append(Player(name=team_label, id=team_pid))
            member_ids = [name_to_id[n] for n in member_names if n in name_to_id]
            team_roster[team_pid] = member_ids
            team_member_names[team_pid] = list(member_names)
            if initial_strength:
                initial_strength[team_pid] = team_strength(initial_strength, member_ids)
        players = team_players
    else:
        players = individual_players

    t = build_mexicano_engine(req, players, courts, initial_strength)

    if team_roster:
        t.team_roster = team_roster
        t.team_member_names = team_member_names

    tid = await allocate_tournament_id()
    await asyncio.to_thread(
        _store_tournament,
        tid,
        name=req.name,
        tournament_type=TournamentType.MEXICANO.value,
        tournament=t,
        owner=user.username,
        public=req.public,
        sport=req.sport.value,
        assign_courts=req.assign_courts,
        community_id=req.community_id,
        season_id=req.season_id,
        club_id=req.club_id,
        event=event,
    )
    # Create secrets for individual players (each member gets their own passphrase)
    create_secrets_for_tournament(
        tid,
        [{"id": p.id, "name": p.name} for p in individual_players],
        contacts={p.id: req.player_contacts[p.name] for p in individual_players if p.name in req.player_contacts}
        or None,
        emails={p.id: req.player_emails[p.name] for p in individual_players if p.name in req.player_emails} or None,
        profile_ids={
            p.id: req.player_profile_ids[p.name] for p in individual_players if p.name in req.player_profile_ids
        }
        or None,
    )
    elo_init_tournament(tid, [p.id for p in individual_players], req.sport.value)
    return {"id": tid, "current_round": t.current_round}


def _mex_stage_progress(t: MexicanoTournament) -> dict:
    """Mexicano rounds: sized by ``num_rounds * matches per round``; no size when rounds are unlimited."""
    if t.phase == "playoffs" and t.playoff_bracket is not None:
        return stage_progress_payload(bracket_matches(t.playoff_bracket))
    if t.phase != "mexicano":
        return stage_progress_payload(None)
    # A league draft round is not in play yet.
    matches = player_visible_matches(t, t.all_matches())
    if not t.num_rounds:
        return {**stage_progress_payload(matches), "stage_total": None}
    per_round = len(t.rounds[0]) if t.rounds else 0
    return stage_progress_payload(matches, t.num_rounds * per_round)


def _visible_current_round(t: MexicanoTournament, editor: bool) -> int:
    """The latest round the caller may see: a league draft round counts for editors only."""
    n = t.current_round
    if not editor and n and is_league(t) and t.round_info(n).status == RoundStatus.DRAFT:
        return n - 1
    return n


def _round_payload(t: MexicanoLeague, info: RoundInfo, editor: bool) -> dict:
    """Public data of one league round; availability flags and notes only for editors."""
    matches = t.rounds[info.round_number - 1] if info.round_number <= len(t.rounds) else []
    out: dict[str, Any] = {
        "round_number": info.round_number,
        "status": info.status.value,
        "window_start": info.window_start,
        "deadline": info.deadline,
        "match_count": len(matches),
        "completed_count": sum(1 for m in matches if m.status == MatchStatus.COMPLETED),
        "postponed_count": sum(1 for m in matches if m.postponed and m.status != MatchStatus.COMPLETED),
        "annulled_count": len(info.annulled),
        "regenerated_count": info.regenerated_count,
    }
    if editor:
        out["available_ids"] = list(info.available_ids)
        out["unavailable"] = _flags_payload(t, info.unavailable_flags)
        out["annulled"] = [snap.model_dump() for snap in info.annulled]
    return out


def _flags_payload(t: MexicanoLeague, flags: dict) -> dict[str, dict]:
    names = {p.id: p.name for p in t._player_map.values()}
    return {
        pid: {"name": names.get(pid, ""), "note": flag.note, "flagged_at": flag.flagged_at}
        for pid, flag in flags.items()
    }


def _league_status(t: MexicanoTournament, editor: bool) -> dict:
    """League fields of ``/mex/status`` (neutral values for a session Mexicano)."""
    if not isinstance(t, MexicanoLeague):
        return {
            "mode": "session",
            "tie_rule": None,
            "league_config": None,
            "round_info": [],
            "current_round_info": None,
            "deadline_passed": False,
            "postponed_match_ids": [],
            "league_flags": None,
            "affected_match_ids": [],
        }
    infos = [i for i in t.round_infos() if editor or i.status != RoundStatus.DRAFT]
    rounds = [_round_payload(t, i, editor) for i in infos]
    current = infos[-1] if infos else None
    deadline_passed = (
        current is not None
        and current.status == RoundStatus.PUBLISHED
        and current.deadline is not None
        and time.time() > current.deadline
    )
    flags = None
    if editor:
        n = t.current_round
        flags = {
            "current_round": n,
            "current": _flags_payload(t, t.unavailable_flags(n)) if n else {},
            "next_round": n + 1,
            "next": _flags_payload(t, t.unavailable_flags(n + 1)),
        }
    return {
        "mode": "league",
        "tie_rule": t.tie_rule,
        "league_config": t.league_config.model_dump(mode="json"),
        "round_info": rounds,
        "current_round_info": rounds[-1] if rounds else None,
        "deadline_passed": deadline_passed,
        "postponed_match_ids": [m.id for m in t.postponed_matches()],
        "league_flags": flags,
        "affected_match_ids": t.affected_match_ids() if editor else [],
    }


@router.get("/{tid}/mex/status")
async def mex_status(tid: str, user: User | None = Depends(get_current_user_optional)) -> dict:
    """Return comprehensive Mexicano tournament status including leaderboard, rounds, and sit-out info.

    League tournaments add ``mode``, ``league_config``, ``round_info`` and
    ``deadline_passed``; draft rounds and availability flags/notes are
    included for editors only.
    """
    data = _get_tournament(tid, _MEX)
    t: MexicanoTournament = data["tournament"]
    editor = _is_editor(tid, user)
    visible_round = _visible_current_round(t, editor)
    sport = data.get("sport", "padel")
    elos = get_tournament_display_elos(tid, sport)
    board = t.leaderboard()
    for entry in board:
        entry["elo"] = round(elos.get(entry["player_id"], 0), 1) or None
    return {
        "elo_scope": elo_scope(data),
        "current_round": visible_round,
        "num_rounds": t.num_rounds,
        "rolling": t.num_rounds == 0,
        "mexicano_ended": t.mexicano_ended,
        "total_points_per_match": t.total_points_per_match,
        "team_mode": t.team_mode,
        "strength_weight": t.strength_weight,
        "skill_gap": t.skill_gap,
        "win_bonus": t.win_bonus,
        "loss_discount": t.loss_discount,
        "balance_tolerance": t.balance_tolerance,
        "teammate_repeat_weight": t.teammate_repeat_weight,
        "opponent_repeat_weight": t.opponent_repeat_weight,
        "repeat_decay": t.repeat_decay,
        "partner_balance_weight": t.partner_balance_weight,
        "strength_min_matches": t.strength_min_matches,
        "strength_win_factor": t.strength_win_factor,
        "strength_draw_factor": t.strength_draw_factor,
        "strength_loss_factor": t.strength_loss_factor,
        "phase": t.phase,
        "is_finished": t.is_finished,
        "assign_courts": data.get("assign_courts", True),
        "courts": [{"id": c.id, "name": c.name} for c in t.courts],
        "leaderboard": board,
        "players": [{"id": p.id, "name": p.name} for p in t.players],
        "team_roster": getattr(t, "team_roster", None) or {},
        "sit_out_count": t._sit_out_count,
        "sit_outs": [[p.name for p in so] for so in t.sit_outs],
        # Ids sitting out the round in play (empty once the Mexicano rounds have ended).
        "current_sit_out_ids": (
            [p.id for p in t.sit_outs[-1]]
            if t.sit_outs
            and len(t.sit_outs) == len(t.rounds)
            and not t.mexicano_ended
            and not schedule_hidden_for(tid, user)
            and visible_round == t.current_round
            else []
        ),
        "missed_games": {
            p.id: {
                "name": p.name,
                "sat_out": t._sit_out_counts[p.id],
                "matches_played": t._matches_played[p.id],
            }
            for p in t.players
        },
        **bracket_status_payload(t),
        "double_elimination": isinstance(t.playoff_bracket, DoubleEliminationBracket),
        "withdrawals": withdrawal_summaries(t),
        "withdraw_unavailable_ids": withdraw_unavailable_ids(t),
        "sport": data.get("sport", "padel"),
        **_mex_stage_progress(t),
        **_league_status(t, editor),
    }


@router.get("/{tid}/mex/matches")
async def mex_matches(tid: str, user: User | None = Depends(get_current_user_optional)) -> dict:
    """Return current-round matches, all pending matches, and historical match list with breakdowns."""
    t: MexicanoTournament = _get_tournament(tid, _MEX)["tournament"]
    league = is_league(t)

    def ser(m) -> dict:
        # League matches are scored in sets: no points target.
        return _serialize_match(m, None if league else t._points_target_for(m))

    editor = _is_editor(tid, user)
    visible_round = _visible_current_round(t, editor)
    extra: dict[str, Any] = {}
    if league:
        extra["postponed"] = [ser(m) for m in t.postponed_matches()]
    if schedule_hidden_for(tid, user):
        return {
            "current_round": visible_round,
            "current_matches": [],
            "pending": [],
            "all_matches": [ser(m) for m in t.all_matches() if _visible_match(m, t)],
            "breakdowns": t.all_match_breakdowns(),
            **({"postponed": []} if league else {}),
        }
    current = t.rounds[visible_round - 1] if visible_round else []
    pending = t.pending_matches() if visible_round == t.current_round else []
    all_matches = t.all_matches() if editor else player_visible_matches(t, t.all_matches())
    return {
        "current_round": visible_round,
        "current_matches": [ser(m) for m in current],
        "pending": [ser(m) for m in pending],
        "all_matches": [ser(m) for m in all_matches],
        "breakdowns": t.all_match_breakdowns(),
        **extra,
    }


@router.post("/{tid}/mex/record")
async def mex_record(
    tid: str,
    req: RecordScoreRequest,
    user: User | None = Depends(get_current_user_optional),
    player: PlayerIdentity | None = Depends(get_current_player),
) -> dict:
    """Record a raw-score result for the current Mexicano match."""
    async with get_tournament_lock(tid):
        data = _get_tournament(tid, _MEX)
        t: MexicanoTournament = data["tournament"]
        if is_league(t):
            raise HTTPException(400, "League matches are scored in sets; use /mex/record-tennis")
        match = _find_match(t, req.match_id)
        if match is None:
            raise HTTPException(404, "Match not found")
        if (replay := _begin_score(tid, match, req, user, player)) is not None:
            return replay
        is_player_action = player is not None and user is None
        is_required = (
            is_player_action
            and _get_tv_settings(tid).get("score_confirmation", ScoreConfirmation.IMMEDIATE)
            == ScoreConfirmation.REQUIRED
        )
        try:
            if is_required:
                t.store_pending_score(req.match_id, (req.score1, req.score2))
            else:
                t.record_result(req.match_id, (req.score1, req.score2))
        except (KeyError, ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e))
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
        await save_tournament(tid)
        if not is_required:
            elo_after_score(tid, data, match)
        await update_live_stats(tid)
        breakdown = t.get_match_breakdown(req.match_id)
    if is_player_action and is_required:
        notify_score_submitted(tid, data, match, player.player_id)
    return {"ok": True, "breakdown": breakdown}


# ---------------------------------------------------------------------------
# Mexicano League
# ---------------------------------------------------------------------------


def _get_league(tid: str) -> tuple[dict, MexicanoLeague]:
    """The tournament data and its league engine, or 400 for a session Mexicano."""
    data = _get_tournament(tid, _MEX)
    t = data["tournament"]
    if not isinstance(t, MexicanoLeague):
        raise HTTPException(400, "This Mexicano is not a league")
    return data, t


def _round_matches(t: MexicanoLeague, n: int) -> list:
    return list(t.rounds[n - 1]) if 0 < n <= len(t.rounds) else []


@router.post("/{tid}/mex/record-tennis")
async def mex_record_tennis(
    tid: str,
    req: RecordTennisScoreRequest,
    user: User | None = Depends(get_current_user_optional),
    player: PlayerIdentity | None = Depends(get_current_player),
) -> dict:
    """Record a league round match in sets (organizer or a player of the match).

    Players follow the tournament's score confirmation (immediate or required);
    a player score under another third-set decider goes to organizer review.
    Organizer scores are confirmed at once and clear any dispute or review.
    Postponed matches of closed rounds can still be scored and are rated then.
    """
    async with get_tournament_lock(tid):
        data = _get_tournament(tid, _MEX)
        t = data["tournament"]
        if not isinstance(t, MexicanoLeague):
            raise HTTPException(400, "Set scores for Mexicano rounds are only used in league mode")
        match = _find_match(t, req.match_id)
        if match is None or t._match_index.get(match.id) is not match:
            raise HTTPException(404, "Match not found")
        if (replay := _begin_score(tid, match, req, user, player)) is not None:
            return replay
        if is_league_draft_match(t, match):
            raise HTTPException(409, "Publish the round before scoring its matches")
        is_player_action = player is not None and user is None
        total1, total2, sets_tuples, _, decider = _prepare_set_score(
            data, match, req.sets, req.decider if is_player_action else None
        )
        if _is_off_format_player_submit(data, match, "mex-league", InputFormat.SETS, user, player, decider):
            _hold_for_format_review(
                match, player.player_id, (total1, total2), sets_tuples, decider, submission_id=req.submission_id
            )
            await save_tournament(tid)
            return {"ok": True, "review": True}
        is_required = (
            is_player_action
            and _get_tv_settings(tid).get("score_confirmation", ScoreConfirmation.IMMEDIATE)
            == ScoreConfirmation.REQUIRED
        )
        try:
            if is_required:
                t.store_pending_sets(req.match_id, sets_tuples, decider)
            else:
                t.record_result_sets(req.match_id, sets_tuples, decider)
        except (KeyError, ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e))
        if is_player_action:
            _apply_player_score_metadata(
                match,
                player.player_id,
                score=[total1, total2],
                sets=[list(s) for s in sets_tuples],
                confirmed=not is_required,
                submission_id=req.submission_id,
            )
        else:
            _mark_admin_score(match, user.username if user else None, submission_id=req.submission_id)
        await save_tournament(tid)
        if not is_required:
            elo_after_score(tid, data, match)
        await update_live_stats(tid)
    if is_required:
        notify_score_submitted(tid, data, match, player.player_id)
    return {
        "ok": True,
        "score": [total1, total2],
        "sets": [list(s) for s in sets_tuples],
        "status": match.status.value,
        "score_confirmed": match.score_confirmed,
    }


@router.post("/{tid}/mex/rounds/draft")
async def mex_league_draft(
    tid: str, req: DraftRoundRequest = DraftRoundRequest(), user=Depends(get_current_user)
) -> dict:
    """Create the next league round as a draft (editors only; players do not see it yet)."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _data, t = _get_league(tid)
        try:
            matches = t.create_draft(req.option_id, window_start=req.window_start, deadline=req.deadline)
        except (RuntimeError, ValueError, KeyError) as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
        info = t.round_info(t.current_round)
        return {
            "current_round": t.current_round,
            "round": _round_payload(t, info, editor=True),
            "matches": [_serialize_match(m) for m in matches],
            "left_out_ids": [p.id for p in (t.sit_outs[-1] if t.sit_outs else [])],
        }


@router.patch("/{tid}/mex/rounds/{n}/window")
async def mex_league_window(tid: str, n: int, req: RoundWindowRequest, user=Depends(get_current_user)) -> dict:
    """Set or clear the time window of a draft or published league round."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _data, t = _get_league(tid)
        try:
            info = t.update_round_window(n, req.window_start, req.deadline)
        except KeyError as e:
            raise HTTPException(404, str(e))
        except (RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
        return {"round": _round_payload(t, info, editor=True)}


@router.post("/{tid}/mex/rounds/{n}/publish")
async def mex_league_publish(tid: str, n: int, user=Depends(get_current_user)) -> dict:
    """Publish a draft round: players, the TV and the Hub see it and its players get a push."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data, t = _get_league(tid)
        try:
            info = t.publish(n)
        except KeyError as e:
            raise HTTPException(404, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        await save_tournament(tid)
        matches = _round_matches(t, n)
        payload = _round_payload(t, info, editor=True)
    notify_matches_ready(tid, data, matches)
    return {"round": payload}


@router.post("/{tid}/mex/rounds/{n}/close")
async def mex_league_close(tid: str, n: int, req: CloseRoundRequest, user=Depends(get_current_user)) -> dict:
    """Close a published round.  Every unplayed match needs a resolution.

    ``postpone`` keeps the match open (scorable later), ``walkover`` scores it
    6-0 6-0 for ``winner_team`` (never ELO-rated), ``annul`` deletes it.
    """
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _data, t = _get_league(tid)
        try:
            result = t.close_round(n, req.resolutions)
        except KeyError as e:
            raise HTTPException(404, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        for mid in result.walkover_ids:
            m = t._match_index.get(mid)
            if m is not None:
                _mark_admin_score(m, user.username)
                m.score_history[-1]["action"] = "walkover"
        await save_tournament(tid)
        await update_live_stats(tid)
        return {"result": result.model_dump(), "round": _round_payload(t, t.round_info(n), editor=True)}


@router.post("/{tid}/mex/matches/{mid}/postpone")
async def mex_league_postpone(tid: str, mid: str, req: PostponeMatchRequest, user=Depends(get_current_user)) -> dict:
    """Mark an unplayed match of a published round as postponed (or undo it while the round is open)."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _data, t = _get_league(tid)
        if mid not in t._match_index:
            raise HTTPException(404, "Match not found")
        try:
            t.set_postponed(mid, req.postponed)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(409, str(e))
        await save_tournament(tid)
        return {"ok": True, "match": _serialize_match(t._match_index[mid])}


@router.patch("/{tid}/mex/league-settings")
async def mex_league_settings(tid: str, req: LeagueSettingsRequest, user=Depends(get_current_user)) -> dict:
    """Change the league settings that may change at any time; the standings are rebuilt."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _data, t = _get_league(tid)
        t.update_league_config(**req.model_dump(exclude_none=True))
        await save_tournament(tid)
        return {"league_config": t.league_config.model_dump(mode="json")}


@router.post("/{tid}/mex/rounds/{n}/regenerate")
async def mex_league_regenerate(tid: str, n: int, req: RegenerateRoundRequest, user=Depends(get_current_user)) -> dict:
    """Re-pair the latest draft or published round; locked matches are never touched.

    In a published round the players of the new matches get a "match ready" push.
    """
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data, t = _get_league(tid)
        if n != t.current_round:
            raise HTTPException(409, "Only the latest round can be regenerated")
        try:
            result = t.regenerate(req.scope, req.extra_ids)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(409, str(e))
        await save_tournament(tid)
        info = t.round_info(n)
        added_ids = {snap.match_id for snap in result.added}
        added = [m for m in _round_matches(t, n) if m.id in added_ids]
        published = info.status == RoundStatus.PUBLISHED
        payload = {
            "result": result.model_dump(),
            "round": _round_payload(t, info, editor=True),
            "matches": [_serialize_match(m) for m in _round_matches(t, n)],
        }
    if published and added:
        notify_matches_ready(tid, data, added)
    return payload


async def _set_flag(
    tid: str, t: MexicanoLeague, subject_id: str, n: int, available: bool, note: str
) -> tuple[str, list[str]]:
    """Validate the round and set the flag; return the pairing entry and affected match ids."""
    if n not in (t.current_round, t.current_round + 1) or n < 1:
        raise HTTPException(400, f"Round {n} is not the current or the next round")
    try:
        entry_id = t._resolve_entry_id(subject_id)
    except ValueError as e:
        raise HTTPException(409, str(e))
    try:
        affected = t.set_unavailable(entry_id, n, available=available, note=note)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(409, str(e))
    await save_tournament(tid)
    return entry_id, affected


def _flagger_name(t: MexicanoLeague, entry_id: str, player_id: str) -> str:
    """Display name of who flagged: the player, or "member (team)" in team mode."""
    entry_name = t._player_map[entry_id].name if entry_id in t._player_map else ""
    if entry_id == player_id:
        return entry_name
    members = t.team_roster.get(entry_id) or []
    names = t.team_member_names.get(entry_id) or []
    if player_id in members and members.index(player_id) < len(names):
        return f"{names[members.index(player_id)]} ({entry_name})"
    return entry_name


def _flag_response(t: MexicanoLeague, entry_id: str, n: int, affected: list[str]) -> dict:
    flag = t.unavailable_flags(n).get(entry_id)
    return {
        "round_number": n,
        "player_id": entry_id,
        "unavailable": flag is not None,
        "note": flag.note if flag else "",
        "affected_match_ids": affected,
    }


@router.post("/{tid}/mex/rounds/{n}/unavailable")
async def mex_league_player_unavailable(
    tid: str,
    n: int,
    req: PlayerUnavailableRequest,
    player: PlayerIdentity | None = Depends(get_current_player),
) -> dict:
    """A player flags themselves "can't play" for the current or the next round (or clears it).

    Player token only: an organizer JWT is not a player token and gets 403.
    The subject is always the token's player (a team member flags their team).
    409 once the player has a score in the round, or when they were removed.
    The owner and co-editors are emailed when a flag is set.
    """
    if player is None or player.tournament_id != tid:
        raise HTTPException(403, "Player authentication required")
    limiter_key = f"{tid}:{player.player_id}"
    _flag_rate_limiter.check(limiter_key, "Too many availability changes — try again later")
    _flag_rate_limiter.record(limiter_key)
    async with get_tournament_lock(tid):
        data, t = _get_league(tid)
        if any(p.id == player.player_id for p in t._removed_players):
            raise HTTPException(409, "You were removed from this tournament")
        entry_id, affected = await _set_flag(tid, t, player.player_id, n, req.available, req.note)
        response = _flag_response(t, entry_id, n, affected)
        player_name = _flagger_name(t, entry_id, player.player_id)
    if not req.available:
        email_organizers_unavailable(
            tid,
            data,
            player_name=player_name,
            round_number=n,
            note=req.note,
            affected_matches=len(affected),
        )
        notify_league_unavailable(tid, data, player_name, n)
    return response


@router.get("/{tid}/mex/rounds/my-availability")
async def mex_league_my_availability(tid: str, player: PlayerIdentity | None = Depends(get_current_player)) -> dict:
    """The calling player's own flags for the current and the next round (player token only)."""
    if player is None or player.tournament_id != tid:
        raise HTTPException(403, "Player authentication required")
    _data, t = _get_league(tid)
    try:
        entry_id = t._resolve_entry_id(player.player_id)
    except ValueError:
        return {"player_id": player.player_id, "rounds": []}
    rounds = []
    for n in (t.current_round, t.current_round + 1):
        if n < 1:
            continue
        flag = t.unavailable_flags(n).get(entry_id)
        rounds.append({"round_number": n, "unavailable": flag is not None, "note": flag.note if flag else ""})
    return {"player_id": entry_id, "rounds": rounds}


@router.post("/{tid}/mex/rounds/{n}/flags")
async def mex_league_admin_flag(tid: str, n: int, req: AdminUnavailableRequest, user=Depends(get_current_user)) -> dict:
    """An organizer sets or clears a player's "can't play" flag for the current or the next round."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        _data, t = _get_league(tid)
        entry_id, affected = await _set_flag(tid, t, req.player_id, n, req.available, req.note)
        return _flag_response(t, entry_id, n, affected)


@router.patch("/{tid}/mex/settings")
async def mex_update_settings(tid: str, req: PatchMexSettingsRequest, user=Depends(get_current_user)) -> dict:
    """Replace all advanced Mexicano settings (pairing weights, scoring modifiers, round count)."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        t: MexicanoTournament = _get_tournament(tid, _MEX)["tournament"]
        t.num_rounds = req.num_rounds
        t.skill_gap = req.skill_gap
        t.win_bonus = req.win_bonus
        t.strength_weight = req.strength_weight
        t.loss_discount = req.loss_discount
        t.balance_tolerance = req.balance_tolerance
        t.teammate_repeat_weight = req.teammate_repeat_weight
        t.opponent_repeat_weight = req.opponent_repeat_weight
        t.repeat_decay = req.repeat_decay
        t.partner_balance_weight = req.partner_balance_weight
        t.strength_min_matches = req.strength_min_matches
        t.strength_win_factor = req.strength_win_factor
        t.strength_draw_factor = req.strength_draw_factor
        t.strength_loss_factor = req.strength_loss_factor
        await save_tournament(tid)
    return {
        "num_rounds": t.num_rounds,
        "skill_gap": t.skill_gap,
        "win_bonus": t.win_bonus,
        "strength_weight": t.strength_weight,
        "loss_discount": t.loss_discount,
        "balance_tolerance": t.balance_tolerance,
        "teammate_repeat_weight": t.teammate_repeat_weight,
        "opponent_repeat_weight": t.opponent_repeat_weight,
        "repeat_decay": t.repeat_decay,
        "partner_balance_weight": t.partner_balance_weight,
        "strength_min_matches": t.strength_min_matches,
        "strength_win_factor": t.strength_win_factor,
        "strength_draw_factor": t.strength_draw_factor,
        "strength_loss_factor": t.strength_loss_factor,
    }


@router.patch("/{tid}/mex/courts")
async def mex_update_courts(tid: str, req: UpdateCourtsRequest, user=Depends(get_current_user)) -> dict:
    """Replace the court list for future rounds and play-off bracket generation."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data = _get_tournament(tid, _MEX)
        t: MexicanoTournament = data["tournament"]
        if is_league(t):
            raise HTTPException(400, "League rounds are time windows and have no courts")
        courts = [Court(name=n) for n in req.court_names]
        t.update_courts(courts)
        data["assign_courts"] = len(courts) > 0
        await save_tournament(tid)
    return {"courts": [{"id": c.id, "name": c.name} for c in t.courts]}


@router.get("/{tid}/mex/propose-pairings")
async def mex_propose_pairings(
    tid: str,
    n: int = 3,
    sit_out_ids: str | None = None,
    partner_balance_weight: float | None = None,
    user: User = Depends(get_current_user),
) -> dict:
    """
    Generate up to *n* distinct pairing proposals for the next round.
    The first entry is marked ``recommended=True``.
    Pass the chosen ``option_id`` to POST /mex/next-round to commit it.
    Also includes player_stats for repeat-match history display.

    Query params:
      sit_out_ids: comma-separated player IDs to force as sit-outs.
      partner_balance_weight: temporary override for within-team balance weight
        (applied only for this proposal generation, not persisted).

    Editors only: each call replaces the cached proposals that
    POST /mex/next-round commits by ``option_id``.
    """
    _require_editor_access(tid, user)
    t: MexicanoTournament = _get_tournament(tid, _MEX)["tournament"]
    forced = None
    if sit_out_ids:
        forced = [s.strip() for s in sit_out_ids.split(",") if s.strip()]
    _prev_pbw = t.partner_balance_weight
    if partner_balance_weight is not None:
        t.partner_balance_weight = max(0.0, partner_balance_weight)
    try:
        proposals = t.propose_pairings(
            n_options=max(1, min(n, 10)),
            forced_sit_out_ids=forced,
        )
    except (RuntimeError, ValueError) as e:
        raise HTTPException(400, str(e))
    finally:
        t.partner_balance_weight = _prev_pbw
    return {
        "proposals": proposals,
        "player_stats": t.player_stats(),
    }


@router.post("/{tid}/mex/next-round")
async def mex_next_round(tid: str, req: NextRoundRequest = NextRoundRequest(), user=Depends(get_current_user)) -> dict:
    """Commit the chosen pairing proposal and generate the next Mexicano round."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data = _get_tournament(tid, _MEX)
        t: MexicanoTournament = data["tournament"]
        if t.pending_matches():
            raise HTTPException(400, "Current round has unfinished matches")
        try:
            t.generate_next_round(option_id=req.option_id)
        except (RuntimeError, KeyError, ValueError) as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
    # A league round starts as a draft: players hear about it when it is published.
    if not is_league(t):
        notify_matches_ready(tid, data, t.current_round_matches())
    return {"current_round": t.current_round}


@router.post("/{tid}/mex/custom-round")
async def mex_custom_round(tid: str, req: CustomRoundRequest, user=Depends(get_current_user)) -> dict:
    """Commit a manually-specified round with user-defined pairings."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data = _get_tournament(tid, _MEX)
        t: MexicanoTournament = data["tournament"]
        if t.pending_matches():
            raise HTTPException(400, "Current round has unfinished matches")
        try:
            t.generate_custom_round(
                match_specs=[m.model_dump() for m in req.matches],
                sit_out_ids=req.sit_out_ids,
            )
        except (RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
    notify_matches_ready(tid, data, t.current_round_matches())
    return {"current_round": t.current_round}


@router.get("/{tid}/mex/recommend-playoffs")
async def mex_recommend_playoffs(tid: str, n_teams: int = 4) -> dict:
    """Get recommended teams for Mexicano play-offs."""
    t: MexicanoTournament = _get_tournament(tid, _MEX)["tournament"]
    return {"recommended_teams": t.recommend_playoff_teams(n_teams)}


@router.post("/{tid}/mex/start-playoffs")
async def mex_start_playoffs(tid: str, req: StartMexicanoPlayoffsRequest, user=Depends(get_current_user)) -> dict:
    """Start play-offs after Mexicano rounds are complete."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data = _get_tournament(tid, _MEX)
        t: MexicanoTournament = data["tournament"]
        with start_errors():
            if req.advancing_player_ids is not None or req.espejo_split:
                check_standings(t, req)
                t.start_planned_playoffs(t.plan_playoffs(**start_options(req)))
            else:
                t.start_playoffs(
                    team_player_ids=req.team_player_ids,
                    n_teams=req.n_teams,
                    double_elimination=bool(req.double_elimination),
                    extra_participants=[ep.model_dump() for ep in req.extra_participants or []] or None,
                    playoff_teams=req.playoff_teams,
                )
        await save_tournament(tid)
    notify_matches_ready(tid, data, t.pending_playoff_matches())
    return {"phase": t.phase}


@router.post("/{tid}/mex/end")
async def mex_end(tid: str, user=Depends(get_current_user)) -> dict:
    """End Mexicano rounds and open optional play-off decision step."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        t: MexicanoTournament = _get_tournament(tid, _MEX)["tournament"]
        try:
            t.end_mexicano()
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
    return {"phase": t.phase, "mexicano_ended": t.mexicano_ended}


@router.post("/{tid}/mex/undo-end")
async def mex_undo_end(tid: str, user=Depends(get_current_user)) -> dict:
    """Revert end-mexicano decision, allowing more rounds."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        t: MexicanoTournament = _get_tournament(tid, _MEX)["tournament"]
        try:
            t.undo_end_mexicano()
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
    return {"phase": t.phase, "mexicano_ended": t.mexicano_ended}


@router.post("/{tid}/mex/finish")
async def mex_finish(tid: str, user=Depends(get_current_user)) -> dict:
    """Finish tournament as-is without play-offs."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        t: MexicanoTournament = _get_tournament(tid, _MEX)["tournament"]
        try:
            t.finish_without_playoffs()
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
    elo_finish_tournament(tid)
    return {"phase": t.phase, "is_finished": t.is_finished}


@router.get("/{tid}/mex/playoffs")
async def mex_playoffs(tid: str, user: User | None = Depends(get_current_user_optional)) -> dict:
    """Get play-off bracket status and matches."""
    t: MexicanoTournament = _get_tournament(tid, _MEX)["tournament"]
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


@router.get("/{tid}/mex/playoffs-schema")
async def mex_playoffs_schema(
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
    """Generate a schema image/document for the active Mexicano play-off bracket."""
    t: MexicanoTournament = _get_tournament(tid, _MEX)["tournament"]
    if schedule_hidden_for(tid, user):
        raise HTTPException(404, "Play-off bracket is not published")
    if t.playoff_bracket is None:
        raise HTTPException(400, "Play-offs have not started")

    active_bracket = t.playoff_bracket
    if isinstance(active_bracket, EspejoParallelBracket):
        # Two single-elimination brackets: draw one per ``side``.
        active_bracket, title = _espejo_schema_target(active_bracket, side, title)
        drawn_side = None
    else:
        # Double elimination splits one combined layout into winners/losers views.
        drawn_side = side
    participant_names = [" & ".join(p.name for p in team) for team in active_bracket.original_teams]
    if len(participant_names) < 2:
        raise HTTPException(400, "Need at least 2 participants for play-off schema")

    double = isinstance(active_bracket, DoubleEliminationBracket)
    elim = EliminationType.DOUBLE if double else EliminationType.SINGLE
    num_winners = int(getattr(active_bracket, "num_winners", 1) or 1)
    third_place = bool(getattr(active_bracket, "third_place", False))
    version = _tournament_versions.get(tid, 0)
    key = _schema_cache_key(
        "mex",
        tid,
        version,
        side or "default",
        tuple(participant_names),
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
        participant_names=participant_names,
        elimination=elim,
        match_labels=_build_match_labels(active_bracket),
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


@router.post("/{tid}/mex/record-playoff")
async def mex_record_playoff(
    tid: str,
    req: RecordScoreRequest,
    user: User | None = Depends(get_current_user_optional),
    player: PlayerIdentity | None = Depends(get_current_player),
) -> dict:
    """Record a play-off match result."""
    async with get_tournament_lock(tid):
        data = _get_tournament(tid, _MEX)
        t: MexicanoTournament = data["tournament"]
        match = _find_match(t, req.match_id)
        if match is None:
            raise HTTPException(404, "Match not found")
        if (replay := _begin_score(tid, match, req, user, player)) is not None:
            return replay
        if _is_off_format_player_submit(data, match, "mex-playoff", InputFormat.POINTS, user, player):
            _hold_for_format_review(match, player.player_id, (req.score1, req.score2), submission_id=req.submission_id)
            await save_tournament(tid)
            return {"ok": True, "review": True}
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
        await save_tournament(tid)
        elo_after_score(tid, data, match)
        await update_live_stats(tid)
    winners = tournament_winners(t)
    if winners:
        elo_finish_tournament(tid)
        notify_winners(tid, data, [[p.name for p in team] for team in winners])
    return {"ok": True, "phase": t.phase}


@router.post("/{tid}/mex/record-playoff-tennis")
async def mex_record_playoff_tennis(
    tid: str,
    req: RecordTennisScoreRequest,
    user: User | None = Depends(get_current_user_optional),
    player: PlayerIdentity | None = Depends(get_current_player),
) -> dict:
    """Record a Mexicano play-off match using tennis-style set scores."""
    async with get_tournament_lock(tid):
        data = _get_tournament(tid, _MEX)
        t: MexicanoTournament = data["tournament"]
        match = _find_match(t, req.match_id)
        if match is None:
            raise HTTPException(404, "Match not found")
        if (replay := _begin_score(tid, match, req, user, player)) is not None:
            return replay
        total1, total2, sets_tuples, _, decider = _prepare_set_score(
            data, match, req.sets, req.decider if user is None else None
        )
        if _is_off_format_player_submit(data, match, "mex-playoff", InputFormat.SETS, user, player, decider):
            _hold_for_format_review(
                match, player.player_id, (total1, total2), sets_tuples, decider, submission_id=req.submission_id
            )
            await save_tournament(tid)
            return {"ok": True, "review": True}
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
        await save_tournament(tid)
        elo_after_score(tid, data, match)
        await update_live_stats(tid)
    winners = tournament_winners(t)
    if winners:
        elo_finish_tournament(tid)
        notify_winners(tid, data, [[p.name for p in team] for team in winners])
    return {
        "ok": True,
        "phase": t.phase,
        "score": [total1, total2],
        "sets": [list(s) for s in sets_tuples],
    }
