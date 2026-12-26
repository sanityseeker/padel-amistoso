"""
Stateless examples that explain tournament settings to organizers.

Nothing here reads or writes tournaments, the database, ratings or notifications.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field, field_validator, model_validator

from ..auth.deps import get_current_user
from ..auth.models import User
from ..tournaments.mexicano.example import POINTS_PER_MATCH, MexicanoExample, build_mexicano_example
from .rate_limit import BoundedRateLimiter
from .schemas import MexicanoOptions

router = APIRouter(prefix="/api/explain", tags=["explain"])

# Keyed per user.  A dragged slider sends at most one request per 150 ms.
_rate_limiter = BoundedRateLimiter(max_attempts=400, window_seconds=60, max_tracked_ips=2048)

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
