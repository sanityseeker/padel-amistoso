"""Tests for the Mexicano League engine (backend/tournaments/mexicano/league.py)."""

from __future__ import annotations

import math
import pickle
import random
import time

import pytest

from backend.models import Match, MatchStatus, Player, SetDecider
from backend.tournaments import MexicanoLeague, MexicanoTournament
from backend.tournaments.mexicano.league import (
    LeagueConfig,
    MatchResolution,
    ResolutionAction,
    RoundStatus,
)
from backend.tournaments.mexicano.league_pairing import PairingProblem, RoundMatcher
from backend.tournaments.set_format import validate_match_sets

WIN_2_0 = [(6, 2), (6, 3)]
WIN_2_1 = [(6, 4), (3, 6), (6, 4)]


def _players(n: int) -> list[Player]:
    return [Player(name=f"P{i + 1}") for i in range(n)]


def _league(n: int = 8, **kw) -> MexicanoLeague:
    return MexicanoLeague(_players(n), **kw)


def _play(t: MexicanoLeague, m: Match, sets=WIN_2_0) -> None:
    t.record_result_sets(m.id, sets)


def _round(t: MexicanoLeague, play_all: bool = True) -> list[Match]:
    ms = t.create_draft()
    t.publish()
    if play_all:
        for m in ms:
            _play(t, m)
    return ms


def _ids(team: list[Player]) -> set[str]:
    return {p.id for p in team}


class TestValidateMatchSets:
    @pytest.mark.parametrize(
        "sets",
        [
            [(6, 0), (6, 0)],
            [(6, 4), (6, 4)],
            [(7, 5), (6, 3)],
            [(7, 6), (6, 4)],
            [(0, 6), (4, 6)],
            [(6, 4), (3, 6), (7, 5)],
            [(6, 4), (3, 6), (6, 0)],
            [(3, 6), (6, 4), (7, 6)],
        ],
    )
    def test_valid(self, sets):
        validate_match_sets(sets)

    @pytest.mark.parametrize(
        "sets",
        [
            [],
            [(6, 4)],  # unfinished
            [(6, 4), (4, 6)],  # 1-1 unfinished
            [(6, 5), (6, 3)],  # 6-5 not finished
            [(8, 6), (6, 3)],  # 8-6 must end 7-5
            [(7, 4), (6, 3)],  # 7-4 impossible
            [(6, 6), (6, 3)],
            [(6, 4), (6, 4), (6, 4)],  # third set after match decided
            [(6, 4), (4, 6), (6, 4), (6, 4)],  # four sets
            [(-1, 6), (6, 3)],
            [(10, 8), (6, 3)],  # tie-break score in a normal set
            [(6, 4), (3, 6), (10, 8)],  # tie-break under full-set decider
        ],
    )
    def test_invalid(self, sets):
        with pytest.raises(ValueError):
            validate_match_sets(sets)

    def test_match_tiebreak_decider(self):
        dec = SetDecider.MATCH_TIEBREAK
        validate_match_sets([(6, 4), (3, 6), (10, 8)], decider=dec)
        validate_match_sets([(6, 4), (3, 6), (12, 10)], decider=dec)
        validate_match_sets([(6, 4), (6, 4)], decider=dec)
        for bad in ([(6, 4), (3, 6), (10, 9)], [(6, 4), (3, 6), (11, 3)], [(6, 4), (3, 6), (6, 4)]):
            with pytest.raises(ValueError):
                validate_match_sets(bad, decider=dec)

    @pytest.mark.parametrize("best_of", [2, 5])
    def test_only_best_of_1_or_3(self, best_of):
        with pytest.raises(ValueError, match="best_of"):
            validate_match_sets([(6, 4), (6, 4), (6, 4)], best_of=best_of)
        with pytest.raises(ValueError):
            LeagueConfig(best_of=best_of)

    def test_best_of_1(self):
        validate_match_sets([(6, 4)], best_of=1)
        with pytest.raises(ValueError):
            validate_match_sets([(6, 4), (6, 3)], best_of=1)

    def test_engine_rejects_invalid_and_points(self):
        t = _league()
        m = _round(t, play_all=False)[0]
        with pytest.raises(ValueError):
            t.record_result_sets(m.id, [(6, 5), (6, 3)])
        with pytest.raises(ValueError, match="sets"):
            t.record_result(m.id, (20, 12))
        with pytest.raises(ValueError, match="sets"):
            t.store_pending_score(m.id, (20, 12))
        assert m.status == MatchStatus.SCHEDULED


