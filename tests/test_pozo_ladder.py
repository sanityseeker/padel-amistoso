"""Rules of the Pozo ladder: movement, shuffles, rests, roster changes and places."""

from __future__ import annotations

import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from backend.tournaments.pozo.ladder import (
    FirstDraw,
    LadderMatch,
    LadderRound,
    PartnerHistory,
    check_new_ladder,
    courts_in_play,
    draw_round,
    is_shuffle_round,
    partner_history,
    per_court,
    places,
    rest_counts,
    split,
)


def _on(ladder_round: LadderRound) -> list[list[str]]:
    return [list(m.team1 + m.team2) for m in ladder_round.courts]


def _playing(ladder_round: LadderRound) -> list[str]:
    return [p for court in _on(ladder_round) for p in court]


def _position(ladder_round: LadderRound) -> dict[str, int]:
    return {p: k for k, court in enumerate(_on(ladder_round)) for p in court}


def _teams(ladder_round: LadderRound) -> list[frozenset[str]]:
    return [frozenset(t) for m in ladder_round.courts for t in (m.team1, m.team2)]


def _results(ladder_round: LadderRound, rng: random.Random) -> LadderRound:
    courts = tuple(m.model_copy(update={"winner": rng.choice((1, 2))}) for m in ladder_round.courts)
    return ladder_round.model_copy(update={"courts": courts})


def _targets(previous: LadderRound) -> dict[str, tuple[int, bool]]:
    """Where rule 2.3 sends everyone who played, written independently of the engine."""
    bottom = len(previous.courts) - 1
    targets = {}
    for k, match in enumerate(previous.courts):
        for side, team in ((1, match.team1), (2, match.team2)):
            won = match.winner == side
            for p in team:
                targets[p] = (max(k - 1, 0) if won else min(k + 1, bottom), won)
    return targets


def _check_complete(ladder_round: LadderRound, entries: list[str], courts: int, team_mode: bool) -> None:
    """Every active entry is in exactly one place and every court is full."""
    assert sorted(_playing(ladder_round) + list(ladder_round.rests)) == sorted(entries)
    assert len(ladder_round.courts) == courts_in_play(len(entries), courts, team_mode)
    half = per_court(team_mode) // 2
    assert all(len(m.team1) == half and len(m.team2) == half for m in ladder_round.courts)


def _setups(count: int, rng: random.Random):
    """Random events: 2 to 10 courts, 8 to 40 players (4 to 20 teams or 1 v 1 players)."""
    for i in range(count):
        team_mode = i % 3 == 0
        size = rng.randint(4, 20) if team_mode else rng.randint(8, 40)
        courts = rng.randint(2, 10)
        yield i, team_mode, [f"p{n:02}" for n in range(size)], courts, rng.choice((0, 1, 2, 3, 4, 5, 99))


class TestSize:
    def test_courts_in_play(self) -> None:
        assert courts_in_play(14, 3, False) == 3
        assert courts_in_play(11, 3, False) == 2
        assert courts_in_play(12, 2, False) == 2
        assert courts_in_play(7, 5, True) == 3

    @pytest.mark.parametrize(("entries", "courts", "team_mode"), [(7, 3, False), (20, 1, False), (3, 3, True)])
    def test_new_event_needs_two_courts(self, entries: int, courts: int, team_mode: bool) -> None:
        with pytest.raises(ValueError, match="at least 2 courts"):
            check_new_ladder(entries, courts, team_mode)

    def test_no_match_possible(self) -> None:
        with pytest.raises(ValueError):
            draw_round([], ["a", "b", "c"], 2, team_mode=False, shuffle_every=1, seed=1)

    def test_next_round_needs_every_result(self) -> None:
        entries = list("abcdefgh")
        first = draw_round([], entries, 2, team_mode=False, shuffle_every=1, seed=1)
        with pytest.raises(ValueError, match="needs a result"):
            draw_round([first], entries, 2, team_mode=False, shuffle_every=1, seed=1)


