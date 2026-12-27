"""Ratings of the Pozo format: the low weight of a ladder match, on every rating path.

Events run on the real engine.  Scores go through the same functions as the
routes use (``elo_after_score``, the community replay and the club replay).
"""

from __future__ import annotations

import pytest

import backend.api.community_elo as community_elo_mod
import backend.api.club_elo as club_elo_mod
import backend.api.db as db_mod
from backend.api import state as state_mod
from backend.api.club_elo import recompute_club_elo
from backend.api.community_elo import replay_community
from backend.api.elo_integration import (
    elo_after_score,
    elo_init_tournament,
    elo_match_weight,
    elo_min_delta,
    elo_recalculate_tournament,
)
from backend.models import Court, Match, Player, TournamentType
from backend.tournaments.elo import compute_match_elo_updates
from backend.tournaments.pozo import PozoTournament
from tests.test_club_elo import _make_club
from tests.test_elo_consistency import _insert_tournament

_TID = "pz"
_CLUB = "pozoclub"
_T0 = 1_700_000_000


def _event(mode: str = "individuals", **options: object) -> PozoTournament:
    """Two courts: 8 players, 4 fixed pairs or 4 singles players."""
    count = 8 if mode == "individuals" else 4
    players = [Player(name=f"P{n}", id=f"p{n}") for n in range(count)]
    options.setdefault("seed", 3)
    t = PozoTournament(players, [Court(name="C1"), Court(name="C2")], team_mode=mode != "individuals", **options)
    if mode == "teams":
        t.team_roster = {p.id: [f"{p.id}a", f"{p.id}b"] for p in players}
        t.team_member_names = {p.id: [f"{p.name} A", f"{p.name} B"] for p in players}
    return t


def _register(t: PozoTournament, tid: str = _TID) -> dict:
    """Store *t* in a club, as a created event is."""
    data = {"type": TournamentType.POZO, "tournament": t, "sport": "padel", "club_id": _CLUB, "community_id": "open"}
    _make_club(_CLUB)
    _insert_tournament(tid, club_id=_CLUB)
    state_mod._tournaments[tid] = data
    roster = t.team_roster
    elo_init_tournament(tid, [m for p in t.players for m in roster.get(p.id, [p.id])], "padel")
    return data


def _score(data: dict, match: Match, score: tuple[int, int], clock: int, tid: str = _TID) -> None:
    data["tournament"].record_result(match.id, score)
    match.scored_at = _T0 + 60 * clock
    elo_after_score(tid, data, match)


def _play(data: dict, rounds: int, scores: list[tuple[int, int]], tid: str = _TID) -> None:
    clock = 0
    for _ in range(rounds):
        for match in data["tournament"].generate_next_round():
            _score(data, match, scores[clock % len(scores)], clock, tid)
            clock += 1


def _rows(tid: str = _TID) -> list[dict]:
    with db_mod.get_db() as conn:
        rows = conn.execute(
            "SELECT match_id, player_id, elo_before, elo_after, club_elo_before, club_elo_after, updated_at"
            " FROM player_elo_log WHERE tournament_id = ? AND is_manual = 0 ORDER BY updated_at, player_id",
            (tid,),
        ).fetchall()
    return [dict(r) for r in rows]


def _one_match(unit: str, score: tuple[int, int]) -> tuple[dict, Match]:
    t = _event(unit=unit)
    match = t.generate_next_round()[0]
    t.record_result(match.id, score)
    return {"type": TournamentType.POZO, "tournament": t}, match


@pytest.mark.parametrize(
    ("unit", "score", "weight", "changes"),
    [
        # Change of a winner of equal rating: new, after 30 matches, after 60 matches.
        ("points", (7, 5), 0.6 * 12 / 32, (2.6, 1.3, 0.7)),
        ("points", (10, 8), 0.6 * 18 / 32, (3.8, 1.9, 0.9)),
        ("points", (17, 14), 0.6 * 31 / 32, (6.4, 3.2, 1.6)),
        ("games", (3, 2), 0.6 * 30 / 32, (6.8, 3.4, 1.7)),
        ("games", (4, 3), 0.6, (6.9, 3.4, 1.7)),
    ],
)
def test_the_weight_grows_with_the_points_played(
    unit: str, score: tuple[int, int], weight: float, changes: tuple[float, float, float]
) -> None:
    data, match = _one_match(unit, score)

    assert elo_match_weight(data, match) == pytest.approx(weight)
    for played, change in zip((0, 30, 60), changes):
        counts = {p.id: played for p in match.team1 + match.team2}
        winner = compute_match_elo_updates(
            match, {}, counts, False, weight=weight, min_delta=elo_min_delta(data, match)
        )[0]
        assert winner.elo_after - winner.elo_before == pytest.approx(change, abs=0.05)