class TestStandings:
    def test_best_of_1_loser_gets_plain_loss_points(self):
        t = _league(2, team_mode=True, league_config=LeagueConfig(best_of=1))
        m = _round(t, play_all=False)[0]
        _play(t, m, [(6, 4)])
        board = {e["player_id"]: e for e in t.leaderboard()}
        loser = board[m.team2[0].id]
        assert loser["league_points"] == 0 and loser["third_set_losses"] == 0

    def test_doubles_balance_uses_averages_not_totals(self):
        t = _league(5)
        ms = _round(t)
        t.close_round()
        out = t.sit_outs[-1][0].id if t.sit_outs[-1] else None
        _round(t)
        stats = {p.id: t._stats(p.id) for p in t.players}
        balance = t._balance_scores()
        most = max(s.played for s in stats.values())
        assert out is not None and len({s.played for s in stats.values()}) > 1 and ms
        for pid, st in stats.items():
            assert balance[pid] == pytest.approx(st.points / st.played * most)

    def test_points_win_third_set_loss_loss(self):
        t = _league(4)
        m = t.create_draft()[0]
        t.publish()
        _play(t, m, WIN_2_1)
        board = {e["player_id"]: e for e in t.leaderboard()}
        for p in m.team1:
            assert board[p.id]["league_points"] == 3
            assert board[p.id]["total_points"] == 3
        for p in m.team2:
            assert board[p.id]["league_points"] == 1
            assert board[p.id]["third_set_losses"] == 1
        # a straight-sets loss gets nothing
        _play(t, m, WIN_2_0)
        board = {e["player_id"]: e for e in t.leaderboard()}
        assert all(board[p.id]["league_points"] == 0 for p in m.team2)

    def test_ranking_order_uses_per_match_when_counts_differ(self):
        t = _league(4)
        a, b, c, d = t.players
        # fabricate: round 1 everyone plays, round 2 only some (via postpone)
        m1 = _round(t, play_all=False)[0]
        winners, losers = list(m1.team1), list(m1.team2)
        _play(t, m1, [(6, 0), (6, 0)])
        t.close_round()
        board = t.leaderboard()
        assert not board[0]["ranked_by_avg"]
        assert {e["player_id"] for e in board[:2]} == _ids(winners)
        assert board[0]["rank"] == 1 and board[3]["rank"] == 4
        # set/game diff breaks equal points
        assert {e["player_id"] for e in board[2:]} == _ids(losers)

    def test_tiebreaks_set_then_game_diff(self):
        t = MexicanoLeague(_players(8))
        ms = _round(t, play_all=False)
        # both matches: team1 wins, but match A 6-0 6-0, match B 6-4 6-4
        _play(t, ms[0], [(6, 0), (6, 0)])
        _play(t, ms[1], [(6, 4), (6, 4)])
        board = t.leaderboard()
        top = [e for e in board if e["league_points"] == 3]
        assert [e["player_id"] for e in top[:2]] == [p.id for p in ms[0].team1] or {
            e["player_id"] for e in top[:2]
        } == _ids(ms[0].team1)
        assert top[0]["game_diff"] > top[-1]["game_diff"]

    def test_per_match_ranking_when_unequal(self):
        t = _league(5)
        _round(t)  # 4 play, 1 left out
        board = t.leaderboard()
        assert board[0]["ranked_by_avg"] is True
        left = next(e for e in board if e["matches_played"] == 0)
        assert left["rank"] > 2  # below the winners
        assert left["avg_points"] == 0.0

    def test_legacy_keys_present(self):
        t = _league()
        _round(t)
        for key in (
            "player",
            "player_id",
            "total_points",
            "avg_points",
            "matches_played",
            "sat_out",
            "wins",
            "buchholz",
            "rank",
            "ranked_by_avg",
            "removed",
        ):
            assert key in t.leaderboard()[0]

    def test_custom_points_config(self):
        t = MexicanoLeague(_players(4), league_config=LeagueConfig(win_points=2, third_set_loss_points=0))
        m = _round(t, play_all=False)[0]
        _play(t, m, WIN_2_1)
        board = {e["player_id"]: e for e in t.leaderboard()}
        assert board[m.team1[0].id]["league_points"] == 2
        assert board[m.team2[0].id]["league_points"] == 0

    def test_ranks_through_round_match_the_standings_and_leave_state_alone(self):
        t = _league(4)
        m1 = _round(t, play_all=False)[0]
        _play(t, m1, [(6, 0), (6, 0)])
        t.close_round()
        m2 = _round(t, play_all=False)[0]
        # With every round counted, the per-round ranking equals the standings.
        _play(t, m2, [(6, 0), (6, 0)])
        t.close_round()
        before = t.leaderboard()
        final = {e["player_id"]: e["rank"] for e in before}
        assert t.ranks_through_round(2) == final
        after_r1 = t.ranks_through_round(1)
        for p in m1.team1:
            assert after_r1[p.id] <= 2
        for p in m1.team2:
            assert after_r1[p.id] >= 3
        # The full standings are untouched by the per-round ranking.
        assert t.leaderboard() == before

    def test_min_participation(self):
        t = MexicanoLeague(_players(5), league_config=LeagueConfig(min_participation_pct=50))
        _round(t)
        board = t.leaderboard()
        assert board[-1]["qualified"] is False
        assert board[-1]["matches_played"] == 0


class TestPoolAndLeaveOut:
    def test_pending_unavailable_excluded_from_next_draft(self):
        t = _league(8)
        pid = t.players[0].id
        t.set_unavailable(pid, 1, available=False, note="trip")
        # 7 available -> 4 play, 3 left out
        matches = t.create_draft()
        in_round = set().union(*(_ids(m.team1) | _ids(m.team2) for m in matches))
        assert pid not in in_round
        info = t.round_info(1)
        assert pid in info.unavailable_flags and info.unavailable_flags[pid].note == "trip"
        assert pid not in info.available_ids
        assert t.leaderboard()[0]["absences"] in (0, 1)
        assert next(e for e in t.leaderboard() if e["player_id"] == pid)["absences"] == 1

    def test_auto_leave_out_most_played_then_lowest_rank(self):
        t = _league(5)
        _round(t)  # one of five is left out in round 1
        t.close_round()
        idle = next(e["player_id"] for e in t.leaderboard() if e["matches_played"] == 0)
        ms = t.create_draft()
        playing = set().union(*(_ids(m.team1) | _ids(m.team2) for m in ms))
        # the one who has not played must play now; one of the four who played sits out
        assert idle in playing
        assert len(playing) == 4

    def test_leave_out_lowest_rank_among_equal(self):
        t = _league(5)
        ms = _round(t)
        t.close_round()
        # round 2: leave out the player with most matches and lowest rank
        board = t.leaderboard()
        played = [e for e in board if e["matches_played"] == 1]
        expected_out = played[-1]["player_id"]
        ms2 = t.create_draft()
        playing = set().union(*(_ids(m.team1) | _ids(m.team2) for m in ms2))
        assert expected_out not in playing
        assert ms  # silence

    def test_no_sit_out_counters_and_forced_rejected(self):
        t = _league(5)
        with pytest.raises(ValueError, match="forced_sit_out_ids"):
            t.propose_pairings(forced_sit_out_ids=[t.players[0].id])
        _round(t)
        assert all(v == 0 for v in t._sit_out_counts.values())
        assert all(e["sat_out"] == 0 for e in t.leaderboard())

    def test_proposals_use_pool(self):
        t = _league(8)
        flagged = t.players[0].id
        t.set_unavailable(flagged, 1, available=False)
        for prop in t.propose_pairings():
            ids = set(prop["sit_out_ids"])
            for m in prop["matches"]:
                ids |= set(m["team1_ids"]) | set(m["team2_ids"])
            assert flagged not in ids
        t.create_draft(t.propose_pairings()[0]["option_id"])
        assert t.current_round == 1

    def test_team_mode_leave_out_in_twos(self):
        t = MexicanoLeague(_players(5), team_mode=True)
        ms = t.create_draft()
        assert len(ms) == 2
        assert all(len(m.team1) == 1 and len(m.team2) == 1 for m in ms)


