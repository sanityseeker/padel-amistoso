"""The rating change of one made-up match, for the ELO calculator.

Pure arithmetic on throwaway :class:`Match` objects with the formula that rates
real matches.  It reads and writes no database, tournament or profile.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..models import Match, MatchStatus, Player, SetDecider
from .elo import (
    RELIABILITY_THRESHOLD,
    SCORE_FORMAT_WEIGHTS,
    EloScoreFormat,
    classify_score_format,
    compute_match_elo_updates,
)
from .set_format import MATCH_TIEBREAK_MIN_POINTS, totals_from_sets, validate_match_sets

Rating = Annotated[int, Field(ge=0, le=4000)]
_Games = Annotated[int, Field(ge=0, le=99)]
_Points = Annotated[int, Field(ge=0, le=1000)]


class EloExampleRequest(BaseModel):
    """The asking player is always side 1: their scores come first."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rating: Rating
    matches_played: int = Field(ge=0, le=10_000)
    partner_rating: Rating | None = None
    opponent_ratings: tuple[Rating, ...] = Field(min_length=1, max_length=2)
    score_format: EloScoreFormat
    points: tuple[_Points, _Points] | None = None
    sets: tuple[tuple[_Games, _Games], ...] = Field(default=(), max_length=3)

    @model_validator(mode="after")
    def sides_and_score_fit(self) -> EloExampleRequest:
        if len(self.opponent_ratings) != (1 if self.partner_rating is None else 2):
            raise ValueError("Singles has one opponent; doubles has a partner and two opponents")
        if self.score_format == EloScoreFormat.POINTS:
            if self.points is None or self.sets:
                raise ValueError("A points match needs points and no sets")
        else:
            if self.points is not None:
                raise ValueError("A match in sets takes no points")
            best_of = 1 if self.score_format == EloScoreFormat.ONE_SET else 3
            validate_match_sets(self.sets, best_of=best_of, decider=_decider(self.sets))
        return self


class EloExample(BaseModel):
    delta: float
    rating_after: float


def _decider(sets: tuple[tuple[int, int], ...]) -> SetDecider:
    """A third set that reaches 10 can only be a match tie-break."""
    if len(sets) == 3 and max(sets[2]) >= MATCH_TIEBREAK_MIN_POINTS:
        return SetDecider.MATCH_TIEBREAK
    return SetDecider.FULL_SET


def build_elo_example(req: EloExampleRequest) -> EloExample:
    """Rate one match and report the change of the asking player.

    The partner and the opponents count as established players.
    """
    me = Player(name="me", id="me")
    team1 = [me]
    ratings: dict[str, float] = {"me": req.rating}
    if req.partner_rating is not None:
        team1.append(Player(name="partner", id="partner"))
        ratings["partner"] = req.partner_rating
    team2 = [Player(name=f"opponent{i}", id=f"opponent{i}") for i in range(len(req.opponent_ratings))]
    ratings |= {p.id: r for p, r in zip(team2, req.opponent_ratings, strict=True)}

    match = Match(team1=team1, team2=team2, id="example", status=MatchStatus.COMPLETED)
    if req.points is not None:
        match.score = req.points
    else:
        match.sets = list(req.sets)
        match.decider = _decider(req.sets)
        match.score = totals_from_sets(req.sets, match.decider)[:2]

    counts = dict.fromkeys(ratings, RELIABILITY_THRESHOLD) | {"me": req.matches_played}
    updates = compute_match_elo_updates(
        match,
        ratings,
        counts,
        team_mode=len(team1) > 1,
        weight=SCORE_FORMAT_WEIGHTS[classify_score_format(match)],
    )
    mine = next(u for u in updates if u.player_id == "me")
    return EloExample(delta=mine.elo_after - mine.elo_before, rating_after=mine.elo_after)