class TestShuffleRounds:
    @pytest.mark.parametrize(
        ("every", "expected"),
        [(1, [2, 3, 4, 5, 6, 7, 8]), (2, [3, 5, 7]), (3, [4, 7]), (10, []), (0, [])],
    )
    def test_intervals(self, every: int, expected: list[int]) -> None:
        flags: list[bool] = []
        for _ in range(8):
            flags.append(is_shuffle_round(flags, every))
        assert [i + 1 for i, flag in enumerate(flags) if flag] == expected

    def test_change_from_three_to_one_in_round_two(self) -> None:
        assert is_shuffle_round([False, False], 1)

    def test_change_counts_from_the_last_shuffle(self) -> None:
        flags = [False, False, False, True, False]  # interval 3 until now, round 4 shuffled
        assert is_shuffle_round(flags, 2)
        assert not is_shuffle_round(flags, 3)
        assert not is_shuffle_round(flags, 0)


# Plan section 2.5: (team 1, team 2) per court, team 1 won.
EVERY_ROUND = [
    "12-1 9-5 | 3-7 2-10 | 8-11 6-4",
    "1-3 12-7 | 8-9 11-5 | 2-6 10-4",
    "3-8 1-9 | 6-12 2-7 | 11-4 5-10",
    "3-6 8-12 | 4-9 11-1 | 7-10 2-5",
]
EVERY_THIRD = [
    "12-1 9-5 | 3-7 2-10 | 8-11 6-4",
    "3-7 12-1 | 8-11 9-5 | 2-10 6-4",
    "8-11 3-7 | 12-1 2-10 | 9-5 6-4",
    "8-12 11-1 | 5-7 9-3 | 10-4 2-6",
    "5-7 8-12 | 10-4 11-1 | 9-3 2-6",
    "5-7 10-4 | 8-12 9-3 | 11-1 2-6",
    "5-12 7-8 | 11-10 1-4 | 9-2 3-6",
]


def _table_round(text: str, shuffled: bool) -> LadderRound:
    courts = []
    for court in text.split("|"):
        team1, team2 = (tuple(team.split("-")) for team in court.split())
        courts.append(LadderMatch(team1=team1, team2=team2, winner=1))
    return LadderRound(courts=tuple(courts), shuffled=shuffled)


class TestExchange:
    """History decides between the two exchanges, whatever the random order."""

    def _split(self, history: PartnerHistory, seed: int) -> set[frozenset[str]]:
        return {frozenset(team) for team in split("abcd", True, history, random.Random(seed))}

    def test_least_often_together(self) -> None:
        history = PartnerHistory(
            times={("a", "c"): 2, ("a", "d"): 1},
            last_round={("a", "c"): 1, ("a", "d"): 5},
            last_partner={"a": "b", "b": "a", "c": "d", "d": "c"},
        )
        for seed in range(20):
            assert self._split(history, seed) == {frozenset("ad"), frozenset("bc")}

    def test_then_longest_ago(self) -> None:
        history = PartnerHistory(
            times={("a", "c"): 1, ("a", "d"): 1},
            last_round={("a", "c"): 4, ("a", "d"): 2},
            last_partner={"a": "b", "b": "a", "c": "d", "d": "c"},
        )
        for seed in range(20):
            assert self._split(history, seed) == {frozenset("ad"), frozenset("bc")}


class TestHandTables:
    """The exact pairs of a shuffle depend on the random order, so the table rounds are fed in
    as input; the draw must give the same four per court and pairs that the rules allow."""

    @pytest.mark.parametrize(("table", "every"), [(EVERY_ROUND, 1), (EVERY_THIRD, 3)])
    def test_movement_and_exchange(self, table: list[str], every: int) -> None:
        players = [str(n) for n in range(1, 13)]
        history = [_table_round(table[0], False)]
        for number, text in enumerate(table[1:], start=2):
            shuffle = (number - 1) % every == 0
            expected = _table_round(text, shuffle)
            for seed in range(20):
                drawn = draw_round(history, players, 3, team_mode=False, shuffle_every=every, seed=seed)
                assert drawn.shuffled == shuffle
                assert [set(c) for c in _on(drawn)] == [set(c) for c in _on(expected)], f"round {number}"
                for court, match in enumerate(drawn.courts):
                    pairs = {frozenset(match.team1), frozenset(match.team2)}
                    table_pairs = {frozenset(expected.courts[court].team1), frozenset(expected.courts[court].team2)}
                    if shuffle:
                        previous = set(_teams(history[-1]))
                        assert not pairs & previous
                        assert not table_pairs & previous
                    else:
                        assert pairs == table_pairs, f"round {number}"
            history.append(expected)