class TestLifecycle:
    def test_close_before_next(self):
        t = _league()
        _round(t, play_all=False)
        with pytest.raises(RuntimeError, match="Close round 1"):
            t.create_draft()
        with pytest.raises(RuntimeError):
            t.propose_pairings()
        with pytest.raises(ValueError, match="Resolve"):
            t.close_round()
        for m in t.rounds[0]:
            _play(t, m)
        t.close_round()
        assert t.round_info(1).status == RoundStatus.CLOSED
        assert t.create_draft()
        with pytest.raises(RuntimeError):
            t.publish(1)

    def test_must_publish_before_close(self):
        t = _league()
        t.create_draft()
        with pytest.raises(RuntimeError, match="published"):
            t.close_round()

    def test_postponed_does_not_block_and_is_not_repeated(self):
        t = _league(8)
        ms = _round(t, play_all=False)
        _play(t, ms[0])
        postponed = ms[1]
        t.close_round(resolutions={postponed.id: MatchResolution(action=ResolutionAction.POSTPONE)})
        assert postponed.postponed and postponed.status != MatchStatus.COMPLETED
        assert t.postponed_matches() == [postponed]
        # does not block the next round, and its pairings are history
        assert t.pending_matches() == []
        a, b = postponed.team1
        c = postponed.team2[0]
        assert t._partner_history[a.id][b.id] == 1
        assert t._partner_history_rounds[a.id][b.id] == [1]
        assert t._opponent_history[a.id][c.id] == 1
        proposals = t.propose_pairings(n_options=3)
        for prop in proposals:
            for m in prop["matches"]:
                same = {frozenset(m["team1_ids"]), frozenset(m["team2_ids"])} == {
                    frozenset(_ids(postponed.team1)),
                    frozenset(_ids(postponed.team2)),
                }
                assert not same
        t.create_draft(proposals[0]["option_id"])
        # scored later: credits normally, history not double counted
        t.record_result_sets(postponed.id, WIN_2_1)
        assert t._partner_history[a.id][b.id] == 1
        board = {e["player_id"]: e for e in t.leaderboard()}
        assert board[a.id]["league_points"] == 3

    def test_history_tagged_with_match_round(self):
        t = _league(4)
        ms = _round(t, play_all=False)
        t.close_round(resolutions={ms[0].id: MatchResolution(action=ResolutionAction.POSTPONE)})
        t.create_draft()
        t.publish()
        t.record_result_sets(ms[0].id, WIN_2_0)  # round 1 match scored during round 2
        a, b = ms[0].team1
        assert t._partner_history_rounds[a.id][b.id] == [1]

    def test_session_history_tagged_by_match_round(self):
        t = MexicanoTournament(_players(4), [])
        m = t.generate_next_round()[0]
        t.record_result(m.id, (20, 12))
        a, b = m.team1
        assert t._partner_history_rounds[a.id][b.id] == [1]

    def test_walkover_and_annul(self):
        t = _league(12)
        ms = _round(t, play_all=False)
        _play(t, ms[0])
        res = {
            ms[1].id: MatchResolution(action=ResolutionAction.WALKOVER, winner_team=2),
            ms[2].id: MatchResolution(action=ResolutionAction.ANNUL),
        }
        out = t.close_round(resolutions=res)
        assert out.walkover_ids == [ms[1].id] and out.annulled_ids == [ms[2].id]
        assert ms[1].walkover and ms[1].status == MatchStatus.COMPLETED
        assert ms[1].sets == [(0, 6), (0, 6)]
        assert ms[2].id not in {m.id for m in t.rounds[0]}
        assert t.round_info(1).annulled[0].match_id == ms[2].id
        board = {e["player_id"]: e for e in t.leaderboard()}
        winner, loser = board[ms[1].team2[0].id], board[ms[1].team1[0].id]
        assert (winner["league_points"], winner["matches_played"], winner["wins"]) == (0, 0, 0)
        assert (loser["league_points"], loser["matches_played"], loser["losses"]) == (0, 1, 1)
        assert board[ms[2].team1[0].id]["matches_played"] == 0
        with pytest.raises(ValueError, match="walkover"):
            t.record_result_sets(ms[1].id, WIN_2_0)

    def _league_with_walkover(self, **cfg) -> tuple[MexicanoLeague, str, str, dict]:
        """Round 1 played, then round 2 with one walkover: league, winner, loser, rows before it."""
        t = _league(4, team_mode=True, league_config=LeagueConfig(**cfg))
        _round(t)
        t.close_round()
        ms = _round(t, play_all=False)
        _play(t, ms[0])
        before = {e["player_id"]: e for e in t.leaderboard()}
        t.close_round(resolutions={ms[1].id: MatchResolution(action=ResolutionAction.WALKOVER, winner_team=1)})
        return t, ms[1].team1[0].id, ms[1].team2[0].id, before

    def test_walkover_leaves_the_winner_unchanged_by_default(self):
        t, winner, loser, before = self._league_with_walkover()
        rows = {e["player_id"]: e for e in t.leaderboard()}
        same = ("league_points", "points_per_match", "matches_played", "wins", "losses", "set_diff", "game_diff")
        assert [rows[winner][k] for k in same] == [before[winner][k] for k in same]
        # The no-show costs the loser: one more match, one more loss, no points.
        assert rows[loser]["losses"] == before[loser]["losses"] + 1
        assert rows[loser]["matches_played"] == before[loser]["matches_played"] + 1
        assert rows[loser]["league_points"] == before[loser]["league_points"]

    def test_walkover_win_setting_can_change_at_any_time(self):
        t, winner, _, before = self._league_with_walkover(walkover_win_counts=True)

        def row() -> dict:
            return next(e for e in t.leaderboard() if e["player_id"] == winner)

        counted = row()
        assert counted["league_points"] == before[winner]["league_points"] + 3
        assert counted["matches_played"] == 2
        estimate = t._estimated_scores()[winner]
        t.update_league_config(walkover_win_counts=False)
        assert row()["league_points"] == before[winner]["league_points"] and row()["matches_played"] == 1
        assert t._estimated_scores()[winner] == estimate  # never part of the pairing strength
        t.update_league_config(walkover_win_counts=True)
        assert row() == counted

    def test_uncounted_walkover_still_counts_as_participation(self):
        t, winner, _, _ = self._league_with_walkover(min_participation_pct=100)
        assert next(e for e in t.leaderboard() if e["player_id"] == winner)["qualified"] is True

    def test_walkover_does_not_count_in_pairing_scores(self):
        t = _league(4, team_mode=True, league_config=LeagueConfig(walkover_win_counts=True))
        ms = _round(t, play_all=False)
        _play(t, ms[0])
        before = dict(t._estimated_scores())
        t.close_round(resolutions={ms[1].id: MatchResolution(action=ResolutionAction.WALKOVER, winner_team=1)})
        winner, loser = ms[1].team1[0].id, ms[1].team2[0].id
        board = {e["player_id"]: e for e in t.leaderboard()}
        assert board[winner]["league_points"] == 3 and board[winner]["game_diff"] == 12
        # Neither side played: both keep the estimate they had, and the same balance score.
        assert t._estimated_scores()[winner] == before[winner]
        assert t._estimated_scores()[loser] == before[loser]
        assert t._balance_scores()[winner] == t._balance_scores()[loser]

    def test_walkover_needs_winner(self):
        with pytest.raises(ValueError):
            MatchResolution(action=ResolutionAction.WALKOVER)

    def test_unplayed_in_closed_round_cannot_be_scored_unless_postponed(self):
        t = _league(4)
        m = _round(t, play_all=False)[0]
        t.close_round(resolutions={m.id: MatchResolution(action=ResolutionAction.POSTPONE)})
        t.record_result_sets(m.id, WIN_2_0)
        t.clear_result(m.id)
        assert m.postponed and m.status == MatchStatus.SCHEDULED

    def test_is_finished_requires_close(self):
        t = _league(4, num_rounds=1)
        _round(t)
        assert not t.is_finished
        t.close_round()
        assert t.is_finished

    def test_window_validation(self):
        t = _league(4)
        with pytest.raises(ValueError):
            t.create_draft(window_start=10.0, deadline=5.0)
        t.create_draft(window_start=1.0, deadline=9.0)
        assert t.round_info(1).deadline == 9.0


