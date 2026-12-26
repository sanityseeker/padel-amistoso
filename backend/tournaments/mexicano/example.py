"""A fixed example evening that shows what the Mexicano settings change.

Everything runs on throwaway :class:`MexicanoTournament` instances: nothing is
stored, rated or announced.  The same options always give the same result.
"""

from __future__ import annotations

import random
from collections.abc import Mapping

from pydantic import BaseModel

from ...models import Court, Player
from . import MexicanoTournament

PLAYER_NAMES = ("Ana", "Beto", "Carla", "Diego", "Elena", "Fabio", "Gala", "Hugo")
POINTS_PER_MATCH = 32
COURT_COUNT = 2

_Teams = tuple[tuple[str, str], tuple[str, str]]

# Each match is ((team 1, team 2), score).
_HISTORY: tuple[tuple[tuple[_Teams, tuple[int, int]], ...], ...] = (
    (
        ((("Ana", "Hugo"), ("Diego", "Elena")), (17, 15)),
        ((("Beto", "Gala"), ("Carla", "Fabio")), (13, 19)),
    ),
    (
        ((("Carla", "Gala"), ("Hugo", "Diego")), (16, 16)),
        ((("Fabio", "Beto"), ("Ana", "Elena")), (15, 17)),
    ),
    (
        ((("Gala", "Diego"), ("Elena", "Beto")), (9, 23)),
        ((("Ana", "Fabio"), ("Hugo", "Carla")), (18, 14)),
    ),
    (
        ((("Elena", "Gala"), ("Ana", "Carla")), (8, 24)),
        ((("Beto", "Hugo"), ("Fabio", "Diego")), (13, 19)),
    ),
)

_SAMPLE_TEAMS: _Teams = (("Gala", "Diego"), ("Ana", "Carla"))

# The open-ended settings stop having any further effect long before this.  The
# cap keeps absurd values from overflowing the engine's float arithmetic.
_SETTING_CEILING = 1_000_000


class ExampleStanding(BaseModel):
    player: str
    total: int
    wins: int
    draws: int
    losses: int
    rank: int


class ExampleCredit(BaseModel):
    """How one player's points for the sample match come about."""

    raw: int
    scale: float
    relative_strength: float
    strength_mult: float
    loss_disc: float
    win_bonus: int
    final: int


class ExampleSample(BaseModel):
    team1: list[str]
    team2: list[str]
    score: tuple[int, int]
    credits: dict[str, ExampleCredit]


class ExampleMatch(BaseModel):
    team1: list[str]
    team2: list[str]
    # Points between the highest and lowest player on the court (what skill_gap limits).
    points_spread: float
    # The larger points difference between two partners in this match.
    partner_gap: float
    # How many times the two pairs of this match have already played as partners.
    partner_repeats: int


class ExampleNextRound(BaseModel):
    matches: list[ExampleMatch]
    # Points difference between the two teams, summed over the courts.
    score_gap: float
    skill_gap_violations: int


class MexicanoExample(BaseModel):
    standings: list[ExampleStanding]
    sample: ExampleSample
    next_round: ExampleNextRound


def _played_evening(settings: Mapping[str, int | float | None]) -> MexicanoTournament:
    """A fresh tournament with the fixed history recorded."""
    tournament = MexicanoTournament(
        [Player(name=name, id=name) for name in PLAYER_NAMES],
        [Court(name=f"Court {i + 1}") for i in range(COURT_COUNT)],
        total_points_per_match=POINTS_PER_MATCH,
        num_rounds=0,
        **settings,
    )
    tournament._rng = random.Random(0)
    for matches in _HISTORY:
        _play_round(tournament, matches)
    return tournament


def _play_round(tournament: MexicanoTournament, matches: tuple[tuple[_Teams, tuple[int, int]], ...]) -> list[str]:
    """Commit a manual round, record its scores and return the match ids."""
    created = tournament.generate_custom_round(
        [{"team1_ids": list(team1), "team2_ids": list(team2)} for (team1, team2), _ in matches]
    )
    for match, (_, score) in zip(created, matches, strict=True):
        tournament.record_result(match.id, score)
    return [match.id for match in created]


def _standings(tournament: MexicanoTournament) -> list[ExampleStanding]:
    return [
        ExampleStanding(
            player=row["player"],
            total=row["total_points"],
            wins=row["wins"],
            draws=row["draws"],
            losses=row["losses"],
            rank=row["rank"],
        )
        for row in tournament.leaderboard()
    ]


def _sample(tournament: MexicanoTournament, score: tuple[int, int]) -> ExampleSample:
    """Record one more match on *tournament* and report the credits."""
    (match_id,) = _play_round(tournament, ((_SAMPLE_TEAMS, score),))
    team1, team2 = _SAMPLE_TEAMS
    return ExampleSample(
        team1=list(team1),
        team2=list(team2),
        score=score,
        credits=tournament.get_match_breakdown(match_id),
    )


def _next_round(tournament: MexicanoTournament) -> ExampleNextRound:
    """The recommended proposal, as the pairing dialog preselects it."""
    plan = next(p for p in tournament.propose_pairings() if p["recommended"])
    estimated = tournament._estimated_scores()
    played_together = tournament._partner_history
    matches: list[ExampleMatch] = []
    for match in plan["matches"]:
        teams = (match["team1_ids"], match["team2_ids"])
        court = [estimated[pid] for team in teams for pid in team]
        matches.append(
            ExampleMatch(
                team1=match["team1_names"],
                team2=match["team2_names"],
                points_spread=max(court) - min(court),
                partner_gap=max(abs(estimated[a] - estimated[b]) for a, b in teams),
                partner_repeats=sum(played_together[a].get(b, 0) for a, b in teams),
            )
        )
    return ExampleNextRound(
        matches=matches,
        score_gap=plan["score_imbalance"],
        skill_gap_violations=plan["skill_gap_violations"],
    )


def build_mexicano_example(
    options: Mapping[str, int | float | None],
    sample_score: tuple[int, int],
) -> MexicanoExample:
    """Run the example evening with *options* (keyword settings of ``MexicanoTournament``)."""
    settings = {name: value if value is None else min(value, _SETTING_CEILING) for name, value in options.items()}
    tournament = _played_evening(settings)
    return MexicanoExample(
        standings=_standings(tournament),
        sample=_sample(_played_evening(settings), sample_score),
        next_round=_next_round(tournament),
    )