class TestPropertiesWithFixedRoster:
    def test_random_events(self) -> None:
        rng = random.Random("fixed roster")
        for seed, team_mode, entries, courts, every in _setups(300, rng):
            if courts_in_play(len(entries), courts, team_mode) < 2:
                continue
            self._play(seed, team_mode, entries, courts, every, rng)

    def _play(
        self, seed: int, team_mode: bool, entries: list[str], courts: int, every: int, rng: random.Random
    ) -> None:
        options = {"team_mode": team_mode, "shuffle_every": every, "seed": seed}
        rounds = [_results(draw_round([], entries, courts, **options), rng)]
        _check_complete(rounds[0], entries, courts, team_mode)
        for number in range(2, 11):
            previous = rounds[-1]
            drawn = draw_round(rounds, entries, courts, **options)
            assert drawn == draw_round(list(rounds), list(entries), courts, **options)
            _check_complete(drawn, entries, courts, team_mode)
            self._check_movement(previous, drawn)
            self._check_rests(previous, drawn, team_mode)
            self._check_pairs(rounds, drawn, team_mode, every, number)
            assert not {frozenset(c) for c in _on(drawn)} & {frozenset(c) for c in _on(previous)}
            rounds.append(_results(drawn, rng))

    def _check_movement(self, previous: LadderRound, drawn: LadderRound) -> None:
        bottom = len(previous.courts) - 1
        now = _position(drawn)
        targets = _targets(previous)
        for p, position in now.items():
            assert position == (targets[p][0] if p in targets else bottom)
        for p in drawn.rests:
            if p in targets:
                assert targets[p] == (bottom, False)  # due on the bottom court and lost

    def _check_rests(self, previous: LadderRound, drawn: LadderRound, team_mode: bool) -> None:
        resting, size = len(drawn.rests), per_court(team_mode)
        new = [p for p in drawn.rests if p not in previous.rests]
        if resting <= size:
            assert len(new) == resting
        else:
            assert len(new) == size
            # Longest wait comes back first.
            assert list(drawn.rests[: resting - size]) == list(previous.rests[size:])

    def _check_pairs(
        self, rounds: list[LadderRound], drawn: LadderRound, team_mode: bool, every: int, number: int
    ) -> None:
        if team_mode:
            assert not drawn.shuffled
            return
        assert drawn.shuffled == (every > 0 and number > 1 and (number - 1) % every == 0)
        history = partner_history(rounds)
        for match in drawn.courts:
            four = match.team1 + match.team2
            kept = [
                {a, b}
                for a in four
                for b in four
                if a < b and history.last_partner.get(a) == b and history.last_partner.get(b) == a
            ]
            teams = [set(match.team1), set(match.team2)]
            if drawn.shuffled:
                assert not [pair for pair in kept if pair in teams]
            else:
                assert all(pair in teams for pair in kept)