class TestUnavailabilityAndRegenerate:
    def _published(self, n=8):
        t = _league(n)
        ms = t.create_draft()
        t.publish()
        return t, ms

    def test_flag_current_round_returns_affected_matches(self):
        t, ms = self._published()
        pid = ms[0].team1[0].id
        affected = t.set_unavailable(pid, 1, available=False)
        assert affected == [ms[0].id]
        assert pid not in t.round_info(1).available_ids
        t.set_unavailable(pid, 1, available=True)
        assert pid in t.round_info(1).available_ids

    def test_flag_rejected_after_score_or_wrong_round(self):
        t, ms = self._published()
        pid = ms[0].team1[0].id
        _play(t, ms[0])
        with pytest.raises(ValueError, match="score"):
            t.set_unavailable(pid, 1, available=False)
        with pytest.raises(ValueError):
            t.set_unavailable(ms[1].team1[0].id, 3, available=False)
        with pytest.raises(ValueError):
            t.set_unavailable("nope", 1, available=False)

    def test_next_round_flag_while_current_open(self):
        t, ms = self._published()
        pid = ms[0].team1[0].id
        t.set_unavailable(pid, 2, available=False, note="x")
        assert pid in t._pending_flags[2]
        for m in ms:
            _play(t, m)
        t.close_round()
        nxt = t.create_draft()
        assert pid not in set().union(*(_ids(m.team1) | _ids(m.team2) for m in nxt))
        assert pid in t.round_info(2).unavailable_flags
        assert 2 not in t._pending_flags

    def test_regenerate_full(self):
        t, ms = self._published()
        pid = ms[0].team1[0].id
        t.set_unavailable(pid, 1, available=False)
        res = t.regenerate("full")
        assert res.regenerated_count == 1 and t.round_info(1).regenerated_count == 1
        assert {s.match_id for s in res.removed} == {m.id for m in ms}
        now = t.rounds[0]
        assert {m.id for m in now} == {s.match_id for s in res.added}
        assert pid not in set().union(*(_ids(m.team1) | _ids(m.team2) for m in now))
        assert len(now) == 1 and len(res.left_out_ids) == 3
        assert all(m.id in t._match_index for m in now)
        assert not any(m.id in t._match_index for m in ms)

    def test_regenerate_full_blocked_by_locked(self):
        t, ms = self._published()
        _play(t, ms[0])
        with pytest.raises(RuntimeError, match="locked|score"):
            t.regenerate("full")
        ms[1].disputed = True
        with pytest.raises(RuntimeError):
            t.regenerate("full")

    def test_regenerate_affected_keeps_locked(self):
        t, ms = self._published(12)  # 3 matches
        _play(t, ms[0])
        ms[1].format_review = True
        flagged = ms[2].team1[0].id
        t.set_unavailable(flagged, 1, available=False)
        res = t.regenerate("affected")
        assert [s.match_id for s in res.removed] == [ms[2].id]
        assert ms[0] in t.rounds[0] and ms[1] in t.rounds[0]
        assert ms[0].status == MatchStatus.COMPLETED
        # 3 players remain from the broken match: no full match, all left out
        assert res.added == []
        assert set(res.left_out_ids) == _ids(ms[2].team1 + ms[2].team2) - {flagged}
        assert flagged not in res.left_out_ids

    def test_regenerate_affected_with_extras(self):
        t2 = _league(9)
        ms = t2.create_draft()
        t2.publish()
        in_round = set().union(*(_ids(m.team1) | _ids(m.team2) for m in ms))
        spare = next(p.id for p in t2.players if p.id not in in_round)
        flagged = ms[0].team1[0].id
        t2.set_unavailable(flagged, 1, available=False)
        res = t2.regenerate("affected", extra_ids=[spare])
        assert len(res.added) == 1 and res.left_out_ids == []
        new = t2.rounds[0][-1]
        assert spare in _ids(new.team1 + new.team2) and flagged not in _ids(new.team1 + new.team2)
        # untouched matches stay
        assert ms[1] in t2.rounds[0]
        with pytest.raises(ValueError):
            t2.regenerate("affected", extra_ids=[ms[1].team1[0].id])

    def test_regenerate_rules(self):
        t, ms = self._published()
        with pytest.raises(ValueError):
            t.regenerate("affected")  # nothing flagged
        with pytest.raises(ValueError):
            t.regenerate("bogus")
        for m in ms:
            _play(t, m)
        t.close_round()
        with pytest.raises(RuntimeError):
            t.regenerate("full")

    def test_regenerate_draft_allowed(self):
        t = _league(8)
        t.create_draft()
        assert t.regenerate("full").regenerated_count == 1

    def test_team_mode_member_flags_team(self):
        teams = _players(4)
        t = MexicanoLeague(teams, team_mode=True)
        member = "member1"
        t.team_roster = {teams[0].id: [member, "member2"], teams[1].id: ["m3", "m4"]}
        t.create_draft()
        t.set_unavailable(member, 1, available=False)
        assert teams[0].id in t.round_info(1).unavailable_flags
        assert t.leaderboard() and next(e for e in t.leaderboard() if e["player_id"] == teams[0].id)["absences"] == 1


