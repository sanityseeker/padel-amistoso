"""Tie-breaks: matches between level entries, in groups and in the Dynamic League.

Results are written winner first: ``("A", "B", CLOSE)`` means A beat B.
"""

from __future__ import annotations

import pickle
import random
from fractions import Fraction

import pytest
from fastapi.testclient import TestClient

from backend.api import routes_crud
from backend.api.player_secret_store import extract_history_stats
from backend.api.routes_player_space import _group_rank_and_points_for_round
from backend.api.state import _tournaments
from backend.models import GPPhase, Match, MatchStatus, Player, SetDecider
from backend.tournaments import MexicanoLeague, MexicanoTournament
from backend.tournaments.group_playoff import GroupPlayoffTournament
from backend.tournaments.group_stage import Group
from backend.tournaments.mexicano.league import LeagueConfig, MatchResolution, ResolutionAction
from backend.tournaments.tiebreak import SideResult, TieRule, rank_ids, side_result

Sets = list[tuple[int, int]]

# 7-6 4-6 7-6: two sets to one, 18 games each.
CLOSE: Sets = [(7, 6), (4, 6), (7, 6)]
EASY: Sets = [(6, 0), (6, 0)]
WIN: Sets = [(6, 4), (6, 4)]

# A and B level on two wins (A beat B), C and D on one (C beat D).
TWO_PAIRS = [
    ("A", "B", CLOSE),
    ("A", "C", CLOSE),
    ("D", "A", EASY),
    ("B", "C", EASY),
    ("B", "D", EASY),
    ("C", "D", WIN),
]
# A, B and C beat each other; the set difference among them is +1, 0, -1.
THREE_WAY = [
    ("A", "B", WIN),
    ("B", "C", EASY),
    ("C", "A", CLOSE),
    ("A", "D", CLOSE),
    ("B", "D", EASY),
    ("C", "D", EASY),
]
# A full circle between A, B and C: the mini table cannot separate them.
CIRCLE = [
    ("A", "B", WIN),
    ("B", "C", WIN),
    ("C", "A", WIN),
    ("A", "D", CLOSE),
    ("B", "D", EASY),
    ("C", "D", EASY),
]


def _players(names: str) -> list[Player]:
    return [Player(name=name, id=name) for name in names]


def _sets_won(sets: Sets) -> tuple[int, int]:
    return sum(a > b for a, b in sets), sum(b > a for a, b in sets)


def _record(m: Match, sets: Sets) -> None:
    m.sets = list(sets)
    m.score = _sets_won(sets)
    m.status = MatchStatus.COMPLETED


def _meeting(winner: str, loser: str, sets: Sets) -> Match:
    m = Match(team1=_players(winner), team2=_players(loser), round_number=1)
    _record(m, sets)
    return m


def _points(team1: str, team2: str, score: tuple[int, int], round_number: int = 1) -> Match:
    return Match(
        team1=_players(team1),
        team2=_players(team2),
        score=score,
        status=MatchStatus.COMPLETED,
        round_number=round_number,
    )


def _group(results: list[tuple[str, str, Sets]], entry: str = "ABCD", rule: TieRule = TieRule.HEAD_TO_HEAD) -> Group:
    group = Group(name="A", players=_players(entry), team_mode=True)
    group.tie_rule = rule
    group.matches = [_meeting(*result) for result in results]
    return group


def _order(group: Group) -> str:
    return "".join(row.player.id for row in group.standings())