class TestPropertiesWithChanges:
    """Late players, departures, court changes and a new interval in any round."""

    def test_random_events(self) -> None:
        rng = random.Random("changes")
        for seed, team_mode, entries, courts, every in _setups(600, rng):
            if courts_in_play(len(entries), courts, team_mode) < 2:
                continue
            size = per_court(team_mode)
            added = 0
            options = {"team_mode": team_mode, "seed": seed}
            rounds = [_results(draw_round([], entries, courts, shuffle_every=every, **options), rng)]
            for _ in range(9):
                roster = list(entries)
                if rng.random() < 0.5:
                    for _ in range(rng.randint(1, 3)):
                        if len(entries) > size:
                            entries.remove(rng.choice(entries))
                if rng.random() < 0.4:
                    for _ in range(rng.randint(1, 3)):
                        added += 1
                        entries.append(f"late{added}")
                if rng.random() < 0.2:
                    courts = rng.randint(1, 10)
                if rng.random() < 0.2:
                    every = rng.randint(0, 5)
                previous = rounds[-1]
                flags = [r.shuffled for r in rounds]
                drawn = draw_round(rounds, entries, courts, shuffle_every=every, **options)
                assert drawn == draw_round(rounds, entries, courts, shuffle_every=every, **options)
                _check_complete(drawn, entries, courts, team_mode)
                assert drawn.shuffled == (not team_mode and is_shuffle_round(flags, every))
                self._check(previous, drawn, roster, entries, team_mode)
                rounds.append(_results(drawn, rng))

    def _check(
        self,
        previous: LadderRound,
        drawn: LadderRound,
        roster: list[str],
        entries: list[str],
        team_mode: bool,
    ) -> None:
        size = per_court(team_mode)
        before, after = len(previous.courts), len(drawn.courts)
        now = _position(drawn)
        targets = _targets(previous)
        for p, position in now.items():
            if p not in targets:
                continue
            target, _won = targets[p]
            if team_mode:
                assert position <= target or target >= after - 1  # a gap only ever pulls a team up
            elif target < after - 1:
                assert position == target
        if before == after >= 2:
            assert not [p for p in drawn.rests if p in targets and targets[p][1]]  # no rest for winners
        late = [p for p in entries if p not in roster]
        if len(late) <= size:
            assert all(now[p] >= min(before, after) - 1 for p in late if p in now)
        if len(previous.rests) <= size and len(drawn.rests) <= size:
            assert not set(previous.rests) & set(drawn.rests)


def _round(*courts: str, rests: tuple[str, ...] = (), winner: int = 1) -> LadderRound:
    matches = []
    for court in courts:
        team1, team2 = (tuple(team) for team in court.split())
        matches.append(LadderMatch(team1=team1, team2=team2, winner=winner))
    return LadderRound(courts=tuple(matches), rests=rests)


class TestRestsAndBrokenPairs:
    def test_thirteen_players_one_rests(self) -> None:
        entries = list("abcdefghijklm")
        first = _round("ab cd", "ef gh", "ij kl", rests=("m",))
        for seed in range(30):
            drawn = draw_round([first], entries, 3, team_mode=False, shuffle_every=0, seed=seed)
            (rester,) = drawn.rests
            assert rester in "ghkl"  # a loser who is due on the bottom court
            assert _position(drawn)["m"] == 2
            old_partner = {"g": "h", "h": "g", "k": "l", "l": "k"}[rester]
            teams = _teams(drawn)
            assert frozenset({"m", old_partner}) in teams
            untouched = {"ab", "cd", "ef", "gh", "ij", "kl"} - {"".join(sorted(rester + old_partner))}
            assert {frozenset(pair) for pair in untouched} <= set(teams)

    def test_fourteen_players_a_pair_rests_and_returns_together(self) -> None:
        entries = list("abcdefghijklmn")
        first = _round("ab cd", "ef gh", "ij kl", rests=("m", "n"))
        for seed in range(30):
            second = draw_round([first], entries, 3, team_mode=False, shuffle_every=0, seed=seed)
            assert frozenset(second.rests) in {frozenset("gh"), frozenset("kl")}
            assert second.rests[0] in "kl"  # tie on rests: the bottom court's losers rest
            assert frozenset("mn") in _teams(second)
            won = _results(second, random.Random(seed))
            third = draw_round([first, won], entries, 3, team_mode=False, shuffle_every=0, seed=seed)
            assert frozenset(second.rests) in _teams(third)

    def test_fewest_rests_go_first(self) -> None:
        earlier = _round("ab cd", "ef ij", rests=("k", "l"))
        first = _round("ab cd", "ef gh", "ij kl", rests=("m", "n"))
        for seed in range(20):
            drawn = draw_round([earlier, first], list("abcdefghijklmn"), 3, team_mode=False, shuffle_every=0, seed=seed)
            assert set(drawn.rests) == {"g", "h"}  # k and l have rested already

    def test_nobody_rests_more_than_needed(self) -> None:
        rng = random.Random("fair")
        entries = list("abcdefghijklmn")
        rounds = [_results(draw_round([], entries, 3, team_mode=False, shuffle_every=1, seed=4), rng)]
        for _ in range(20):
            rounds.append(_results(draw_round(rounds, entries, 3, team_mode=False, shuffle_every=1, seed=4), rng))
        assert sum(rest_counts(rounds).values()) == 2 * len(rounds)


