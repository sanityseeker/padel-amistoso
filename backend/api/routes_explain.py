"""
Stateless examples that explain tournament settings to organizers.

Nothing here reads or writes tournaments, the database, ratings or notifications.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from functools import lru_cache
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..auth.deps import get_current_user
from ..auth.models import User
from ..tournaments.elo_example import EloExample, EloExampleRequest, build_elo_example
from ..tournaments.mexicano.league_example import (
    ExampleRounds,
    ExampleSize,
    LeagueExample,
    ParticipationExample,
    build_league_example,
    build_participation_example,
)
from ..tournaments.mexicano.example import POINTS_PER_MATCH, MexicanoExample, build_mexicano_example
from .rate_limit import BoundedRateLimiter
from .schemas import MexicanoOptions

router = APIRouter(prefix="/api/explain", tags=["explain"])

# Keyed per user.  A dragged slider sends at most one request per 150 ms.
_rate_limiter = BoundedRateLimiter(max_attempts=400, window_seconds=60, max_tracked_ips=2048)
# One large made-up league takes up to about half a second of CPU.
_league_rate_limiter = BoundedRateLimiter(max_attempts=60, window_seconds=60, max_tracked_ips=2048)
_table_rate_limiter = BoundedRateLimiter(max_attempts=400, window_seconds=60, max_tracked_ips=2048)
# Anonymous, keyed per client address.  A club Wi-Fi shares one address.
_elo_rate_limiter = BoundedRateLimiter(max_attempts=240, window_seconds=60, max_tracked_ips=2048)

_Points = Annotated[int, Field(ge=0)]


def _spell_non_finite(value: Any) -> Any:
    """Turn NaN/infinity into text, so that the 422 response stays valid JSON."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _spell_non_finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_spell_non_finite(item) for item in value]
    return value


class MexicanoExampleRequest(MexicanoOptions):
    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    sample_score: tuple[_Points, _Points] = (18, 14)

    @model_validator(mode="before")
    @classmethod
    def reject_non_finite(cls, data: Any) -> Any:
        return _spell_non_finite(data)

    @field_validator("sample_score")
    @classmethod
    def score_fills_the_match(cls, v: tuple[int, int]) -> tuple[int, int]:
        if sum(v) != POINTS_PER_MATCH:
            raise ValueError(f"sample_score must sum to {POINTS_PER_MATCH}")
        return v


@lru_cache(maxsize=256)
def _example(req: MexicanoExampleRequest) -> MexicanoExample:
    return build_mexicano_example(req.model_dump(exclude={"sample_score"}), req.sample_score)


@router.post("/mexicano", response_model=MexicanoExample)
def explain_mexicano(req: MexicanoExampleRequest, user: User = Depends(get_current_user)) -> MexicanoExample:
    """Show what a set of Mexicano settings does to a fixed example evening."""
    _rate_limiter.check(user.username, "Too many example requests. Try again in a moment.")
    _rate_limiter.record(user.username)
    return _example(req)


class _ExampleRequest(BaseModel):
    """A small frozen body; NaN and infinity get a 422 like any other wrong value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def reject_non_finite(cls, data: Any) -> Any:
        return _spell_non_finite(data)


class LeagueExampleRequest(_ExampleRequest):
    players: ExampleSize = 8
    rounds: ExampleRounds = 6
    pairing_closeness: int = Field(default=0, ge=0, le=100)


class ParticipationExampleRequest(_ExampleRequest):
    min_participation_pct: int = Field(default=0, ge=0, le=100)


# A league example is up to some seconds of pure Python in the process that also serves live
# scores: compute one at a time, and let only a few requests wait for their turn.
_LeagueKey = tuple[int, int, int]
_league_cache: OrderedDict[_LeagueKey, LeagueExample] = OrderedDict()
_league_cache_lock = threading.Lock()
_league_compute_lock = threading.Lock()
_league_queue = threading.BoundedSemaphore(4)
_LEAGUE_CACHE_SIZE = 512


def _cached_league(key: _LeagueKey) -> LeagueExample | None:
    with _league_cache_lock:
        result = _league_cache.get(key)
        if result is not None:
            _league_cache.move_to_end(key)
        return result


def _league_example(key: _LeagueKey) -> LeagueExample:
    if (result := _cached_league(key)) is not None:
        return result
    if not _league_queue.acquire(blocking=False):
        raise HTTPException(429, "Too many example requests. Try again in a moment.")
    try:
        with _league_compute_lock:
            # Another request may have computed it while this one waited.
            if (result := _cached_league(key)) is not None:
                return result
            result = build_league_example(*key)
            with _league_cache_lock:
                _league_cache[key] = result
                while len(_league_cache) > _LEAGUE_CACHE_SIZE:
                    _league_cache.popitem(last=False)
            return result
    finally:
        _league_queue.release()


@lru_cache(maxsize=101)
def _participation_example(min_participation_pct: int) -> ParticipationExample:
    return build_participation_example(min_participation_pct)


def _limit(limiter: BoundedRateLimiter, user: User) -> None:
    limiter.check(user.username, "Too many example requests. Try again in a moment.")
    limiter.record(user.username)


@router.post("/league", response_model=LeagueExample)
def explain_league(req: LeagueExampleRequest, user: User = Depends(get_current_user)) -> LeagueExample:
    """Show what the pairing balance does to a made-up league."""
    _limit(_league_rate_limiter, user)
    return _league_example((req.players, req.rounds, req.pairing_closeness))


@router.post("/league/participation", response_model=ParticipationExample)
def explain_participation(
    req: ParticipationExampleRequest, user: User = Depends(get_current_user)
) -> ParticipationExample:
    """Show what the minimum participation does to a fixed made-up table."""
    _limit(_table_rate_limiter, user)
    return _participation_example(req.min_participation_pct)


# ── ELO calculator ───────────────────────────────────────────────────────────


class EloCalculatorRequest(EloExampleRequest):
    @model_validator(mode="before")
    @classmethod
    def reject_non_finite(cls, data: Any) -> Any:
        return _spell_non_finite(data)


@lru_cache(maxsize=512)
def _elo_example(req: EloCalculatorRequest) -> EloExample:
    return build_elo_example(req)


@router.post("/elo", response_model=EloExample)
def explain_elo(req: EloCalculatorRequest, request: Request) -> EloExample:
    """The rating change of one made-up match.  Anonymous: pure arithmetic on the sent numbers."""
    address = request.client.host if request.client else "unknown"
    _elo_rate_limiter.check(address, "Too many example requests. Try again in a moment.")
    _elo_rate_limiter.record(address)
    return _elo_example(req)