class TestGroupOrder:
    @pytest.mark.parametrize(
        ("results", "entry", "new", "old"),
        [
            pytest.param(TWO_PAIRS, "ABCD", "ABCD", "BACD", id="two-pairs"),
            pytest.param(THREE_WAY, "ABCD", "ABCD", "BACD", id="three-way"),
            pytest.param(CIRCLE, "CABD", "BCAD", "CBAD", id="circle-restarts-for-the-remaining-two"),
        ],
    )
    def test_head_to_head_order(self, results, entry, new, old):
        assert _order(_group(results, entry)) == new
        assert _order(_group(results, entry, TieRule.DIFFERENCE)) == old

    def test_pair_that_has_not_met_skips_the_mini_table(self):
        # A, B and C have one win and one loss; C and A have not met.
        results = [("A", "B", WIN), ("B", "C", CLOSE), ("X", "A", CLOSE), ("C", "Y", EASY)]
        # Set difference: A +1, C +1, B -1; games then put C (+12) above A (+4).
        assert _order(_group(results, "ABCXY")) == "XCABY"

    def test_rotating_partners_on_points(self):
        group = Group(name="A", players=_players("ABCD"))
        group.matches = [_points("AB", "CD", (9, 8)), _points("BD", "AC", (12, 3)), _points("AD", "BC", (12, 3))]
        # A, B and D won two each; D has the best point difference among the three.  A and B then
        # stay level everywhere (their own match only counts where they were opponents).
        assert _order(group) == "DABC"

    def test_order_does_not_depend_on_match_order(self):
        group = _group(THREE_WAY)
        rng = random.Random(3)
        for _ in range(20):
            rng.shuffle(group.matches)
            assert _order(group) == "ABCD"

    def test_fewer_losses_rank_first_on_equal_wins(self):
        results = [("A", "C", WIN), ("B", "C", EASY), ("D", "B", WIN)]
        assert _order(_group(results)) == "ADBC"

    def test_withdrawn_entry_stays_last_and_out_of_the_mini_table(self):
        group = _group(TWO_PAIRS)
        group.withdrawn_ids = {"A"}
        assert _order(group) == "BCDA"

    def test_up_to_round_counts_earlier_rounds_only(self):
        group = _group(TWO_PAIRS)
        for m in group.matches[1:]:
            m.round_number = 2
        assert [r.player.id for r in group.standings(up_to_round=1)] == ["A", "C", "D", "B"]
        assert group._standings_cache is None

    def test_hub_rank_equals_table_rank(self):
        group = _group(THREE_WAY)
        rank, points, uses_sets, set_diff, _ = _group_rank_and_points_for_round(group, 1)
        assert uses_sets
        table = group.standings()
        assert rank == {row.player.id: i for i, row in enumerate(table, start=1)}
        assert points == {row.player.id: row.points_for for row in table}
        assert set_diff == {row.player.id: row.sets_diff for row in table}


class TestMiniTable:
    @staticmethod
    def _rank(results: list[SideResult], overall: dict[str, int], ids: str = "AB") -> str:
        return "".join(rank_ids(list(ids), dict.fromkeys(ids, 0), results, [overall], TieRule.HEAD_TO_HEAD))

    def test_same_side_matches_are_ignored(self):
        together = SideResult(("A", "B"), ("C", "D"), 1, 2, 12)
        assert self._rank([together], {"A": 0, "B": 1}) == "BA"

    def test_two_meetings_split_fall_through_to_their_differences(self):
        results = [SideResult(("A",), ("B",), 1, 1, 0), SideResult(("B",), ("A",), 1, 2, 8)]
        assert self._rank(results, {"A": 9, "B": 0}) == "BA"
        even = [SideResult(("A",), ("B",), 1, 2, 8), SideResult(("B",), ("A",), 1, 2, 8)]
        assert self._rank(even, {"A": 0, "B": 9}) == "BA"

    def test_draw_counts_half(self):
        # A: win + draw against B's loss + draw.
        results = [SideResult(("A",), ("B",), 0, 0, 0), SideResult(("B",), ("A",), -1, 0, -1)]
        assert self._rank(results, {"A": 0, "B": 9}) == "AB"

    def test_difference_rule_ignores_the_meetings(self):
        won = SideResult(("A",), ("B",), 1, 2, 12)
        order = rank_ids(
            ["A", "B"], {"A": 0, "B": 0}, [won], [{"A": Fraction(0), "B": Fraction(1)}], TieRule.DIFFERENCE
        )
        assert order == ["B", "A"]

    def test_match_tiebreak_counts_as_one_game(self):
        m = _meeting("A", "B", [(6, 4), (3, 6), (10, 8)])
        m.decider = SetDecider.MATCH_TIEBREAK
        result = side_result(m)
        assert result == SideResult(("A",), ("B",), 1, 1, 0)

    def test_pending_match_has_no_result(self):
        assert side_result(Match(team1=_players("A"), team2=_players("B"))) is None


def _league(entry: str = "ABCD", **config) -> MexicanoLeague:
    return MexicanoLeague(_players(entry), team_mode=True, league_config=LeagueConfig(**config))


def _play_league(t: MexicanoLeague, results: list[tuple[str, str, Sets]]) -> None:
    """Play a full round robin with the given winner-first results."""
    by_pair = {frozenset((w, loser)): (w, sets) for w, loser, sets in results}
    for _ in range(len(t.players) - 1):
        matches = t.create_draft()
        t.publish()
        for m in matches:
            winner, sets = by_pair.pop(frozenset((m.team1[0].id, m.team2[0].id)))
            t.record_result_sets(m.id, sets if m.team1[0].id == winner else [(b, a) for a, b in sets])
        t.close_round()
    assert not by_pair


def _board(t: MexicanoTournament) -> str:
    return "".join(e["player_id"] for e in t.leaderboard())


STRAIGHT = [(w, loser, EASY if sets == EASY else WIN) for w, loser, sets in TWO_PAIRS]