class TestLeavers:
    ENTRIES = list("abcdefghijkl")

    def test_a_resting_player_takes_the_place(self) -> None:
        first = _round("ab cd", "ef gh", "ij kl", rests=("m",))
        entries = [p for p in [*self.ENTRIES, "m"] if p != "a"]
        drawn = draw_round([first], entries, 3, team_mode=False, shuffle_every=0, seed=1)
        assert not drawn.rests
        assert set(_on(drawn)[0]) == {"b", "m", "e", "f"}

    def test_lowest_court_closes_when_nobody_rests(self) -> None:
        first = _round("ab cd", "ef gh", "ij kl")
        entries = [p for p in self.ENTRIES if p != "a"]
        drawn = draw_round([first], entries, 3, team_mode=False, shuffle_every=0, seed=1)
        assert len(drawn.courts) == 2
        assert len(drawn.rests) == 3
        assert {"b", "e", "f"} <= set(_on(drawn)[0])  # the partner keeps the court
        assert not set(drawn.rests) & {"b", "e", "f"}
        assert frozenset("ef") in _teams(drawn)

    def test_a_team_leaves_and_the_best_below_move_up(self) -> None:
        first = _round("A B", "C D", "E F")
        drawn = draw_round([first], list("BCDEF"), 3, team_mode=True, shuffle_every=1, seed=1)
        # Due after movement: court 1 [C], court 2 [B, E], court 3 [D, F].
        assert set(_on(drawn)[0]) == {"C", "E"}  # E won, B lost
        assert len(drawn.courts) == 2
        assert set(_on(drawn)[1]) | set(drawn.rests) == {"B", "D", "F"}
        assert drawn.rests[0] in "DF"

    def test_a_late_player_opens_a_court(self) -> None:
        first = _round("ab cd", "ef gh", rests=("i", "j", "k"))
        entries = list("abcdefghijkl")
        drawn = draw_round([first], entries, 3, team_mode=False, shuffle_every=0, seed=1)
        assert len(drawn.courts) == 3
        assert set(_on(drawn)[2]) == set("ijkl")
        assert not drawn.rests

    def test_closed_court_brings_the_waiting_back(self) -> None:
        first = _round("ab cd", "ef gh", "ij kl", rests=("m", "n"))
        drawn = draw_round([first], list("abcdefghijklmn"), 2, team_mode=False, shuffle_every=0, seed=1)
        assert {"m", "n"} <= set(_on(drawn)[1])
        assert not set(drawn.rests) & set("abef")  # winners of courts 1 and 2 play

    def test_one_court_left(self) -> None:
        rng = random.Random("one court")
        entries = list("abcde")
        rounds = [_round("ab cd", "ef gh")]
        for _ in range(8):
            drawn = draw_round(rounds, entries, 2, team_mode=False, shuffle_every=1, seed=2)
            _check_complete(drawn, entries, 2, False)
            assert not set(drawn.rests) & set(rounds[-1].rests)
            rounds.append(_results(drawn, rng))


class TestPlaces:
    def test_the_last_result_moves_once_more(self) -> None:
        table = places([_round("AB CD", "EF GH")], list("ABCDEFGH"))
        assert [(row.id, row.place, row.position) for row in table] == [
            ("A", 1, 1),
            ("B", 1, 1),
            ("E", 3, 1),
            ("F", 3, 1),
            ("C", 5, 2),
            ("D", 5, 2),
            ("G", 7, 2),
            ("H", 7, 2),
        ]

    def test_order_on_three_courts_with_rest_and_leaver(self) -> None:
        first = _round("A B", "C D", "E F", rests=("G",))
        table = places([first], list("ABCDEG"))  # F left
        assert [(row.id, row.place, row.position) for row in table] == [
            ("A", 1, 1),
            ("C", 2, 1),
            ("B", 3, 2),
            ("E", 4, 2),
            ("D", 5, 3),
            ("G", 6, None),
            ("F", None, None),
        ]

    def test_earlier_leaver_is_listed_last(self) -> None:
        first = _round("A B", "C D", rests=("Z",))
        second = _round("A C", "B D")
        table = places([first, second], list("ABCDY"))  # Y joined after the last round
        assert [(row.id, row.place) for row in table[-2:]] == [("Y", 5), ("Z", None)]