class TestLateJoinerAndPickle:
    def test_late_joiner_seeded_from_elo(self):
        players = _players(4)
        strengths = {p.id: 1000.0 for p in players}
        t = MexicanoLeague(players, initial_strength=strengths)
        _round(t)
        t.close_round()
        strong, weak = Player(name="Strong"), Player(name="Weak")
        t.add_player(strong, initial_strength=1400.0)
        t.add_player(weak, initial_strength=600.0)
        est = t._estimated_scores()
        assert est[strong.id] > est[weak.id]
        assert 0 < est[weak.id] < est[strong.id] <= 3.0
        assert t._stats(strong.id).played == 0
        # a played player's estimate is points per match scale
        assert all(-3 <= est[p.id] <= 4 for p in players)
        assert strong in t.players and strong.id in t._player_map

    def test_add_player_base_mexicano(self):
        t = MexicanoTournament(_players(4), [])
        p = Player(name="New")
        t.add_player(p)
        assert t.scores[p.id] == 0 and p.id in t._partner_history_rounds
        t.generate_next_round()  # 5 players: one sits out
        with pytest.raises(ValueError):
            t.add_player(p)

    def test_pickle_round_trip(self):
        t = _league(8)
        ms = _round(t, play_all=False)
        _play(t, ms[0], WIN_2_1)
        t.set_unavailable(t.players[0].id, 2, available=False, note="away")
        t2 = pickle.loads(pickle.dumps(t))
        assert t2.leaderboard() == t.leaderboard()
        assert t2.round_info(1).status == RoundStatus.PUBLISHED
        assert t2._pending_flags[2][t.players[0].id].note == "away"
        _play(t2, t2.rounds[0][1])
        t2.close_round()
        assert t2.create_draft()

    def test_loaded_league_pickles_again(self):
        """A league loaded from the DB is saved again on its next change (server restart)."""
        t = _league(4, league_config=LeagueConfig(win_points=2))
        t.create_draft()
        t2 = pickle.loads(pickle.dumps(t))
        t3 = pickle.loads(pickle.dumps(t2))
        assert t3.league_config == LeagueConfig(win_points=2)
        assert t3.round_info(1).status == RoundStatus.DRAFT

    def test_config_missing_new_field_gets_default(self):
        cfg = LeagueConfig(win_points=2)
        state = cfg.__getstate__()
        state["__dict__"] = {k: v for k, v in state["__dict__"].items() if k != "pairing_game_diff_weight"}
        loaded = LeagueConfig.__new__(LeagueConfig)
        loaded.__setstate__(state)
        assert loaded.win_points == 2 and loaded.pairing_game_diff_weight == 0.1
        assert pickle.loads(pickle.dumps(loaded)) == loaded

    def test_old_pickle_missing_league_attrs(self):
        t = _league(4)
        t.create_draft()
        for attr in ("_round_info", "_pending_flags", "_pool_override", "league_config", "_league_stats"):
            t.__dict__.pop(attr, None)
        t2 = pickle.loads(pickle.dumps(t))
        assert t2._round_info == {} and t2._pending_flags == {} and t2._pool_override is None
        assert t2.league_config == LeagueConfig()
        assert t2.leaderboard()

    def test_session_mexicano_pickle_loads_unchanged(self):
        t = MexicanoTournament(_players(5), [])
        t.generate_next_round()
        t.__dict__.pop("_partner_history_rounds")
        t2 = pickle.loads(pickle.dumps(t))
        assert t2._round_pool() == t2.players
        assert t2._sit_out_count == 1


class TestPhase2EngineSupport:
    """Engine methods added for the API layer (phase 2)."""

    def test_draft_round_cannot_be_scored(self):
        t = _league(8)
        ms = t.create_draft()
        assert all(t.is_draft_match(m) for m in ms)
        with pytest.raises(RuntimeError, match="Publish"):
            t.record_result_sets(ms[0].id, WIN_2_0)
        t.publish()
        assert not any(t.is_draft_match(m) for m in ms)
        t.record_result_sets(ms[0].id, WIN_2_0)

    def test_store_pending_sets_counts_nowhere_until_applied(self):
        t = _league(8)
        ms = _round(t, play_all=False)
        m = ms[0]
        t.store_pending_sets(m.id, WIN_2_1)
        assert m.status == MatchStatus.IN_PROGRESS
        assert m.sets == WIN_2_1 and m.score is not None
        assert all(e["matches_played"] == 0 for e in t.leaderboard())
        t.record_result_sets(m.id, m.sets, m.decider)
        assert m.status == MatchStatus.COMPLETED
        assert sum(e["matches_played"] for e in t.leaderboard()) == 4

    def test_store_pending_sets_validates_strictly(self):
        t = _league(8)
        ms = _round(t, play_all=False)
        with pytest.raises(ValueError):
            t.store_pending_sets(ms[0].id, [(6, 4), (4, 6)])
        t.record_result_sets(ms[0].id, WIN_2_0)
        with pytest.raises(ValueError, match="already has a result"):
            t.store_pending_sets(ms[0].id, WIN_2_0)

    def test_set_postponed_lifecycle(self):
        t = _league(8)
        ms = t.create_draft()
        with pytest.raises(RuntimeError, match="published"):
            t.set_postponed(ms[0].id)
        t.publish()
        t.set_postponed(ms[0].id)
        assert ms[0].postponed
        assert ms[0] not in t.pending_matches()
        t.set_postponed(ms[0].id, False)
        assert not ms[0].postponed
        t.set_postponed(ms[0].id)
        for m in ms[1:]:
            _play(t, m)
        t.close_round()  # the postponed match needs no resolution
        with pytest.raises(RuntimeError, match="closed"):
            t.set_postponed(ms[0].id, False)
        t.record_result_sets(ms[0].id, WIN_2_0)  # late score
        with pytest.raises(ValueError, match="already has a result"):
            t.set_postponed(ms[0].id)

    def test_flag_accessors(self):
        t = _league(8)
        t.set_unavailable(t.players[0].id, 1, note="away")
        assert t.unavailable_flags(1)[t.players[0].id].note == "away"
        ms = t.create_draft()
        assert t.players[0].id not in {p.id for m in ms for p in m.team1 + m.team2}
        assert t.affected_match_ids() == []
        pid = ms[0].team1[0].id
        affected = t.set_unavailable(pid, 1)
        assert affected == t.affected_match_ids() == [ms[0].id]
        assert [i.round_number for i in t.round_infos()] == [1]


class TestSportVariants:
    """A league runs as tennis singles (1v1, team_mode, unit 2) and as padel doubles (2v2, unit 4)."""

    def test_singles_full_lifecycle_with_leave_out(self):
        t = MexicanoLeague(_players(5), team_mode=True)
        ms = t.create_draft()
        assert len(ms) == 2 and all(len(m.team1) == 1 and len(m.team2) == 1 for m in ms)
        assert len(t.sit_outs[-1]) == 1
        t.publish()
        _play(t, ms[0], WIN_2_1)
        _play(t, ms[1])
        t.close_round()
        board = {e["player_id"]: e for e in t.leaderboard()}
        assert sorted(e["league_points"] for e in board.values()) == [0, 0, 1, 3, 3]
        # The player left out of round 1 is not left out again while others have played more.
        left = t.sit_outs[-1][0].id
        t.create_draft()
        assert left not in {p.id for p in t.sit_outs[-1]}

    def test_singles_flag_and_regenerate_affected(self):
        t = MexicanoLeague(_players(5), team_mode=True)
        ms = t.create_draft()
        t.publish()
        left_out = t.sit_outs[-1][0].id
        flagged = ms[0].team1[0].id
        affected = t.set_unavailable(flagged, 1)
        assert affected == [ms[0].id]
        result = t.regenerate("affected", [left_out])
        assert [s.match_id for s in result.removed] == [ms[0].id]
        assert len(result.added) == 1
        new = t.rounds[-1][-1]
        assert {p.id for p in new.team1 + new.team2} == {ms[0].team2[0].id, left_out}
        assert flagged not in {p.id for m in t.rounds[-1] for p in m.team1 + m.team2}

    def test_singles_flag_for_next_round_shrinks_pool(self):
        t = MexicanoLeague(_players(4), team_mode=True)
        _round(t)
        t.close_round()
        flagged = t.players[0].id
        t.set_unavailable(flagged, 2)
        ms = t.create_draft()
        # Three available players: one match, one left out, the flagged player in neither.
        assert len(ms) == 1
        playing = {p.id for p in ms[0].team1 + ms[0].team2}
        assert flagged not in playing and len(t.sit_outs[-1]) == 1
        assert flagged not in {p.id for p in t.sit_outs[-1]}

    def test_padel_doubles_leave_out_in_fours(self):
        t = MexicanoLeague(_players(10))
        ms = t.create_draft()
        assert len(ms) == 2 and all(len(m.team1) == 2 and len(m.team2) == 2 for m in ms)
        assert len(t.sit_outs[-1]) == 2


