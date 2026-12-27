"""Play-off preview and seeding, the same for every tournament format.

``{prefix}`` is the format's own path part: ``gp`` (groups), ``mex`` (Mexicano and
League), ``pozo`` or ``po`` (direct play-off, whose bracket exists from the creation on).
Starting the play-offs stays with each format; the helpers below are shared.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException

from ..auth.deps import get_current_user
from ..auth.models import User
from ..models import Player, TournamentType
from ..tournaments.errors import SeedingBlocked
from ..tournaments.group_playoff import GroupPlayoffTournament
from ..tournaments.playoff import bracket_sides, first_matches
from ..tournaments.playoff_start import ExternalEntry, PlayoffBracket, SeedInfo, SeedingMixin
from .helpers import _get_tournament, _require_editor_access
from .push_events import notify_matches_ready
from .schemas import (
    ExternalParticipant,
    PlayoffPreviewResponse,
    PlayoffSeedingResponse,
    SeedMember,
    SeedSide,
    SetPlayoffSeedingRequest,
    StartGroupPlayoffsRequest,
)
from .state import get_tournament_lock, save_tournament

router = APIRouter(prefix="/api/tournaments", tags=["playoff-start"])

_TYPES = {
    "gp": TournamentType.GROUP_PLAYOFF.value,
    "mex": TournamentType.MEXICANO.value,
    "po": TournamentType.PLAYOFF.value,
    "pozo": TournamentType.POZO.value,
}


# ── Shared by the start routes of each format ────────────────────────────────


@contextmanager
def start_errors() -> Iterator[None]:
    """Turn the engine's refusals into a 400 with a readable message."""
    try:
        yield
    except (RuntimeError, KeyError, ValueError) as e:
        # str(KeyError("x")) adds quotes around the message.
        raise HTTPException(400, str(e.args[0]) if e.args else str(e))


def check_standings(t: SeedingMixin, req: StartGroupPlayoffsRequest) -> None:
    """Refuse a start whose seeding was reviewed against older standings (409)."""
    if req.expected_standings is not None and req.expected_standings != t.standings_token():
        raise HTTPException(409, "The results changed; review the seeding again")


def _externals(entries: list[ExternalParticipant] | None) -> list[ExternalEntry] | None:
    return [ExternalEntry(e.name, e.score, e.placeholder_id) for e in entries or []] or None


def start_options(req: StartGroupPlayoffsRequest) -> dict[str, object]:
    """Engine arguments every ``plan_playoffs`` takes."""
    return {
        "advancing_player_ids": req.advancing_player_ids,
        "extra_players": _externals(req.extra_participants),
        "double_elimination": req.double_elimination,
        "espejo": req.espejo,
        "playoff_teams": req.playoff_teams,
        "num_winners": req.num_winners,
        "third_place": req.third_place,
        "espejo_split": req.espejo_split,
        "oro_player_ids": req.oro_player_ids,
        "plata_player_ids": req.plata_player_ids,
        "oro_extra_players": _externals(req.oro_extra_participants),
        "plata_extra_players": _externals(req.plata_extra_participants),
        "plata_third_place": req.plata_third_place,
        "seed_order": req.seed_order,
        "oro_seed_order": req.oro_seed_order,
        "plata_seed_order": req.plata_seed_order,
    }


# ── Responses ────────────────────────────────────────────────────────────────


def _seed_sides(
    info: dict[str, SeedInfo],
    bracket: PlayoffBracket,
    external_scores: dict[str, float],
    placeholders: dict[str, str] | None = None,
) -> list[SeedSide]:
    """Describe the seeding of *bracket*, with the earlier result of every entry."""

    def member(p: Player) -> SeedMember:
        known = info.get(p.id)
        if known is None:
            public_id = (placeholders or {}).get(p.id, p.id)
            return SeedMember(id=public_id, name=p.name, external=True, score=external_scores.get(p.id))
        return SeedMember(
            id=p.id,
            name=p.name,
            group=known.group,
            group_rank=known.group_rank,
            wins=known.wins,
            rank=known.rank,
            points=known.points,
            strength=known.strength,
        )

    return [
        SeedSide(
            side=name,
            entries=[[member(p) for p in team] for team in side.original_teams],
            first_matches=first_matches(side),
        )
        for name, side in bracket_sides(bracket).items()
    ]


def _seeding_response(t: SeedingMixin) -> PlayoffSeedingResponse:
    bracket = t._seeding_bracket()
    return PlayoffSeedingResponse(
        locked=t.seeding_lock_reason(),
        revision=t.seeding_revision(),
        sides=_seed_sides(t.seed_info(), bracket, t.playoff_externals) if bracket is not None else [],
    )


# ── Routes ───────────────────────────────────────────────────────────────────


@router.post("/{tid}/{prefix}/playoff-preview")
async def playoff_preview(
    tid: str,
    prefix: Literal["gp", "mex", "pozo"],
    req: StartGroupPlayoffsRequest,
    user: User = Depends(get_current_user),
) -> PlayoffPreviewResponse:
    """Seeding that the same ``start-playoffs`` request would produce.  Changes nothing."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        t = _get_tournament(tid, _TYPES[prefix])["tournament"]
        options = start_options(req)
        if isinstance(t, GroupPlayoffTournament):
            options["external_placement"] = req.external_placement
        with start_errors():
            plan = t.plan_playoffs(**options)
        return PlayoffPreviewResponse(
            standings_token=t.standings_token(),
            sides=_seed_sides(t.seed_info(), plan.bracket, plan.external_scores, plan.placeholders),
        )


@router.get("/{tid}/{prefix}/playoff-seeding")
async def playoff_seeding(
    tid: str, prefix: Literal["gp", "mex", "po", "pozo"], user: User = Depends(get_current_user)
) -> PlayoffSeedingResponse:
    """Current play-off seeding and whether it can still be edited."""
    _require_editor_access(tid, user)
    return _seeding_response(_get_tournament(tid, _TYPES[prefix])["tournament"])


@router.put("/{tid}/{prefix}/playoff-seeding")
async def set_playoff_seeding(
    tid: str,
    prefix: Literal["gp", "mex", "po", "pozo"],
    req: SetPlayoffSeedingRequest,
    user: User = Depends(get_current_user),
) -> PlayoffSeedingResponse:
    """Reorder the play-off entries before the first result.  The bracket gets new match ids."""
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data = _get_tournament(tid, _TYPES[prefix])
        t: SeedingMixin = data["tournament"]
        if req.seed_order is not None:
            sides = {"main": req.seed_order}
        else:
            sides = {"oro": req.oro_seed_order or [], "plata": req.plata_seed_order or []}
        try:
            changed = t.reseed_playoffs(sides, req.expected_revision)
        except SeedingBlocked as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        await save_tournament(tid)
        response = _seeding_response(t)
    # A direct play-off never announced its first matches at creation, so a new order is no news either.
    if prefix != "po":
        notify_matches_ready(tid, data, changed)
    return response