def test_same_draw_whatever_the_hash_seed() -> None:
    script = """
import random
from backend.tournaments.pozo.ladder import draw_round
entries = [f"id{n}" for n in range(14)]
rounds = []
for _ in range(6):
    drawn = draw_round(rounds, entries, 3, team_mode=False, shuffle_every=2, seed=7)
    print(drawn.model_dump_json())
    courts = tuple(m.model_copy(update={"winner": 1}) for m in drawn.courts)
    rounds.append(drawn.model_copy(update={"courts": courts}))
"""
    outputs = {
        subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "PYTHONHASHSEED": hash_seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for hash_seed in ("1", "2", "3")
    }
    assert len(outputs) == 1


# ── Round 1 by pairs and ratings ────────────────────────────────────────────

_TWELVE = [f"p{n:02}" for n in range(1, 13)]
_BY_RATING = {p: 2000.0 - 50 * n for n, p in enumerate(_TWELVE)}  # p01 is the strongest


def _first(entries: list[str], courts: int, seed: int = 1, team_mode: bool = False, **first) -> LadderRound:
    return draw_round([], entries, courts, team_mode=team_mode, shuffle_every=1, seed=seed, first=FirstDraw(**first))


@pytest.mark.parametrize("by_rating", [False, True])
@pytest.mark.parametrize("entries", [8, 9, 10, 11, 12, 15])
def test_starting_pairs_stay_together_in_round_one(entries: int, by_rating: bool) -> None:
    names = [f"p{n:02}" for n in range(entries)]
    pairs = (("p00", "p05"), ("p03", "p01"))
    for seed in range(30):
        drawn = _first(names, 3, seed, pairs=pairs, by_rating=by_rating)
        assert sorted(_playing(drawn) + list(drawn.rests)) == names
        for pair in pairs:
            resting = set(pair) <= set(drawn.rests)
            assert resting or frozenset(pair) in _teams(drawn)


def test_starting_pairs_get_random_courts_and_part_on_a_shuffle() -> None:
    pairs = (("p01", "p02"), ("p03", "p04"))
    tops = set()
    for seed in range(30):
        drawn = _first(_TWELVE, 3, seed, pairs=pairs)
        tops.add(_position(drawn)["p01"])
        second = draw_round(
            [_results(drawn, random.Random(seed))], _TWELVE, 3, team_mode=False, shuffle_every=1, seed=seed
        )
        assert second.shuffled
        assert not {frozenset(p) for p in pairs} & set(_teams(second))
    assert tops == {0, 1, 2}


def test_a_pair_that_lost_a_player_before_the_draw_is_ignored() -> None:
    drawn = _first(_TWELVE[1:], 2, pairs=(("p01", "p02"),))
    assert sorted(_playing(drawn) + list(drawn.rests)) == _TWELVE[1:]


def test_by_rating_the_strongest_start_on_top_in_even_matches() -> None:
    drawn = _first(_TWELVE, 2, by_rating=True, ratings=_BY_RATING)
    courts = [{frozenset(m.team1), frozenset(m.team2)} for m in drawn.courts]
    assert courts == [
        {frozenset(("p01", "p04")), frozenset(("p02", "p03"))},
        {frozenset(("p05", "p08")), frozenset(("p06", "p07"))},
    ]
    assert set(drawn.rests) == set(_TWELVE[8:])


def test_by_rating_orders_pairs_by_their_strength() -> None:
    # 0.4 x stronger + 0.6 x weaker: a strong player with the weakest partner starts lower.
    drawn = _first(_TWELVE, 3, by_rating=True, ratings=_BY_RATING, pairs=(("p01", "p12"),))
    assert _teams(drawn)[0] == frozenset(("p03", "p04"))
    assert _position(drawn)["p01"] > 0


def test_by_rating_with_fixed_sides() -> None:
    drawn = _first(_TWELVE[:5], 2, team_mode=True, by_rating=True, ratings=_BY_RATING)
    assert _on(drawn) == [["p01", "p02"], ["p03", "p04"]]
    assert drawn.rests == ("p05",)


def test_equal_ratings_leave_the_draw_to_chance() -> None:
    assert len({tuple(_playing(_first(_TWELVE, 3, seed, by_rating=True))) for seed in range(20)}) > 1
