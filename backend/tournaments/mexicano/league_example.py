"""Made-up leagues that show what the league settings change.

Everything runs on throwaway :class:`MexicanoLeague` instances: nothing is
stored, rated or announced.  Player ids and every random generator are local
and seeded, so the same options always give the same result.

One simulated league is noisy, so the balance example averages a few of them.
The level difference can still rise a little as the balance rises: no text may
promise a direction.
"""

from __future__ import annotations

import math
import random
from typing import Annotated

from pydantic import BaseModel, Field

from ...models import Match, Player
from .league import LeagueConfig, MatchResolution, MexicanoLeague, ResolutionAction

NAMES = (
    "Ana", "Beto", "Carla", "Diego", "Elena", "Fabio", "Gala", "Hugo",
    "Ines", "Javi", "Kira", "Luis", "Marta", "Nico", "Olga", "Pablo",
    "Rosa", "Saul", "Tere", "Uri", "Vera", "Wim", "Xavi", "Yara",
    "Zoe", "Alex", "Bruno", "Cleo", "Dani", "Edu", "Flor", "Gus",
)  # fmt: skip

MIN_PLAYERS, MAX_PLAYERS = 6, len(NAMES)
MIN_ROUNDS, MAX_ROUNDS = 2, 16

ExampleSize = Annotated[int, Field(ge=MIN_PLAYERS, le=MAX_PLAYERS)]
ExampleRounds = Annotated[int, Field(ge=MIN_ROUNDS, le=MAX_ROUNDS)]

# The same plain seeds for every size.  Large leagues cost more, so fewer are run.
_SEEDS = (0, 1, 2, 3, 4)
_LARGE_LEAGUE = 200  # players x rounds
_LARGE_LEAGUE_SEEDS = 3


class ExampleRound(BaseModel):
    round: int
    # Both None: the player rests in this round (an odd number of players).
    opponent: str | None = None
    # Place by true strength in the made-up league; 1 is the strongest.
    opponent_level: int | None = None
    rematch: bool = False


class LeagueExample(BaseModel):
    players: int
    rounds: int
    # How many simulated leagues the two averages come from.
    leagues: int
    rematches: float
    # Mean difference between the levels of two opponents.
    level_difference: float
    # One player's season in the first of those leagues.
    player: str
    player_level: int
    season: list[ExampleRound]


def _sets(rng: random.Random, match: Match, skill: dict[str, float]) -> list[tuple[int, int]]:
    """A valid best-of-3 score; the stronger side wins each set more often."""
    diff = sum(skill[p.id] for p in match.team1) - sum(skill[p.id] for p in match.team2)
    sets: list[tuple[int, int]] = []
    while max(sum(a > b for a, b in sets), sum(b > a for a, b in sets), 0) < 2:
        games = rng.choice([0, 1, 2, 3, 4])
        sets.append((6, games) if rng.random() < 1 / (1 + math.exp(-diff)) else (games, 6))
    return sets


def _new_league(
    size: int, seed: int, config: LeagueConfig, num_rounds: int = 0
) -> tuple[MexicanoLeague, dict[str, float], random.Random]:
    rng = random.Random(seed)
    players = [Player(name=name, id=name) for name in NAMES[:size]]
    skill = {p.id: rng.gauss(0, 1) for p in players}
    strength = {pid: 1000 + 150 * value for pid, value in skill.items()}
    league = MexicanoLeague(
        players,
        team_mode=True,
        num_rounds=num_rounds,
        initial_strength=strength,
        league_config=config,
    )
    return league, skill, rng


def _finish_round(
    league: MexicanoLeague,
    skill: dict[str, float],
    rng: random.Random,
    resolutions: dict[str, MatchResolution] | None = None,
) -> None:
    league.publish()
    for match in league.rounds[-1]:
        if match.id not in (resolutions or {}):
            league.record_result_sets(match.id, _sets(rng, match, skill))
    league.close_round(resolutions=resolutions)