class TestLeagueOrder:
    def test_matches_between_level_players_come_before_set_difference(self):
        t = _league()
        _play_league(t, STRAIGHT)
        assert [e["league_points"] for e in t.leaderboard()] == [6, 6, 3, 3]
        assert _board(t) == "ABCD"
        t.tie_rule = TieRule.DIFFERENCE
        assert _board(t) == "BADC"

    def test_points_come_before_the_matches_between_players(self):
        # A beat B, but B's three-set loss earns a point.
        t = _league()
        _play_league(t, TWO_PAIRS)
        assert _board(t) == "BACD"

    def test_close_matches_without_a_loser_point(self):
        t = _league(third_set_loss_points=0)
        _play_league(t, TWO_PAIRS)
        assert _board(t) == "ABCD"
        t.tie_rule = TieRule.DIFFERENCE
        assert _board(t) == "BACD"

    @pytest.mark.parametrize(("counts", "order"), [(True, "AB"), (False, "BA")])
    def test_walkover_in_the_mini_table_follows_the_setting(self, counts, order):
        t = _league("AB", walkover_win_counts=counts)
        (match,) = t.create_draft()
        t.publish()
        a_side = 1 if match.team1[0].id == "A" else 2
        t.close_round(resolutions={match.id: MatchResolution(action=ResolutionAction.WALKOVER, winner_team=a_side)})
        rows = {e["player_id"]: dict(e) for e in t.leaderboard()}
        for e in rows.values():
            e.update(league_points=0, set_diff=0, game_diff=0, buchholz=0)
        # Level everything but the estimate, which favours B: only a counted walkover puts A first.
        rows["B"]["estimated_points"], rows["A"]["estimated_points"] = 2.0, 1.0
        board = t._head_to_head_order([rows["A"], rows["B"]], t.all_matches(), False, lambda e: True)
        assert "".join(e["player_id"] for e in board) == order

    def test_ranks_through_round_ignore_later_meetings(self):
        t = _league()
        _play_league(t, STRAIGHT)
        # A meets C and B meets D in round 1; A beat B only in round 3.
        for m in t.all_matches():
            pair = {m.team1[0].id, m.team2[0].id}
            m.round_number = 1 if pair in ({"A", "C"}, {"B", "D"}) else 3 if pair in ({"A", "B"}, {"C", "D"}) else 2
        # After round 1 A and B are level and B has the better games: the later meeting must not count.
        assert t.ranks_through_round(1) == {"B": 1, "A": 2, "C": 3, "D": 4}
        assert t.ranks_through_round(3) == {"A": 1, "B": 2, "C": 3, "D": 4}

    def test_session_mexicano_keeps_its_order(self):
        # A beat B, both finish on the same points and Buchholz: entry order still decides (B first).
        t = MexicanoTournament(_players("BACD"), [], total_points_per_match=32, team_mode=True)
        scores = {"AB": 17, "CD": 16, "AC": 20, "BD": 22, "AD": 10, "BC": 10}
        t.rounds = [
            [_points(pair[0], pair[1], (score, 32 - score), n)] for n, (pair, score) in enumerate(scores.items(), 1)
        ]
        for pid in t.scores:
            t.scores[pid] = sum(
                m.score[0] if m.team1[0].id == pid else m.score[1]
                for m in t.all_matches()
                if pid in (m.team1[0].id, m.team2[0].id)
            )
        assert t.scores["A"] == t.scores["B"] == 47
        order = _board(t)
        assert order.index("B") < order.index("A")
        assert not hasattr(t, "tie_rule")


class _Counts:
    """Delivery counters of the stubbed results email."""

    def model_dump(self) -> dict:
        return {}


def _gp(results: list[tuple[str, str, Sets]], groups: int = 1) -> GroupPlayoffTournament:
    names = "ABCD" if groups == 1 else "ABCDEFGH"
    t = GroupPlayoffTournament(
        _players(names),
        num_groups=groups,
        team_mode=True,
        group_assignments={chr(ord("A") + i): list(names[i * 4 : i * 4 + 4]) for i in range(groups)},
    )
    t.generate()
    by_pair = {frozenset((w, loser)): (w, sets) for w, loser, sets in results}
    for m in t.all_group_matches():
        winner, sets = by_pair[frozenset((m.team1[0].id, m.team2[0].id))]
        oriented = sets if m.team1[0].id == winner else [(b, a) for a, b in sets]
        t.record_group_result(m.id, _sets_won(oriented), oriented)
    return t


def _as_legacy(t: GroupPlayoffTournament | MexicanoLeague) -> GroupPlayoffTournament | MexicanoLeague:
    """Round-trip *t* as pickled before the tie rule existed."""
    del t.tie_rule
    for group in getattr(t, "groups", []):
        del group.tie_rule
    return pickle.loads(pickle.dumps(t))


