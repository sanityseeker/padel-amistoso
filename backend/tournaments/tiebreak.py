"""
Ordering of standings rows that are level on their primary key.

Under :attr:`TieRule.HEAD_TO_HEAD` the matches between the level entries decide
first (a mini table when more than two are level); the overall criteria follow.
:attr:`TieRule.DIFFERENCE` uses the overall criteria only.  Pure and independent
of the order of the matches.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from typing import Any

from ..models import Match, MatchStatus
from .set_format import games_from_sets, match_decider

# One criterion: the value of every id, higher is better.  The values of one
# criterion must be comparable with each other (bool, int, float, Fraction or tuple).
Criterion = Mapping[str, Any]


class TieRule(StrEnum):
    """How entries that are level on the primary key are ordered."""

    HEAD_TO_HEAD = "head_to_head"
    DIFFERENCE = "difference"


@dataclass(frozen=True)
class SideResult:
    """One completed match as seen by ``team1``.

    ``outcome`` is 1 (team1 won), -1 (team2 won) or 0 (draw); the differences
    are team1 minus team2.  ``game_diff`` is the point difference of a match
    scored in points.
    """

    team1: tuple[str, ...]
    team2: tuple[str, ...]
    outcome: int
    set_diff: int
    game_diff: int


@dataclass
class _MiniRow:
    """Totals of one entry in the matches among the level entries."""

    played: int = 0
    # Two for a win, one for a draw: the win rate stays a whole-number ratio.
    half_points: int = 0
    set_diff: int = 0
    game_diff: int = 0


def _sign(value: int) -> int:
    return (value > 0) - (value < 0)


def side_result(m: Match) -> SideResult | None:
    """The result of *m*, or ``None`` when it has none."""
    if m.status != MatchStatus.COMPLETED or m.score is None:
        return None
    if m.sets:
        games1, games2 = games_from_sets(m.sets, match_decider(m))
        set_diff = sum(_sign(s[0] - s[1]) for s in m.sets)
    else:
        games1, games2 = m.score
        set_diff = 0
    return SideResult(
        team1=tuple(p.id for p in m.team1),
        team2=tuple(p.id for p in m.team2),
        # Sets decide; level sets (or a points score) fall back to games.
        outcome=_sign(set_diff) or _sign(games1 - games2),
        set_diff=set_diff,
        game_diff=games1 - games2,
    )


def _split(ids: list[str], values: Criterion) -> list[list[str]]:
    """Group *ids* by value, best value first; each group keeps the order of *ids*."""
    groups: dict[Any, list[str]] = {}
    for pid in ids:
        groups.setdefault(values[pid], []).append(pid)
    return [groups[value] for value in sorted(groups, reverse=True)]


def _head_to_head(ids: list[str], results: Sequence[SideResult]) -> list[Criterion]:
    """Criteria from the matches among *ids*; empty unless every pair has met."""
    level = set(ids)
    rows = {pid: _MiniRow() for pid in ids}
    met: set[frozenset[str]] = set()
    for result in results:
        first = [pid for pid in result.team1 if pid in level]
        second = [pid for pid in result.team2 if pid in level]
        if not first or not second:
            continue
        met.update(frozenset(pair) for pair in itertools.product(first, second))
        for side, sign in ((first, 1), (second, -1)):
            for pid in side:
                row = rows[pid]
                row.played += 1
                row.half_points += 1 + sign * result.outcome
                row.set_diff += sign * result.set_diff
                row.game_diff += sign * result.game_diff
    if any(frozenset(pair) not in met for pair in itertools.combinations(ids, 2)):
        return []
    return [
        {pid: Fraction(row.half_points, 2 * row.played) for pid, row in rows.items()},
        {pid: Fraction(row.set_diff, row.played) for pid, row in rows.items()},
        {pid: Fraction(row.game_diff, row.played) for pid, row in rows.items()},
    ]


def _resolve(ids: list[str], results: Sequence[SideResult], overall: Sequence[Criterion], rule: TieRule) -> list[str]:
    """Order one set of level ids; every split starts again for each smaller set."""
    if len(ids) < 2:
        return ids
    mini = _head_to_head(ids, results) if rule == TieRule.HEAD_TO_HEAD else []
    for values in (*mini, *overall):
        groups = _split(ids, values)
        if len(groups) > 1:
            return [pid for group in groups for pid in _resolve(group, results, overall, rule)]
    return ids


def rank_ids(
    ids: Sequence[str],
    primary: Criterion,
    results: Sequence[SideResult],
    overall: Sequence[Criterion],
    rule: TieRule,
) -> list[str]:
    """Return *ids* from best to worst.

    Args:
        ids: The entries in tournament entry order, which decides a full tie.
        primary: The key that ranks before any tie-break.
        results: The matches that count in the mini tables.
        overall: Criteria over all matches, in order.
        rule: Whether the mini tables apply.
    """
    return [pid for group in _split(list(ids), primary) for pid in _resolve(group, results, overall, rule)]