class _Played(BaseModel):
    rematches: int
    level_differences: list[int]
    player: str
    player_level: int
    season: list[ExampleRound]


def _play_league(players: int, rounds: int, pairing_closeness: int, seed: int) -> _Played:
    config = LeagueConfig(pairing_closeness=pairing_closeness)
    league, skill, rng = _new_league(players, seed, config, num_rounds=rounds)
    ranked = sorted(skill, key=lambda pid: -skill[pid])
    level = {pid: i + 1 for i, pid in enumerate(ranked)}
    # With an odd number the weakest rests in round 1, whatever the balance.  Otherwise a
    # player from the middle, who has opponents on both sides.
    shown = ranked[-1] if players % 2 else ranked[players // 2 - 1]

    met: set[frozenset[str]] = set()
    rematches = 0
    differences: list[int] = []
    season: list[ExampleRound] = []
    for number in range(1, rounds + 1):
        row = ExampleRound(round=number)
        for match in league.create_draft():
            a, b = match.team1[0].id, match.team2[0].id
            pair = frozenset((a, b))
            again = pair in met
            met.add(pair)
            rematches += again
            differences.append(abs(level[a] - level[b]))
            if shown in pair:
                opponent = b if a == shown else a
                row = ExampleRound(round=number, opponent=opponent, opponent_level=level[opponent], rematch=again)
        season.append(row)
        _finish_round(league, skill, rng)
    return _Played(
        rematches=rematches,
        level_differences=differences,
        player=shown,
        player_level=level[shown],
        season=season,
    )


def build_league_example(players: int, rounds: int, pairing_closeness: int) -> LeagueExample:
    """Average a few made-up leagues of *players* singles players with this pairing balance."""
    seeds = _SEEDS if players * rounds <= _LARGE_LEAGUE else _SEEDS[:_LARGE_LEAGUE_SEEDS]
    played = [_play_league(players, rounds, pairing_closeness, seed) for seed in seeds]
    differences = [d for league in played for d in league.level_differences]
    first = played[0]
    return LeagueExample(
        players=players,
        rounds=rounds,
        leagues=len(played),
        rematches=round(sum(league.rematches for league in played) / len(played), 1),
        level_difference=round(sum(differences) / len(differences), 1),
        player=first.player,
        player_level=first.player_level,
        season=first.season,
    )


# ── Minimum participation ────────────────────────────────────────────────────

_ABSENCE_PLAYERS = 8
_ABSENCE_ROUNDS = 6
_ABSENCE_SEED = 7
# Rounds (1-based) in which the absent player's match is not played.
_MISSED_ROUNDS = frozenset({2, 3, 5, 6})


class ParticipationRow(BaseModel):
    rank: int
    player: str
    matches: int
    points_per_match: float
    qualified: bool


class ParticipationExample(BaseModel):
    rounds: int
    # The player who missed rounds.
    absent: str
    rows: list[ParticipationRow]


def build_participation_example(min_participation_pct: int) -> ParticipationExample:
    """A table where the strongest player missed most rounds, ranked by the league's own rule."""
    config = LeagueConfig(min_participation_pct=min_participation_pct)
    league, skill, rng = _new_league(_ABSENCE_PLAYERS, _ABSENCE_SEED, config)
    absent = max(skill, key=skill.__getitem__)
    for number in range(1, _ABSENCE_ROUNDS + 1):
        matches = league.create_draft()
        missed = {
            m.id: MatchResolution(action=ResolutionAction.ANNUL)
            for m in matches
            if number in _MISSED_ROUNDS and absent in {m.team1[0].id, m.team2[0].id}
        }
        _finish_round(league, skill, rng, missed)

    return ParticipationExample(
        rounds=_ABSENCE_ROUNDS,
        absent=absent,
        rows=[
            ParticipationRow(
                rank=row["rank"],
                player=row["player"],
                matches=row["matches_played"],
                points_per_match=round(row["points_per_match"], 2),
                qualified=row["qualified"],
            )
            for row in league.leaderboard()
        ],
    )