def _sides(m: Match) -> frozenset[str]:
    """The two sides of a 1v1 match (or of two fixed pairs), as one unordered key."""
    return frozenset((m.team1[0].id, m.team2[0].id))


def _proposal_sides(proposal: dict) -> set[frozenset[str]]:
    return {frozenset((m["team1_ids"][0], m["team2_ids"][0])) for m in proposal["matches"]}


def _random_sets(rng: random.Random, m: Match, skill: dict[str, float]) -> list[tuple[int, int]]:
    """A valid best-of-3 score; the stronger side wins each set more often."""
    diff = sum(skill[p.id] for p in m.team1) - sum(skill[p.id] for p in m.team2)
    sets: list[tuple[int, int]] = []
    while max(sum(a > b for a, b in sets), sum(b > a for a, b in sets), 0) < 2:
        games = rng.choice([0, 1, 2, 3, 4])
        sets.append((6, games) if rng.random() < 1 / (1 + math.exp(-diff)) else (games, 6))
    return sets


class _Season:
    """Plays league rounds with realistic results, so that the standings move."""

    def __init__(self, n: int, seed: int, *, team_mode: bool = True, num_rounds: int = 0, **kw):
        random.seed(seed)
        self.rng = random.Random(seed)
        players = _players(n)
        self.skill = {p.id: self.rng.gauss(0, 1) for p in players}
        strength = {pid: 1000 + 150 * s for pid, s in self.skill.items()}
        self.t = MexicanoLeague(players, team_mode=team_mode, num_rounds=num_rounds, initial_strength=strength, **kw)

    def finish(self, resolutions: dict[str, MatchResolution] | None = None) -> None:
        self.t.publish()
        for m in self.t.rounds[-1]:
            if m.id not in (resolutions or {}):
                _play(self.t, m, _random_sets(self.rng, m, self.skill))
        self.t.close_round(resolutions=resolutions)

    def play(self, rounds: int) -> list[list[Match]]:
        played = []
        for _ in range(rounds):
            played.append(self.t.create_draft())
            self.finish()
        return played


def _rotation_league(order: list[list[tuple[int, int]]], **kw) -> MexicanoLeague:
    """Four or more sides that already played the given rounds (pairs of player indexes)."""
    n = 1 + max(i for rnd in order for pair in rnd for i in pair)
    t = MexicanoLeague(_players(n), team_mode=True, num_rounds=0, **kw)
    for rnd in order:
        _force_round(t, rnd)
        for m in t.rounds[-1]:
            _play(t, m)
        t.close_round()
    return t


def _force_round(t: MexicanoLeague, pairs: list[tuple[int, int]]) -> None:
    """Draft and publish a round, then give it exactly the wanted pairings."""
    matches = t.create_draft()
    assert len(matches) == len(pairs)
    for m, (i, j) in zip(matches, pairs):
        m.team1, m.team2 = [t.players[i]], [t.players[j]]
    t.publish()


ROTATION_4 = [[(0, 1), (2, 3)], [(0, 2), (1, 3)], [(0, 3), (1, 2)]]