def test_sets_on_a_ladder_match_do_not_raise_its_weight() -> None:
    data, match = _one_match("points", (7, 5))
    assert match.sets is None  # the engine writes none

    for sets in ([(7, 5)], [(6, 4), (6, 4)]):
        match.sets = sets
        assert elo_match_weight(data, match) == pytest.approx(0.6 * 12 / 32)


@pytest.mark.parametrize(("sets", "weight"), [(None, 0.6), ([(6, 4)], 0.8), ([(6, 4), (6, 4)], 1.0)])
def test_play_off_matches_keep_the_normal_weight_and_floor(sets: list | None, weight: float) -> None:
    data = _register(_event())
    t = data["tournament"]
    _play(data, 2, [(4, 2)])
    t.end_rounds()
    t.start_planned_playoffs(t.plan_playoffs([pid for team in t.playoff_teams(1) for pid in team]))
    final = t.pending_playoff_matches()[0]
    score = (2, 0) if sets and len(sets) > 1 else (1, 0) if sets else (7, 5)
    t.record_playoff_result(final.id, score, sets)
    final.scored_at = _T0 + 100_000

    assert not t.is_ladder_match(final)
    assert elo_match_weight(data, final) == weight
    assert elo_min_delta(data, final) == 1.0

    elo_after_score(_TID, data, final)
    live = _rows()
    assert sum(r["match_id"] == final.id for r in live) == 4
    replay_community("open")
    assert _rows() == live


@pytest.mark.parametrize("mode", ["individuals", "teams", "singles"])
def test_club_and_community_agree_live_and_replayed(mode: str) -> None:
    data = _register(_event(mode))
    _play(data, 4, [(4, 2), (1, 3), (5, 4)])
    live = _rows()

    per_match = {"individuals": 4, "teams": 4, "singles": 2}[mode]
    assert len(live) == 8 * per_match
    for row in live:
        assert row["club_elo_before"] == pytest.approx(row["elo_before"])
        assert row["club_elo_after"] == pytest.approx(row["elo_after"])
    if mode == "teams":
        assert {r["player_id"] for r in live} == {f"p{n}{side}" for n in range(4) for side in "ab"}

    replay_community("open")
    recompute_club_elo(_CLUB)
    assert _rows() == live


@pytest.mark.parametrize(("score", "change"), [((7, 5), 0.65625), ((10, 8), 0.9375)])
def test_an_experienced_player_gets_less_than_one_point_for_a_short_match(
    monkeypatch: pytest.MonkeyPatch, score: tuple[int, int], change: float
) -> None:
    """K = 10, the value after 40 matches: the usual floor of 1.0 would hide the weight."""
    data = _register(_event(unit="points"))
    t = data["tournament"]
    experienced = {p.id: 10 for p in t.players}
    monkeypatch.setattr(community_elo_mod, "get_k_factor_overrides", lambda tid: experienced)
    monkeypatch.setattr(club_elo_mod, "get_k_factor_overrides", lambda tid: experienced)
    match = t.generate_next_round()[0]

    def deltas() -> list[float]:
        return sorted(
            row[after] - row[before]
            for row in _rows()
            for before, after in (("elo_before", "elo_after"), ("club_elo_before", "club_elo_after"))
        )

    expected = pytest.approx([-change] * 4 + [change] * 4)
    _score(data, match, score, 0)
    assert deltas() == expected

    replay_community("open")
    recompute_club_elo(_CLUB)
    assert deltas() == expected


def test_a_walkover_is_never_rated() -> None:
    data = _register(_event())
    t = data["tournament"]
    walked, played = t.generate_next_round()
    t.record_walkover(walked.id, 1)
    elo_after_score(_TID, data, walked)
    _score(data, played, (4, 2), 1)

    assert {r["match_id"] for r in _rows()} == {played.id}
    replay_community("open")
    recompute_club_elo(_CLUB)
    assert {r["match_id"] for r in _rows()} == {played.id}


def test_a_corrected_winner_rates_as_if_it_was_entered_so() -> None:
    data = _register(_event())
    t = data["tournament"]
    first, second = t.generate_next_round()
    _score(data, first, (4, 2), 0)
    _score(data, second, (4, 2), 1)
    wrong = _rows()

    _score(data, first, (2, 4), 0)
    corrected = _rows()

    winners = {p.id for p in first.team2}
    for row in corrected:
        if row["match_id"] == first.id:
            assert (row["elo_after"] > row["elo_before"]) == (row["player_id"] in winners)
            assert (row["club_elo_after"] > row["club_elo_before"]) == (row["player_id"] in winners)
    assert [r for r in corrected if r["match_id"] == second.id] == [r for r in wrong if r["match_id"] == second.id]
    elo_recalculate_tournament(_TID)
    recompute_club_elo(_CLUB)
    assert _rows() == corrected