class TestOldPickles:
    def test_open_group_stage_takes_the_new_rule(self):
        loaded = _as_legacy(_gp(TWO_PAIRS))
        for t in (loaded, pickle.loads(pickle.dumps(loaded))):
            assert t.tie_rule == t.groups[0].tie_rule == TieRule.HEAD_TO_HEAD
            assert _order(t.groups[0]) == "ABCD"

    def test_started_play_offs_keep_the_old_order(self):
        t = _gp(TWO_PAIRS)
        t.tie_rule = t.groups[0].tie_rule = TieRule.DIFFERENCE
        t.start_playoffs()
        loaded = _as_legacy(t)
        for again in (loaded, pickle.loads(pickle.dumps(loaded))):
            assert again.phase == GPPhase.PLAYOFFS
            assert again.tie_rule == again.groups[0].tie_rule == TieRule.DIFFERENCE
            assert _order(again.groups[0]) == "BACD"

    def test_finished_league_keeps_order_and_champion(self):
        t = _league()
        _play_league(t, STRAIGHT)
        t.tie_rule = TieRule.DIFFERENCE
        t.finish_without_playoffs()
        champion = _board(t)[0]
        loaded = _as_legacy(t)
        for again in (loaded, pickle.loads(pickle.dumps(loaded))):
            assert again.tie_rule == TieRule.DIFFERENCE
            assert _board(again) == "BADC"
            assert _board(again)[0] == champion

    def test_open_league_takes_the_new_rule(self):
        t = _league()
        _play_league(t, STRAIGHT)
        loaded = _as_legacy(t)
        for again in (loaded, pickle.loads(pickle.dumps(loaded))):
            assert again.tie_rule == TieRule.HEAD_TO_HEAD
            assert _board(again) == "ABCD"


# Group A (A-D): A wins all, then B, C, D.  Group B (E-H): E and F level on two wins,
# F with by far the better differences, E ahead because it beat F.
CROSS = [
    ("A", "B", WIN),
    ("A", "C", WIN),
    ("A", "D", WIN),
    ("B", "C", WIN),
    ("B", "D", WIN),
    ("C", "D", WIN),
    ("E", "F", CLOSE),
    ("E", "G", CLOSE),
    ("H", "E", EASY),
    ("F", "G", EASY),
    ("F", "H", EASY),
    ("G", "H", WIN),
]


class TestAcrossGroups:
    def test_merge_never_puts_a_second_place_above_its_group_winner(self):
        t = _gp(CROSS, groups=2)
        rows = t.recommend_playoff_participants()
        order = [r["player_id"] for r in rows]
        assert [r["player_id"] for r in rows if r["group"] == "A"] == ["A", "B", "C", "D"]
        assert [r["player_id"] for r in rows if r["group"] == "B"] == ["E", "F", "G", "H"]
        assert order.index("E") < order.index("F")
        t.tie_rule = TieRule.DIFFERENCE
        for group in t.groups:
            group.tie_rule = TieRule.DIFFERENCE
        assert [r["player_id"] for r in t.recommend_playoff_participants()][:2] == ["A", "F"]

    def test_history_uses_the_merged_order(self):
        t = _gp(CROSS, groups=2)
        t.start_playoffs()
        t._phase = GPPhase.FINISHED
        stats = extract_history_stats({"type": "group_playoff", "tournament": t})
        expected = [r["player_id"] for r in t.recommend_playoff_participants()]
        assert sorted(stats, key=lambda pid: stats[pid]["rank"]) == expected

    def test_results_email_uses_the_merged_order(self, client: TestClient, auth_headers, monkeypatch):
        t = _gp(CROSS, groups=2)
        _tournaments["tie-mail"] = {"type": "group_playoff", "tournament": t, "owner": "admin", "name": "Mail"}
        ranks: dict[str, int] = {}
        expected = [r["player_id"] for r in t.recommend_playoff_participants()]

        class Delivery:
            def __init__(self, *args: object) -> None:
                self.counts = _Counts()

            async def deliver(self, pid: str, email: str, **kwargs) -> None:
                kwargs["render_email"]()

        monkeypatch.setattr(routes_crud, "any_channel_configured", lambda: True)
        monkeypatch.setattr(routes_crud, "ensure_can_send", lambda method: None)
        monkeypatch.setattr(routes_crud, "PlayerDelivery", Delivery)
        monkeypatch.setattr(
            routes_crud,
            "get_secrets_for_tournament",
            lambda tid: {pid: {"name": pid, "token": pid, "email": ""} for pid in expected},
        )
        monkeypatch.setattr(
            routes_crud,
            "render_tournament_results_email",
            lambda **kw: ranks.__setitem__(kw["token"], kw["rank"]) or ("", ""),
        )
        res = client.post("/api/tournaments/tie-mail/send-results-emails", headers=auth_headers)
        assert res.status_code == 200, res.text
        assert sorted(ranks, key=ranks.__getitem__) == expected