class TestNoAvoidableRematch:
    """1v1 and fixed pairs: a rematch happens only when the round cannot avoid it."""

    @pytest.mark.parametrize("seed", range(4))
    @pytest.mark.parametrize(
        ("n", "rounds"),
        # 8/7, 10/9 and 12/11 use every possible pairing once, so they also need the lookahead.
        [(6, 5), (8, 7), (9, 8), (10, 9), (12, 11), (16, 10)],
    )
    def test_no_rematch(self, n, rounds, seed):
        played = [_sides(m) for ms in _Season(n, seed).play(rounds) for m in ms]
        assert len(played) == rounds * (n // 2)
        assert len(set(played)) == len(played)

    def test_standings_still_decide_the_opponents(self):
        season = _Season(16, seed=1)
        season.play(2)
        rank = {e["player_id"]: e["rank"] for e in season.t.leaderboard()}
        gaps = [abs(rank[m.team1[0].id] - rank[m.team2[0].id]) for m in season.t.create_draft()]
        # Random pairings would be 17/3 ranks apart on average.
        assert sum(gaps) / len(gaps) < 3

    def test_second_cycle_repeats_each_pairing_once_and_never_back_to_back(self):
        played = _Season(8, seed=3).play(14)
        counts: dict[frozenset[str], int] = {}
        for i, ms in enumerate(played):
            for m in ms:
                counts[_sides(m)] = counts.get(_sides(m), 0) + 1
                assert i == 0 or _sides(m) not in {_sides(x) for x in played[i - 1]}
        assert set(counts.values()) == {2}

    def test_forced_rematch_is_the_oldest_pairing(self):
        t = _rotation_league(ROTATION_4)
        expected = {_sides(m) for m in t.rounds[0]}
        assert {_sides(m) for m in t.create_draft()} == expected

    def test_forced_rematch_prefers_fewest_meetings_then_age_back_to_back_last(self):
        first, second, third = ROTATION_4
        t = _rotation_league([first, second, first, second, third])
        # The third pairing was played once, the others twice, but it was played last round.
        assert {_sides(m) for m in t.create_draft()} == {_sides(m) for m in t.rounds[0]}
        # Nobody plays round 6, so in round 7 the third pairing is no longer back-to-back.
        t.publish()
        t.close_round(resolutions={m.id: MatchResolution(action=ResolutionAction.ANNUL) for m in t.rounds[-1]})
        assert {_sides(m) for m in t.create_draft()} == {_sides(m) for m in t.rounds[4]}

    def test_round_one_follows_elo(self):
        players = _players(8)
        strength = {p.id: 1000.0 + 37 * ((i * 5) % 8) for i, p in enumerate(players)}
        t = MexicanoLeague(players, team_mode=True, initial_strength=strength)
        ranked = sorted(strength, key=lambda pid: -strength[pid])
        expected = {frozenset(ranked[i : i + 2]) for i in range(0, 8, 2)}
        assert {_sides(m) for m in t.create_draft()} == expected

    def test_postponed_and_walkover_count_as_met_annulled_does_not(self):
        t = MexicanoLeague(_players(4), team_mode=True, num_rounds=0)
        _force_round(t, ROTATION_4[0])
        first, second = t.rounds[0]
        t.close_round(
            resolutions={
                first.id: MatchResolution(action=ResolutionAction.POSTPONE),
                second.id: MatchResolution(action=ResolutionAction.WALKOVER, winner_team=1),
            }
        )
        _force_round(t, ROTATION_4[1])
        played, annulled = _sides(t.rounds[1][0]), [_sides(m) for m in t.rounds[1]]
        t.close_round(resolutions={m.id: MatchResolution(action=ResolutionAction.ANNUL) for m in t.rounds[1]})
        # Round 3: round 1 is used up, the annulled pairings of round 2 are free again.
        options = [_proposal_sides(p) for p in t.propose_pairings()]
        assert all(not option & {_sides(first), _sides(second)} for option in options)
        assert set(annulled) in options
        assert played in annulled

    @pytest.mark.parametrize("seed", range(4))
    def test_every_proposal_avoids_rematches_and_plan_fields_agree(self, seed):
        season = _Season(10, seed)
        t = season.t
        met: set[frozenset[str]] = set()
        for rnd in range(1, 10):
            proposals = t.propose_pairings()
            if rnd <= 5:
                assert len(proposals) >= 3
            assert sum(p["recommended"] for p in proposals) == 1
            assert len({frozenset(_proposal_sides(p)) for p in proposals}) == len(proposals)
            for p in proposals:
                assert not _proposal_sides(p) & met
                assert p["repeat_count"] == 0 and p["exact_prev_round_repeats"] == 0
                assert not any(d["opponent_repeats"] for d in p["per_person_repeats"].values())
            # The organizer may pick any option: the rest of the season stays rematch-free.
            met |= {_sides(m) for m in t.create_draft(season.rng.choice(proposals)["option_id"])}
            season.finish()

    @pytest.mark.parametrize("opponent_repeat_weight", [0.0, 1.0])
    def test_forced_rematch_shows_in_the_plan_fields(self, opponent_repeat_weight):
        t = _rotation_league(ROTATION_4, opponent_repeat_weight=opponent_repeat_weight)
        (proposal,) = t.propose_pairings()
        assert proposal["repeat_count"] > 0
        assert proposal["exact_prev_round_repeats"] == 0
        for detail in proposal["per_person_repeats"].values():
            assert [r["count"] for r in detail["opponent_repeats"]] == [1]

    def test_skill_gap_never_forces_a_rematch(self):
        season = _Season(8, seed=2, skill_gap=0)
        played = [_sides(m) for ms in season.play(7) for m in ms]
        assert len(set(played)) == len(played)

    def test_skill_gap_violations_come_before_closeness(self):
        estimates = {"a": 3.0, "b": 2.1, "c": 2.0, "d": 0.8}
        problem = PairingProblem(order=list(estimates), estimates=estimates, meetings={}, round_number=1, skill_gap=1.0)
        # a-b c-d is closest in total (2.1) but c-d breaks the gap; a-c b-d breaks it too
        # (1.3) and a-d breaks it alone (2.2): one violation each, so the closest one wins.
        assert RoundMatcher(problem).best() == [("a", "b"), ("c", "d")]
        # With a gap of 1.25 only c-d is inside it together with a-b.
        problem.skill_gap = 1.25
        assert RoundMatcher(problem).best() == [("a", "b"), ("c", "d")]
        # A rematch weighs more than a violation.
        problem.meetings = {frozenset("cd"): [1]}
        assert RoundMatcher(problem).best() == [("a", "c"), ("b", "d")]

    def test_lookahead_avoids_a_dead_end(self):
        # The sides that have not met form two triangles joined by a perfect matching (a prism).
        # a-d b-e c-f is closest, but leaves two triangles: no rematch-free round after it.
        sides = list("adbecf")
        prism = {frozenset(p) for p in ("ab", "bc", "ac", "de", "ef", "df", "ad", "be", "cf")}
        pairs = {frozenset((x, y)) for x in sides for y in sides if x != y}
        problem = PairingProblem(
            order=sides,
            estimates={s: 3.0 - 0.5 * i for i, s in enumerate(sides)},
            meetings={pair: [1] for pair in pairs - prism},
            round_number=3,
            active=sides,
            played=dict.fromkeys(sides, 2),
        )
        dead_end = {frozenset("ad"), frozenset("be"), frozenset("cf")}
        matcher = RoundMatcher(problem)
        options = [matcher.best(), *matcher.alternatives(5), *(pairs for _, pairs in matcher.seeded())]
        for option in options:
            assert {frozenset(pair) for pair in option} <= prism
            assert {frozenset(pair) for pair in option} != dead_end
        # In the last round there is nothing to look ahead to.
        problem.rounds_left = 0
        assert {frozenset(pair) for pair in RoundMatcher(problem).best()} == dead_end

    @pytest.mark.parametrize("scope", ["full", "affected"])
    @pytest.mark.parametrize("seed", range(4))
    def test_regenerate_avoids_rematches(self, seed, scope):
        season = _Season(12, seed)
        season.play(4)
        t = season.t
        met = {_sides(m) for ms in t.rounds for m in ms}
        matches = t.create_draft()
        # One player of two or three matches drops out; the others are paired again.
        for m in matches[:2]:
            t.set_unavailable(m.team1[0].id, 5)
        kept = {m.id for m in matches[2:]}
        rest = [matches[0].team2[0].id, matches[1].team2[0].id]
        t.regenerate(scope)
        if scope == "full":
            assert len(t.rounds[-1]) == 5
            assert not {_sides(m) for m in t.rounds[-1]} & met
        else:
            # Only the two remaining players are free, so their match is fixed.
            assert {m.id for m in t.rounds[-1]} >= kept
            assert frozenset(rest) in {_sides(m) for m in t.rounds[-1]}

    def test_regenerate_affected_uses_the_free_choice(self):
        t = _rotation_league([[(0, 1), (2, 3), (4, 5), (6, 7)]])
        _force_round(t, [(0, 4), (1, 5), (2, 6), (3, 7)])
        # Players 0-3 must be paired again; 0-1 and 2-3 have met, the other pairings have not.
        for i in (4, 5, 6, 7):
            t.set_unavailable(t.players[i].id, 2)
        t.regenerate("affected")
        assert not {_sides(m) for m in t.rounds[1]} & {_sides(m) for m in t.rounds[0]}
        assert len(t.rounds[1]) == 2

    def test_left_out_and_unavailable_players(self):
        season = _Season(11, seed=5)
        t = season.t
        met: set[frozenset[str]] = set()
        for rnd in range(1, 8):
            away = {p.id for p in season.rng.sample(t.players, rnd % 3)}
            for pid in away:
                t.set_unavailable(pid, rnd)
            matches = t.create_draft()
            assert len(matches) == (11 - len(away)) // 2
            assert not away & set().union(*map(_sides, matches))
            assert not met & set(map(_sides, matches))
            met |= set(map(_sides, matches))
            season.finish()

    def test_fixed_pairs(self):
        season = _Season(8, seed=7)
        season.t.team_roster = {p.id: [f"{p.id}-a", f"{p.id}-b"] for p in season.t.players}
        played = [_sides(m) for ms in season.play(7) for m in ms]
        assert len(set(played)) == 28

    def test_session_team_mode_is_not_changed(self):
        t = MexicanoTournament(_players(8), [], team_mode=True)
        groups = t._form_groups(list(t.players))
        assert [[p.name for p in g] for g in groups] == [["P1", "P2"], ["P3", "P4"], ["P5", "P6"], ["P7", "P8"]]

    def test_large_pool_is_fast(self):
        season = _Season(64, seed=1)
        played = [_sides(m) for ms in season.play(4) for m in ms]
        start = time.perf_counter()
        proposals = season.t.propose_pairings()
        elapsed = time.perf_counter() - start
        assert all(not _proposal_sides(p) & set(played) for p in proposals)
        assert elapsed < 10  # about 0.5 s on a laptop; generous for a loaded CI machine


class TestIndividualExactRepeat:
    """Individual 2v2: the same two pairs never meet again while the round can avoid it."""

    @staticmethod
    def _match(m: Match) -> frozenset[frozenset[str]]:
        return frozenset((frozenset(_ids(m.team1)), frozenset(_ids(m.team2))))

    @pytest.mark.parametrize("seed", range(12))
    def test_no_exact_repeat(self, seed):
        played = [self._match(m) for ms in _Season(8, seed, team_mode=False).play(10) for m in ms]
        assert len(set(played)) == len(played)

    def test_four_players_use_every_split_first(self):
        season = _Season(4, seed=0, team_mode=False)
        played = [self._match(m) for ms in season.play(3) for m in ms]
        assert len(set(played)) == 3
        # Round 4 cannot avoid a repeat and must still work, for proposals too.
        assert season.t.propose_pairings()
        assert len(season.t.create_draft()) == 1

    def test_exhausted_group_trades_players(self):
        t = _league(8, num_rounds=0)
        group, other = t.players[:4], t.players[4:]
        t._met_matches = {
            t._match_fingerprint([group[a].id, group[b].id], [group[c].id, group[d].id])
            for (a, b), (c, d) in t._PAIRING_SCHEMES
        }
        groups = t._break_exact_repeats([list(group), list(other)])
        assert sorted(p.name for g in groups for p in g) == [f"P{i}" for i in range(1, 9)]
        assert all(len(g) == 4 and t._fresh_schemes(g) for g in groups)
        for proposal in t.propose_pairings():
            assert t._exact_repeats(proposal) == 0

    def test_history_is_rebuilt_for_an_older_pickle(self):
        season = _Season(8, seed=1, team_mode=False)
        season.play(2)
        expected = season.t._met_matches
        state = pickle.loads(pickle.dumps(season.t))
        del state.__dict__["_met_matches"]
        assert state._met_matches == expected and len(expected) == 4


class TestPairingCloseness:
    """1v1 and fixed pairs: the organizer's balance between new and near-strength opponents."""

    # a-b and c-d are the nearest opponents; a-c b-d is the nearest pairing without a rematch.
    ESTIMATES = {"a": 3.0, "b": 2.9, "c": 1.0, "d": 0.9}
    NEAREST = [("a", "b"), ("c", "d")]
    NEW = [("a", "c"), ("b", "d")]

    def _best(self, closeness: int, met_in: int, round_number: int = 5, **kw) -> list[tuple[str, str]]:
        meetings = {frozenset("ab"): [met_in], frozenset("cd"): [met_in]}
        return RoundMatcher(
            PairingProblem(
                order=list(self.ESTIMATES),
                estimates=self.ESTIMATES,
                meetings=meetings,
                round_number=round_number,
                closeness=closeness,
                gap_unit=3.0,
                **kw,
            )
        ).best()

    @pytest.mark.parametrize(
        ("closeness", "met_in", "expected"),
        [
            (0, 1, NEW),  # strict: never while new opponents are left
            (50, 4, NEW),  # last round: too soon
            (50, 1, NEAREST),  # four rounds ago: worth it
            (75, 4, NEAREST),
            (100, 4, NEAREST),
        ],
    )
    def test_price_of_a_rematch(self, closeness, met_in, expected):
        assert self._best(closeness, met_in) == expected

    def test_skill_gap_comes_first(self):
        assert self._best(25, met_in=4) == self.NEW
        assert self._best(25, met_in=4, skill_gap=1.0) == self.NEAREST

    def test_rematches_increase_and_opponents_get_closer(self):
        def season(closeness: int) -> tuple[int, float]:
            rematches, gap = 0, 0.0
            for seed in range(4):
                s = _Season(12, seed, league_config=LeagueConfig(pairing_closeness=closeness))
                met: set[frozenset[str]] = set()
                for _ in range(8):
                    ms = s.t.create_draft()
                    est = s.t._estimated_scores()
                    rematches += sum(_sides(m) in met for m in ms)
                    gap += sum(abs(est[m.team1[0].id] - est[m.team2[0].id]) for m in ms)
                    met |= {_sides(m) for m in ms}
                    s.finish()
            return rematches, gap

        results = [season(c) for c in (0, 50, 100)]
        assert results[0][0] == 0
        assert results[0][0] < results[1][0] < results[2][0]
        assert results[0][1] > results[1][1] > results[2][1]

    @pytest.mark.parametrize("closeness", [25, 50, 100])
    def test_recommended_proposal_is_the_automatic_pairing(self, closeness):
        season = _Season(10, seed=1, league_config=LeagueConfig(pairing_closeness=closeness))
        season.play(6)
        proposals = season.t.propose_pairings()
        best = next(p for p in proposals if p["recommended"])
        assert "price" not in best
        assert set(_proposal_sides(best)) == {_sides(m) for m in season.t.create_draft()}

    def test_change_during_the_league(self):
        t = _rotation_league(ROTATION_4)
        t.propose_pairings()
        t.update_league_config(pairing_closeness=100)
        assert t.league_config.pairing_closeness == 100
        assert t.league_config.walkover_win_counts is False
        assert not t._pending_proposals
        with pytest.raises(ValueError):
            t.update_league_config(pairing_closeness=101)

    def test_old_pickles_keep_new_opponents_first(self):
        config = LeagueConfig()
        del config.__dict__["pairing_closeness"]
        assert pickle.loads(pickle.dumps(config)).pairing_closeness == 0
