"""Ratings of the formats other than Pozo are pinned to fixed numbers.

A change of the ELO code must not move them: a replay after any score
correction would otherwise rewrite the ratings players already have.  The
numbers were computed with the code from before the Pozo weight was added.
The tournaments are plain stand-ins with fixed matches, so that a change of the
pairing rules cannot move the numbers.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import backend.api.db as db_mod
from backend.api import state as state_mod
from backend.api.club_elo import recompute_club_elo
from backend.api.community_elo import replay_community
from backend.api.elo_integration import elo_after_score, elo_init_tournament
from backend.models import Match, MatchFormatOverride, MatchStatus, Player, TournamentType
from tests.test_club_elo import _make_club
from tests.test_elo_consistency import _insert_tournament

_CLUB = "snapclub"
_T0 = 1_700_000_000

# Scores as ``(score, sets)``; a match scored in sets stores the sets won as its score.
_POINTS = [((17, 7), None), ((11, 13), None), ((20, 4), None), ((12, 12), None), ((9, 15), None)]
_LEAGUE = [
    ((2, 0), [(6, 3), (6, 4)]),
    ((1, 0), [(6, 4)]),
    ((2, 1), [(6, 4), (3, 6), (10, 7)]),
    ((0, 1), [(5, 7)]),
]
_SHORT = [((5, 3), None), ((2, 6), None), ((7, 1), None)]


def _match(tid: str, number: int, players: list[Player], result: tuple) -> Match:
    """Match *number* of an event: the partners rotate so that the ratings spread."""
    a, b, c, d = players
    team1, team2 = [([a, b], [c, d]), ([a, c], [b, d]), ([a, d], [b, c])][number % 3]
    score, sets = result
    match = Match(team1=team1, team2=team2, id=f"{tid}-m{number}")
    match.score, match.sets = score, sets
    return match


def _events() -> dict[str, dict]:
    """``{tournament id: tournament data}`` for every rated format but Pozo."""

    def players(tid: str) -> list[Player]:
        return [Player(name=f"{tid} {n}", id=f"{tid}-p{n}") for n in range(4)]

    def matches(tid: str, results: list, count: int, start: int = 0) -> list[Match]:
        roster = players(tid)
        return [_match(tid, start + n, roster, results[(n * 7 // 3) % len(results)]) for n in range(count)]

    def event(tid: str, ttype: TournamentType, **attrs: object) -> dict:
        tournament = SimpleNamespace(players=players(tid), team_mode=False, **attrs)
        return {"type": ttype, "tournament": tournament, "sport": "padel", "club_id": _CLUB, "community_id": "open"}

    # Long enough for experienced players, whose small deltas meet the floor.
    mex = matches("mex", _POINTS, 48)
    short = matches("mex", _SHORT, 6, start=48)
    for m in short:
        m.format_override = MatchFormatOverride(points_target=8)
    return {
        "mex": event(
            "mex",
            TournamentType.MEXICANO,
            rounds=[[m] for m in mex + short],
            total_points_per_match=24,
            playoff_bracket=SimpleNamespace(matches=matches("mex", _LEAGUE, 2, start=54)),
        ),
        "league": event(
            "league",
            TournamentType.MEXICANO,
            rounds=[[m] for m in matches("league", _LEAGUE, 12)],
            playoff_bracket=None,
        ),
        "gp": event(
            "gp",
            TournamentType.GROUP_PLAYOFF,
            groups=[SimpleNamespace(matches=matches("gp", _LEAGUE, 6))],
            playoff_bracket=SimpleNamespace(matches=matches("gp", _SHORT, 3, start=6)),
        ),
        "po": event(
            "po",
            TournamentType.PLAYOFF,
            bracket=SimpleNamespace(matches=matches("po", _SHORT, 3) + matches("po", _LEAGUE, 4, start=3)),
        ),
    }


def _play_all() -> None:
    """Score every match of every event, one at a time, as the routes do."""
    _make_club(_CLUB)
    clock = _T0
    for tid, data in _events().items():
        _insert_tournament(tid, club_id=_CLUB)
        state_mod._tournaments[tid] = data
        elo_init_tournament(tid, [p.id for p in data["tournament"].players], "padel")
        tournament = data["tournament"]
        matches = [m for r in getattr(tournament, "rounds", []) for m in r]
        matches += [m for g in getattr(tournament, "groups", []) for m in g.matches]
        for attr in ("playoff_bracket", "bracket"):
            bracket = getattr(tournament, attr, None)
            matches += bracket.matches if bracket else []
        for match in matches:
            clock += 60
            match.status, match.scored_at = MatchStatus.COMPLETED, clock
            elo_after_score(tid, data, match)


def _log_rows() -> list[tuple]:
    with db_mod.get_db() as conn:
        rows = conn.execute(
            "SELECT tournament_id, match_id, player_id, elo_before, elo_after, club_elo_before, club_elo_after"
            " FROM player_elo_log WHERE is_manual = 0 ORDER BY updated_at, player_id"
        ).fetchall()
    return [tuple(r) for r in rows]


def _final_ratings(rows: list[tuple]) -> dict[str, tuple[float, float]]:
    return {row[2]: (row[4], row[6]) for row in rows}


# {player id: (community rating, club rating)} after the last match.
EXPECTED: dict[str, tuple[float, float]] = {
    "mex-p0": (1024.268179313017, 1024.268179313017),
    "mex-p1": (1004.8111337670525, 1004.8111337670525),
    "mex-p2": (997.695986572038, 997.695986572038),
    "mex-p3": (973.2247003478919, 973.2247003478919),
    "league-p0": (1075.19422401182, 1075.19422401182),
    "league-p1": (976.7707280074881, 976.7707280074881),
    "league-p2": (971.5493318198597, 971.5493318198597),
    "league-p3": (976.4857161608318, 976.4857161608318),
    "gp-p0": (1038.4984096339374, 1038.4984096339374),
    "gp-p1": (986.0147266995413, 986.0147266995413),
    "gp-p2": (1020.1933285543471, 1020.1933285543471),
    "gp-p3": (955.2935351121743, 955.2935351121743),
    "po-p0": (1042.2048054125155, 1042.2048054125155),
    "po-p1": (981.6635297223019, 981.6635297223019),
    "po-p2": (1000.7638813741011, 1000.7638813741011),
    "po-p3": (975.3677834910815, 975.3677834910815),
}


def test_the_other_formats_keep_their_ratings_live_and_replayed() -> None:
    _play_all()
    live = _log_rows()

    replay_community("open")
    recompute_club_elo(_CLUB)

    assert _log_rows() == live
    final = _final_ratings(live)
    assert sorted(final) == sorted(EXPECTED)
    for player_id, ratings in EXPECTED.items():
        assert final[player_id] == pytest.approx(ratings, abs=1e-9), player_id
