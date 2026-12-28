"""The Pozo engine: full events, corrections, changes while it runs, end, play-offs and pickles."""

from __future__ import annotations

import pickle
import random

import pytest

from backend.models import Court, Match, MatchStatus, Player, PozoPhase, TournamentType
from backend.tournaments.errors import MatchClearBlocked
from backend.tournaments.pozo import PozoConfig, PozoSettingsPatch, PozoTournament


def _event(entries: int = 12, courts: int = 3, **options) -> PozoTournament:
    options.setdefault("seed", 7)
    players = [Player(name=f"P{n:02}", id=f"p{n:02}") for n in range(entries)]
    return PozoTournament(players, [Court(name=f"C{n}") for n in range(1, courts + 1)], **options)


def _fixed_teams(teams: int = 6, courts: int = 3) -> PozoTournament:
    t = _event(teams, courts, team_mode=True)
    t.team_roster = {p.id: [f"{p.id}a", f"{p.id}b"] for p in t.players}
    t.team_member_names = {p.id: [f"{p.name} A", f"{p.name} B"] for p in t.players}
    return t


def _ids(match: Match) -> tuple[list[str], list[str]]:
    return [p.id for p in match.team1], [p.id for p in match.team2]


def _courts(t: PozoTournament, number: int = 0) -> list[tuple[list[str], list[str]]]:
    return [_ids(m) for m in t.rounds[number - 1]]


def _play(t: PozoTournament, winner: int | None = None, rng: random.Random | None = None) -> None:
    """Score every open match of the current round; *winner* fixes the side."""
    rng = rng or random.Random(t.current_round)
    for match in t.pending_matches():
        side = winner or rng.choice((1, 2))
        t.record_result(match.id, (4, 2) if side == 1 else (2, 4))


def _rounds(t: PozoTournament, count: int, winner: int | None = None) -> None:
    for _ in range(count):
        t.generate_next_round()
        _play(t, winner)


def _winners_of(match: Match) -> set[str]:
    assert match.score is not None
    return {p.id for p in (match.team1 if match.score[0] > match.score[1] else match.team2)}


def _everyone_placed(t: PozoTournament) -> None:
    playing = [p.id for m in t.current_round_matches() for p in m.team1 + m.team2]
    placed = playing + [p.id for p in t.resting()]
    assert sorted(placed) == sorted(p.id for p in t.players)


def _reload(t: PozoTournament) -> PozoTournament:
    """Save, load, save again, load: the second save is where a broken config fails."""
    again = pickle.loads(pickle.dumps(pickle.loads(pickle.dumps(t))))
    assert again.leaderboard() == t.leaderboard()
    assert again.config == t.config
    assert again.phase == t.phase
    return again


# ── Creation ────────────────────────────────────────────────────────────────


def test_the_type_is_stored_as_pozo() -> None:
    assert TournamentType("pozo") is TournamentType.POZO


@pytest.mark.parametrize(("entries", "courts", "team_mode"), [(7, 3, False), (12, 1, False), (3, 3, True)])
def test_a_new_event_needs_two_courts(entries: int, courts: int, team_mode: bool) -> None:
    with pytest.raises(ValueError, match="at least 2 courts"):
        _event(entries, courts, team_mode=team_mode)


@pytest.mark.parametrize(
    "bad",
    [{"unit": "sets"}, {"num_rounds": 101}, {"num_rounds": -1}, {"time_limit_minutes": 14}, {"shuffle_every": 101}],
)
def test_values_out_of_range_are_refused(bad: dict) -> None:
    with pytest.raises(ValueError):
        _event(**bad)


def test_fixed_teams_never_change_partners() -> None:
    assert _event(6, team_mode=True, shuffle_every=1).shuffle_every == 0


# ── Full events ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("entries", "courts", "team_mode"),
    [(12, 3, False), (14, 3, False), (6, 3, True), (7, 3, True), (4, 2, True), (8, 4, True)],
    ids=["individuals", "individuals-resting", "teams", "teams-resting", "1v1-two-courts", "1v1"],
)
def test_a_full_event_from_draw_to_final(entries: int, courts: int, team_mode: bool) -> None:
    t = _event(entries, courts, team_mode=team_mode, num_rounds=5)
    rng = random.Random(1)
    for number in range(1, 6):
        previous = t.current_round_matches()
        t = _reload(t)
        t.generate_next_round()
        assert t.current_round == number
        _everyone_placed(t)
        info = t.round_info()
        for match, before in zip(t.current_round_matches(), previous):
            # Two sides that just met are never on the same court again.
            assert {p.id for p in match.team1 + match.team2} != {p.id for p in before.team1 + before.team2}
        if previous:
            for match in previous:
                for pid in _winners_of(match):
                    assert info.players[pid].move in ("up", "stay")
        _play(t, rng=rng)

    with pytest.raises(RuntimeError, match="All rounds have been played"):
        t.generate_next_round()
    assert t.end_due(now=0)
    assert not t.is_finished
    t.end_rounds()
    final = t.playoff_teams(1)
    t.start_planned_playoffs(t.plan_playoffs([pid for team in final for pid in team]))
    assert t.phase == PozoPhase.PLAYOFFS
    t = _reload(t)
    (match,) = t.pending_playoff_matches()
    assert [sorted(side) for side in _ids(match)] == [sorted(team) for team in final]
    t.record_playoff_result(match.id, (6, 3))
    assert t.phase == PozoPhase.FINISHED
    assert t.is_finished
    assert t.champion() == match.team1


def test_no_ladder_match_has_sets_and_play_off_matches_are_not_ladder_matches() -> None:
    t = _event()
    _rounds(t, 2)
    assert all(m.sets is None and t.is_ladder_match(m) for m in t.all_matches())
    t.end_rounds()
    t.start_planned_playoffs(t.plan_playoffs([p for team in t.playoff_teams(1) for p in team]))
    assert not any(t.is_ladder_match(m) for m in t.playoff_matches())


# ── Scores ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("score", [(0, 0), (3, 3), (100, 3), (-1, 3), (1.5, 0), (True, 0)])
def test_level_and_impossible_scores_are_refused(score: tuple) -> None:
    t = _event()
    match = t.generate_next_round()[0]
    with pytest.raises(ValueError):
        t.record_result(match.id, score)
    assert match.score is None


def test_any_total_up_to_99_a_side_is_accepted() -> None:
    t = _event(unit="points")
    match = t.generate_next_round()[0]
    t.record_result(match.id, (99, 98))
    assert match.status == MatchStatus.COMPLETED


def test_walkover_moves_the_winners_up_and_adds_no_points() -> None:
    t = _event()
    t.generate_next_round()
    match = t.rounds[0][2]
    winners = {p.id for p in match.team2}
    t.record_walkover(match.id, 2)
    assert (match.walkover, match.score) == (True, (0, 1))
    for row in t.leaderboard():
        if row["player_id"] in winners:
            assert (row["wins"], row["total_points"]) == (1, 0)
    _play(t)
    t.generate_next_round()
    assert all(t.round_info().players[pid].position == 2 for pid in winners)

    t.record_result(match.id, (2, 4))
    assert not match.walkover


def test_clearing_is_limited_to_the_latest_round() -> None:
    t = _event()
    _rounds(t, 2)
    with pytest.raises(MatchClearBlocked, match="latest round"):
        t.clear_result(t.rounds[0][0].id)
    t.record_walkover(t.rounds[1][0].id, 1)
    t.clear_result(t.rounds[1][0].id)
    assert (t.rounds[1][0].score, t.rounds[1][0].walkover) == (None, False)
    t.record_result(t.rounds[1][0].id, (4, 1))
    t.end_rounds()
    with pytest.raises(MatchClearBlocked, match="rounds are running"):
        t.clear_result(t.rounds[1][0].id)


# ── Corrections (rule 2.9) ──────────────────────────────────────────────────


def _flip(match: Match) -> tuple[int, int]:
    assert match.score is not None
    return match.score[1], match.score[0]


def test_a_correction_that_keeps_the_winner_changes_only_the_score() -> None:
    t = _event()
    _rounds(t, 1)
    t.generate_next_round()
    match = t.rounds[0][0]
    outcome = t.record_result(match.id, (9, 7) if match.score[0] > match.score[1] else (7, 9))
    assert not outcome.winner_changed
    assert not outcome.next_round_can_be_redrawn


def test_a_new_winner_offers_a_redraw_while_the_next_round_is_open() -> None:
    t = _event()
    _rounds(t, 1)
    t.generate_next_round()
    drawn = _courts(t)
    match = t.rounds[0][0]
    outcome = t.record_result(match.id, _flip(match))
    assert outcome.winner_changed and outcome.next_round_can_be_redrawn
    assert _courts(t) == drawn  # The courts stay as played until the organizer draws again.
    t.redraw_round()
    assert t.current_round == 2
    assert {p.id for p in t.rounds[1][0].team1 + t.rounds[1][0].team2} >= _winners_of(match)


def test_a_new_winner_offers_no_redraw_once_the_next_round_has_a_score() -> None:
    t = _event()
    _rounds(t, 1)
    t.generate_next_round()
    t.record_result(t.rounds[1][0].id, (4, 0))
    drawn = _courts(t)
    match = t.rounds[0][0]
    outcome = t.record_result(match.id, _flip(match))
    assert outcome.winner_changed and not outcome.next_round_can_be_redrawn
    with pytest.raises(RuntimeError, match="cannot be undone"):
        t.redraw_round()
    assert _courts(t) == drawn


def test_an_older_correction_never_moves_people_again() -> None:
    t = _event()
    _rounds(t, 2)
    t.generate_next_round()
    match = t.rounds[0][0]
    outcome = t.record_result(match.id, _flip(match))
    assert outcome.winner_changed and not outcome.next_round_can_be_redrawn


def test_after_the_play_offs_start_the_last_winner_is_fixed() -> None:
    t = _event()
    _rounds(t, 2)
    t.end_rounds()
    t.start_planned_playoffs(t.plan_playoffs([p for team in t.playoff_teams(1) for p in team]))
    last, first = t.rounds[1][0], t.rounds[0][0]
    with pytest.raises(RuntimeError, match="last round cannot change"):
        t.record_result(last.id, _flip(last))
    t.record_result(last.id, (9, 1) if last.score[0] > last.score[1] else (1, 9))
    assert t.record_result(first.id, _flip(first)).winner_changed


# ── Undo ────────────────────────────────────────────────────────────────────


def test_undo_and_draw_again_give_the_same_round() -> None:
    t = _event(14)
    _rounds(t, 3)
    t.generate_next_round()
    drawn = (_courts(t), [p.id for p in t.resting()], t.shuffled[-1])
    t.undo_round()
    assert t.current_round == 3
    t.generate_next_round()
    assert (_courts(t), [p.id for p in t.resting()], t.shuffled[-1]) == drawn
    t.redraw_round()
    assert (_courts(t), [p.id for p in t.resting()], t.shuffled[-1]) == drawn


def test_undo_is_refused_with_a_result_or_a_score_in_review() -> None:
    t = _event()
    t.generate_next_round()
    match = t.rounds[0][0]
    match.format_review = True
    assert not t.can_undo_round()
    with pytest.raises(RuntimeError):
        t.undo_round()
    match.format_review = False
    t.record_walkover(match.id, 1)
    with pytest.raises(RuntimeError):
        t.undo_round()
    assert t.current_round == 1


def test_the_next_round_needs_every_score_and_no_open_dispute() -> None:
    t = _event()
    t.generate_next_round()
    with pytest.raises(RuntimeError, match="3 matches still to play"):
        t.generate_next_round()
    t.record_result(t.rounds[0][0].id, (4, 2))
    t.record_result(t.rounds[0][1].id, (4, 2))
    with pytest.raises(RuntimeError, match="1 match still to play"):
        t.end_rounds()
    _play(t)
    t.rounds[0][0].disputed = True
    for action in (t.generate_next_round, t.end_rounds, t.finish_without_playoffs):
        with pytest.raises(RuntimeError, match="disputed"):
            action()


# ── Settings ────────────────────────────────────────────────────────────────


def test_a_new_interval_applies_from_the_next_draw() -> None:
    t = _event(shuffle_every=3)
    _rounds(t, 2)
    assert t.shuffled == [False, False]
    t.update_settings(PozoSettingsPatch(shuffle_every=1))
    assert t.next_round_shuffled()
    _rounds(t, 2)
    t.update_settings(PozoSettingsPatch(shuffle_every=0))
    assert not t.next_round_shuffled()
    _rounds(t, 1)
    assert t.shuffled == [False, False, True, True, False]
    info = t.round_info()
    assert not any(p.new_partner for p in info.players.values() if p.move == "stay" and p.position == 1)


def test_shuffle_rounds_are_announced_one_round_ahead() -> None:
    t = _event(shuffle_every=2, num_rounds=5)
    flags = []
    for _ in range(5):
        t.generate_next_round()
        flags.append((t.round_info().shuffled, t.round_info().next_round_shuffled))
        _play(t)
    assert flags == [(False, False), (False, True), (True, False), (False, True), (True, False)]
    assert t.round_info(2).next_round_shuffled
    partners = [{pid for pid, p in t.round_info(n).players.items() if p.new_partner} for n in (2, 3)]
    assert partners[0] == set()
    assert len(partners[1]) == 12


def test_rounds_cannot_drop_below_the_drawn_ones_and_time_can_be_removed() -> None:
    t = _event(time_limit_minutes=60)
    _rounds(t, 3)
    with pytest.raises(ValueError, match="fewer than the rounds already drawn"):
        t.update_settings(PozoSettingsPatch(num_rounds=2))
    t.update_settings(PozoSettingsPatch(num_rounds=3))
    assert (t.num_rounds, t.time_limit_minutes) == (3, 60)
    t.update_settings(PozoSettingsPatch(time_limit_minutes=None))
    assert (t.num_rounds, t.time_limit_minutes) == (3, None)
    t.update_settings(PozoSettingsPatch(num_rounds=0))
    _rounds(t, 8)
    assert t.current_round == 11


def test_unit_can_change_after_a_score_and_teams_keep_partners() -> None:
    t = _event()
    t.generate_next_round()
    t.update_settings(PozoSettingsPatch(unit="points"))
    t.record_result(t.rounds[0][0].id, (16, 12))
    t.update_settings(PozoSettingsPatch(unit="games"))
    assert t.unit == "games"
    with pytest.raises(ValueError, match="fixed teams"):
        _fixed_teams().update_settings(PozoSettingsPatch(shuffle_every=2))


def test_a_changed_config_survives_two_saves() -> None:
    t = _event()
    _rounds(t, 1)
    t = _reload(t)
    t.update_settings(PozoSettingsPatch(shuffle_every=4, num_rounds=12))
    t = _reload(t)
    assert (t.shuffle_every, t.num_rounds) == (4, 12)


def test_a_config_saved_without_a_newer_field_gets_its_default() -> None:
    old = PozoConfig()
    del old.__dict__["shuffle_every"]
    loaded = pickle.loads(pickle.dumps(old))
    assert loaded.shuffle_every == 1
    assert pickle.loads(pickle.dumps(loaded)) == loaded


# ── Courts and players ──────────────────────────────────────────────────────


def test_fewer_courts_apply_from_the_next_round() -> None:
    t = _event()
    _rounds(t, 1)
    t.generate_next_round()
    t.update_courts(t.courts[:2])
    assert len(t.current_round_matches()) == 3
    _play(t)
    t.generate_next_round()
    assert [m.court for m in t.current_round_matches()] == t.courts
    assert len(t.resting()) == 4
    _everyone_placed(t)
    with pytest.raises(ValueError, match="At least one court"):
        t.update_courts([])


def test_a_late_player_waits_then_starts_on_the_bottom_court() -> None:
    t = _event()
    t.generate_next_round()
    late = Player(name="Late", id="late")
    t.add_player(late)
    assert t.resting() == [late]
    assert t.round_info().resting == ["late"]
    _play(t)
    t = _reload(t)
    t.generate_next_round()
    arrived = t.round_info().players["late"]
    assert (arrived.position, arrived.move) == (3, "new")
    assert len(t.resting()) == 1
    late = t.players[-1]
    with pytest.raises(ValueError, match="already in this tournament"):
        t.add_player(late)


def test_a_court_opens_when_enough_players_arrive() -> None:
    t = _event(8, 3)
    _rounds(t, 1)
    for n in range(4):
        t.add_player(Player(name=f"Late {n}", id=f"late{n}"))
    t.generate_next_round()
    assert len(t.current_round_matches()) == 3
    assert {p.id for p in t.rounds[1][2].team1 + t.rounds[1][2].team2} >= {f"late{n}" for n in range(4)}


def test_players_leave_down_to_one_court_and_below() -> None:
    t = _event(9, 2)
    t.generate_next_round()
    playing = t.rounds[0][0].team1[0]
    with pytest.raises(RuntimeError, match="Enter the result"):
        t.remove_player(playing.id)
    t.remove_player(t.resting()[0].id)
    _play(t)
    for _ in range(4):
        t.remove_player(t.players[0].id)
    t.generate_next_round()
    assert len(t.current_round_matches()) == 1
    _everyone_placed(t)
    _play(t)
    t.remove_player(t.players[0].id)
    with pytest.raises(ValueError, match="Not enough players"):
        t.generate_next_round()
    assert t.current_round == 2
    board = t.leaderboard()
    assert [row["removed"] for row in board] == [False] * 3 + [True] * 6
    assert all(row["rank"] is None and row["position"] is None for row in board if row["removed"])
    assert sum(row["matches_played"] for row in board) == 12


def test_a_redraw_after_departures_that_cannot_be_drawn_keeps_the_round() -> None:
    t = _event(8, 2)
    _rounds(t, 1)
    t.generate_next_round()
    drawn = _courts(t)
    t.players = t.players[:3]
    with pytest.raises(ValueError, match="Not enough players"):
        t.redraw_round()
    assert _courts(t) == drawn


# ── Table and history ───────────────────────────────────────────────────────


def test_the_last_result_moves_everyone_once_more() -> None:
    t = _event(courts=3)
    t.generate_next_round()
    _play(t, winner=1)
    first = t.rounds[0]
    board = t.leaderboard()
    expected = [first[0].team1, first[1].team1, first[0].team2, first[2].team1, first[1].team2, first[2].team2]
    assert [row["player_id"] for row in board] == [p.id for team in expected for p in team]
    assert [row["rank"] for row in board] == [1, 1, 3, 3, 5, 5, 7, 7, 9, 9, 11, 11]
    assert [row["position"] for row in board] == [1] * 4 + [2] * 4 + [3] * 4


def test_the_table_waits_for_the_round_to_be_complete() -> None:
    t = _event()
    _rounds(t, 1)
    before = [(row["player_id"], row["rank"]) for row in t.leaderboard()]
    t.generate_next_round()
    t.record_result(t.rounds[1][2].id, (4, 0))
    after = t.leaderboard()
    assert [(row["player_id"], row["rank"]) for row in after] == before
    assert sum(row["matches_played"] for row in after) == 16


def test_the_path_lists_courts_partners_scores_and_rests() -> None:
    t = _event(13)
    t.generate_next_round()
    rester = t.resting()[0]
    match = t.rounds[0][0]
    player, partner = match.team1
    t.record_result(match.id, (5, 3))
    paths = {row["player_id"]: row["path"] for row in t.leaderboard()}
    rest = paths[rester.id][0]
    assert (rest["round"], rest["result"], rest["position"]) == (1, "rest", None)
    step = paths[player.id][0]
    assert (step["position"], step["result"], step["partner"], step["score"]) == (1, "win", partner.name, (5, 3))
    assert paths[match.team2[0].id][0]["score"] == (3, 5)
    _play(t)
    t.generate_next_round()
    info = t.round_info()
    assert info.players[rester.id].move == "back"
    assert info.return_position == 3


def test_round_one_has_no_movement() -> None:
    t = _event()
    assert t.round_info().round_number == 0
    t.generate_next_round()
    assert all(p.move is None and not p.new_partner for p in t.round_info().players.values())
    with pytest.raises(KeyError):
        t.round_info(2)


# ── End by rounds and time ──────────────────────────────────────────────────


def test_time_counts_from_the_first_draw_without_a_timer_and_only_offers_the_end() -> None:
    t = _event(time_limit_minutes=60, num_rounds=0)
    assert t.time_left_seconds(1000.0) is None
    t.generate_next_round(now=1000.0)
    assert t.time_left_seconds(1000.0 + 25 * 60) == 35 * 60
    assert not t.end_due(1000.0 + 59 * 60)
    _play(t)
    late = 1000.0 + 61 * 60
    assert (t.time_left_seconds(late), t.end_due(late)) == (0, True)
    t.generate_next_round(now=late)  # No rule refuses a round.
    assert t.started_at == 1000.0


def test_with_a_timer_the_time_starts_with_the_timer() -> None:
    t = _event(time_limit_minutes=60)
    t.generate_next_round()
    assert t.started_at is None
    t.start_clock(500.0)
    t.start_clock(900.0)
    assert t.started_at == 500.0


def test_undoing_the_first_round_resets_the_time() -> None:
    t = _event(time_limit_minutes=60)
    t.generate_next_round(now=10.0)
    t.undo_round()
    assert t.started_at is None


def test_ending_undoing_the_end_and_finishing() -> None:
    t = _event()
    with pytest.raises(RuntimeError, match="Draw a round first"):
        t.end_rounds()
    _rounds(t, 2)
    t.end_rounds()
    for action in (t.generate_next_round, t.undo_round):
        with pytest.raises(RuntimeError, match="rounds have ended"):
            action()
    t = _reload(t)
    t.undo_end_rounds()
    _rounds(t, 1)
    t.finish_without_playoffs()
    t = _reload(t)
    assert t.is_finished
    first = [row["player_id"] for row in t.leaderboard() if row["rank"] == 1]
    assert [[p.id for p in team] for team in t.winners()] == [first]
    assert len(first) == 2
    with pytest.raises(RuntimeError):
        t.undo_end_rounds()
    with pytest.raises(RuntimeError):
        t.add_player(Player(name="X"))
    with pytest.raises(RuntimeError):
        t.update_settings(PozoSettingsPatch(num_rounds=20))


# ── Play-offs ───────────────────────────────────────────────────────────────


def _last_round_pairs(t: PozoTournament) -> set[frozenset[str]]:
    return {frozenset(p.id for p in team) for m in t.rounds[-1] for team in (m.team1, m.team2)}


def _meetings(t: PozoTournament) -> list[set[frozenset[str]]]:
    return [{frozenset(p.id for p in m.team1), frozenset(p.id for p in m.team2)} for m in t.pending_playoff_matches()]


def _start(t: PozoTournament, courts: int, **options) -> list[frozenset[str]]:
    teams = t.playoff_teams(courts)
    t.start_planned_playoffs(t.plan_playoffs([p for team in teams for p in team], **options))
    return [frozenset(team) for team in teams]


@pytest.mark.parametrize("seed", range(12))
def test_the_final_is_between_the_winners_of_court_1_and_court_2(seed: int) -> None:
    t = _event(seed=seed)
    _rounds(t, 3)
    t.end_rounds()
    winners = [frozenset(_winners_of(m)) for m in t.rounds[-1][:2]]
    teams = _start(t, 1)
    assert teams == winners
    assert set(teams) <= _last_round_pairs(t)
    assert _meetings(t) == [set(winners)]


@pytest.mark.parametrize(("courts", "entries", "team_mode"), [(3, 12, False), (2, 8, False), (4, 8, True)])
def test_semi_finals_pair_1_with_4_and_2_with_3_without_a_rematch(courts: int, entries: int, team_mode: bool) -> None:
    t = _event(entries, courts, team_mode=team_mode)
    _rounds(t, 3)
    t.end_rounds()
    last = [{frozenset(p.id for p in m.team1), frozenset(p.id for p in m.team2)} for m in t.rounds[-1]]
    a, c, b, d = _start(t, 2, third_place=True)
    meetings = _meetings(t)
    assert sorted(meetings, key=str) == sorted([{a, d}, {c, b}], key=str)
    assert not any(meeting in last for meeting in meetings)
    while t.phase == PozoPhase.PLAYOFFS:
        t.record_playoff_result(t.pending_playoff_matches()[0].id, (6, 4))
    assert t.champion() is not None
    _reload(t)


def test_quarter_finals_take_four_courts_without_a_rematch() -> None:
    t = _event(16, 4)
    _rounds(t, 3)
    t.end_rounds()
    assert t.playoff_court_choices() == [1, 2, 4]
    last = [{frozenset(p.id for p in m.team1), frozenset(p.id for p in m.team2)} for m in t.rounds[-1]]
    _start(t, 4)
    assert len(_meetings(t)) == 4
    assert not any(meeting in last for meeting in _meetings(t))
    assert set(t.seed_info()) == {p.id for p in t.players}
    assert t.seeding_lock_reason() is None


def test_only_play_offs_that_fit_the_courts_are_offered() -> None:
    t = _event(12, 3)
    assert t.playoff_court_choices() == []
    _rounds(t, 1)
    assert t.playoff_court_choices() == [1, 2]
    with pytest.raises(ValueError, match="do not fit"):
        t.playoff_teams(4)


def test_external_participants_are_refused() -> None:
    t = _event()
    _rounds(t, 1)
    t.end_rounds()
    with pytest.raises(ValueError, match="no external participants"):
        t.plan_playoffs([p for team in t.playoff_teams(1) for p in team], extra_players=[("Guest", 3)])


@pytest.mark.parametrize("leaver_court", [0, 1])
def test_a_pair_member_who_left_is_replaced_and_the_other_pairs_stay(leaver_court: int) -> None:
    t = _event()
    _rounds(t, 3)
    t.end_rounds()
    intact = t.playoff_teams()
    leaver, widow = sorted(_winners_of(t.rounds[-1][leaver_court]))
    t.remove_player(leaver)
    teams = t.playoff_teams()
    assert teams[leaver_court][0] == widow
    # The lowest of the table takes the place, the pairs above are untouched.
    assert teams[leaver_court][1] == intact[-1][1]
    assert [team for i, team in enumerate(teams) if i != leaver_court] == intact[:leaver_court] + intact[
        leaver_court + 1 : -1
    ]
    _start(t, 1)
    assert _meetings(t) == [{frozenset(teams[0]), frozenset(teams[1])}]


def test_a_resting_player_takes_the_place_of_a_partner_who_left() -> None:
    t = _event(13)
    _rounds(t, 3)
    t.end_rounds()
    rester = t.resting()[0].id
    leaver, widow = sorted(_winners_of(t.rounds[-1][0]))
    t.remove_player(leaver)
    _start(t, 2)
    seeds = [[p.id for p in team] for team in t.playoff_bracket.original_teams]
    # The substitute does not move the pair down the seeding.
    assert seeds[0] == [widow, rester]


def test_play_offs_need_the_ended_rounds() -> None:
    t = _event()
    _rounds(t, 1)
    with pytest.raises(RuntimeError, match="End Pozo first"):
        t.plan_playoffs([p for team in t.playoff_teams(1) for p in team])


def test_withdrawal_of_a_fixed_team_member_in_the_play_offs() -> None:
    t = _fixed_teams(6, 3)
    _rounds(t, 2)
    t.end_rounds()
    (top,), _, _, (bottom,) = _start(t, 2)
    with pytest.raises(RuntimeError, match="Use withdrawal"):
        t.remove_player(top)
    record, created = t.withdraw(f"{top}a")
    assert record.entry_key in t.withdrawals
    assert [m.walkover for m in created] == [True]
    assert [p.id for p in created[0].winner_team] == [bottom]
    _reload(t)


def _shuffled_rounds_as_announced(t: PozoTournament, rounds: int) -> list[tuple[int | None, bool]]:
    """Before each draw: the announced round, and whether the draw that follows changes partners."""
    seen = []
    for _ in range(rounds):
        _play(t)
        announced = t.upcoming_shuffle_round()
        t.generate_next_round()
        seen.append((announced, t.shuffled[-1]))
    return seen


def test_the_announced_shuffle_round_is_the_one_that_is_drawn() -> None:
    t = _event(num_rounds=0, shuffle_every=3)
    t.generate_next_round()
    assert t.upcoming_shuffle_round() == 4
    seen = _shuffled_rounds_as_announced(t, 9)
    for number, (announced, shuffled) in enumerate(seen, start=2):
        assert shuffled == (announced == number)


def test_no_shuffle_is_announced_when_none_can_happen() -> None:
    never = _event(shuffle_every=0)
    fixed = _fixed_teams()
    beyond = _event(num_rounds=3, shuffle_every=3)
    for t in (never, fixed, beyond):
        t.generate_next_round()
        assert t.upcoming_shuffle_round() is None
    ended = _event(shuffle_every=1)
    ended.generate_next_round()
    _play(ended)
    ended.end_rounds()
    assert ended.upcoming_shuffle_round() is None


# ── What the screens derive ─────────────────────────────────────────────────


def test_the_redraw_is_due_only_while_the_winners_and_the_latest_round_differ() -> None:
    t = _event()
    _rounds(t, 1)
    t.generate_next_round()
    match = t.rounds[0][0]
    score = match.score
    assert not t.redraw_due()
    t.record_result(match.id, _flip(match))
    assert t.redraw_due()
    assert _reload(t).redraw_due()  # Derived, so it is there after a restart.
    t.record_result(match.id, score)
    assert not t.redraw_due()
    t.record_result(match.id, _flip(match))
    t.redraw_round()
    assert not t.redraw_due()


def test_a_walkover_to_the_other_side_makes_the_redraw_due() -> None:
    t = _event()
    _rounds(t, 1, winner=1)
    t.generate_next_round()
    t.record_walkover(t.rounds[0][1].id, 2)
    assert t.redraw_due()


def test_no_redraw_is_due_once_the_latest_round_has_a_score() -> None:
    t = _event()
    _rounds(t, 1)
    t.generate_next_round()
    t.record_result(t.rounds[1][0].id, (4, 0))
    t.record_result(t.rounds[0][0].id, _flip(t.rounds[0][0]))
    assert not t.redraw_due()


@pytest.mark.parametrize("team_mode", [False, True])
def test_changes_after_the_draw_do_not_make_a_redraw_due(team_mode: bool) -> None:
    """Only a changed winner counts: not the roster, the courts or the partner interval."""
    rng = random.Random(3)
    for seed in range(30):
        entries = rng.randrange(8, 15)
        t = _event(entries, rng.randrange(2, 5), seed=seed, team_mode=team_mode)
        _rounds(t, rng.randrange(1, 4), winner=None)
        t.generate_next_round()
        assert not t.redraw_due()
        t.add_player(Player(name="Late", id="late"))
        if t.resting():
            t.remove_player(rng.choice(t.resting()).id)
        t.update_courts([Court(name=f"N{n}") for n in range(rng.randrange(1, 6))] or [Court(name="N")])
        if not team_mode:
            t.update_settings(PozoSettingsPatch(shuffle_every=rng.randrange(0, 4)))
        assert not t.redraw_due()


def test_the_table_of_a_first_round_shows_the_courts_played_on() -> None:
    t = _event(13, 3)
    assert {row["position"] for row in t.leaderboard()} == {None}
    t.generate_next_round()
    resting = {p.id for p in t.resting()}
    for row in t.leaderboard():
        if row["player_id"] in resting:
            assert row["position"] is None and row["court"] is None
        else:
            match = t.rounds[0][row["position"] - 1]
            assert row["player_id"] in [p.id for p in match.team1 + match.team2]
            assert row["court"] == f"C{row['position']}"
    assert {row["position"] for row in t.leaderboard(current_courts=False)} == {None}
    _play(t)
    # Complete: the court the result leads to, under the name the next draw gives it.
    t.update_courts([Court(name="Top"), Court(name="Middle"), Court(name="Low")])
    names = {1: "Top", 2: "Middle", 3: "Low", None: None}
    assert all(row["court"] == names[row["position"]] for row in t.leaderboard())


# ── Courts and result of the play-offs ──────────────────────────────────────


def _record_all(t: PozoTournament) -> None:
    while t.phase == PozoPhase.PLAYOFFS:
        match = t.pending_playoff_matches()[-1]
        t.record_playoff_result(match.id, (6, 4))


@pytest.mark.parametrize("third_place", [False, True])
def test_the_final_is_on_the_top_court(third_place: bool) -> None:
    t = _event()
    _rounds(t, 2)
    t.end_rounds()
    _start(t, 2, third_place=third_place)
    for semi in t.pending_playoff_matches():
        t.record_playoff_result(semi.id, (6, 4))
    courts = {m.round_label: m.court.name for m in t.pending_playoff_matches()}
    assert courts == ({"Final": "C1", "3rd Place": "C2"} if third_place else {"Final": "C1"})


@pytest.mark.parametrize(
    ("courts", "third_place", "places"),
    [
        (1, False, [1, 2]),
        (2, False, [1, 2, 3, 3]),
        (2, True, [1, 2, 3, 4]),
        (4, False, [1, 2, 3, 3, 5, 5, 5, 5]),
    ],
)
def test_the_result_lists_the_play_offs_first_then_the_ladder(
    courts: int, third_place: bool, places: list[int]
) -> None:
    t = _event(20, 4)
    _rounds(t, 3)
    t.end_rounds()
    _start(t, courts, third_place=third_place)
    assert t.final_places() == []  # Nothing is decided yet.
    _record_all(t)
    lines = t.final_places()
    head, tail = lines[: len(places)], lines[len(places) :]
    assert [line.place for line in head] == places
    assert head[0].player_ids == [p.id for p in t.champion()]
    # Below the play-offs the ladder table goes on, one line per shared court.
    assert [line.place for line in tail] == list(range(len(places) + 1, len(places) + 1 + len(tail)))
    ladder = [row["player_id"] for row in t.leaderboard()]
    listed = [pid for line in tail for pid in line.player_ids]
    assert listed == [pid for pid in ladder if pid in listed]
    assert sorted(pid for line in lines for pid in line.player_ids) == sorted(ladder)


def test_without_play_offs_the_result_is_the_ladder_table_and_partners_share() -> None:
    t = _event(13, 3)
    _rounds(t, 3)
    leaver = t.resting()[0].id
    t.remove_player(leaver)
    assert t.final_places() == []
    t.finish_without_playoffs()
    lines = t.final_places()
    rank = {row["player_id"]: row["rank"] for row in t.leaderboard()}
    assert lines[0].place == 1
    assert len(lines[0].player_ids) == 2
    assert [p.id for p in t.champion()] == lines[0].player_ids
    for line in lines:
        assert {rank[pid] for pid in line.player_ids} == {line.place}
    assert leaver not in [pid for line in lines for pid in line.player_ids]


def test_a_walkover_in_the_play_offs_counts_for_the_result() -> None:
    t = _fixed_teams(6, 3)
    _rounds(t, 2)
    t.end_rounds()
    (top,), _, _, (bottom,) = _start(t, 2)
    t.withdraw(f"{top}a")
    _record_all(t)
    places = {line.player_ids[0]: line.place for line in t.final_places()}
    assert places[top] > places[bottom]


Placed = list[tuple[int, frozenset[str]]]


def _play_off(t: PozoTournament, teams: list[frozenset[str]], lower_wins: bool) -> dict[str, list]:
    """Play every match, the better or the lower seed winning.  ``label -> [(winner, loser)]``."""
    seeds = {team: n for n, team in enumerate(teams)}
    results: dict[str, list] = {}
    while t.phase == PozoPhase.PLAYOFFS:
        assert t.final_places() == []  # Not even with the final played and the 3rd place open.
        # The final first, so that the 3rd-place match is the last one to decide.
        match = t.pending_playoff_matches()[0]
        sides = [frozenset(p.id for p in team) for team in (match.team1, match.team2)]
        lower, better = sorted(sides, key=lambda side: -seeds[side])
        winner, loser = (lower, better) if lower_wins else (better, lower)
        t.record_playoff_result(match.id, (6, 4) if winner == sides[0] else (4, 6))
        results.setdefault(match.round_label, []).append((winner, loser))
    return results


def _expected_places(results: dict[str, list]) -> Placed:
    ((champion, second),) = results["Final"]
    placed = [(1, champion), (2, second)]
    if "3rd Place" in results:
        ((third, fourth),) = results["3rd Place"]
        placed += [(3, third), (4, fourth)]
    else:
        placed += [(3, loser) for _, loser in results.get("Semi-Final", [])]
    placed += [(5, loser) for _, loser in results.get("Quarter-Final", [])]
    return placed


def _placed(t: PozoTournament, count: int) -> Placed:
    lines = t.final_places()[:count]
    assert [line.place for line in lines] == sorted(line.place for line in lines)
    return [(line.place, frozenset(line.player_ids)) for line in lines]


def _by_place(placed: Placed) -> list[tuple[int, list[str]]]:
    return sorted((place, sorted(team)) for place, team in placed)


@pytest.mark.parametrize("lower_wins", [False, True])
@pytest.mark.parametrize(("courts", "third_place"), [(1, False), (2, False), (2, True), (4, False), (4, True)])
def test_every_play_off_place_goes_to_the_right_team(courts: int, third_place: bool, lower_wins: bool) -> None:
    t = _event(20, 4)
    _rounds(t, 3)
    t.end_rounds()
    teams = _start(t, courts, third_place=third_place)
    results = _play_off(t, teams, lower_wins)
    assert ("3rd Place" in results) == third_place
    expected = _expected_places(results)
    assert len(expected) == len(teams) == 2 * courts
    assert _by_place(_placed(t, len(teams))) == _by_place(expected)


def test_one_court_has_no_third_place_match() -> None:
    t = _event()
    _rounds(t, 2)
    t.end_rounds()
    with pytest.raises(ValueError, match="3rd-place"):
        _start(t, 1, third_place=True)


@pytest.mark.parametrize("lower_wins", [False, True])
@pytest.mark.parametrize("third_place", [False, True])
def test_places_of_a_bracket_with_byes(third_place: bool, lower_wins: bool) -> None:
    t = _fixed_teams(6, 3)
    _rounds(t, 2)
    t.end_rounds()
    ids = [row["player_id"] for row in t.leaderboard()]
    t.start_planned_playoffs(t.plan_playoffs(ids, third_place=third_place))
    teams = [frozenset(p.id for p in team) for team in t.playoff_bracket.original_teams]
    results = _play_off(t, teams, lower_wins)
    assert _by_place(_placed(t, 6)) == _by_place(_expected_places(results))


@pytest.mark.parametrize(
    ("leaver", "place"),
    [
        ("finalist", 2),  # Out after both semi-finals: the final is a walkover.
        ("semi-finalist", 4),  # Out before the semi-final: also gives the 3rd-place match away.
        ("third-place team", 4),
    ],
)
def test_a_withdrawal_in_the_play_offs_keeps_the_order(leaver: str, place: int) -> None:
    t = _fixed_teams(8, 4)
    _rounds(t, 2)
    t.end_rounds()
    teams = [next(iter(team)) for team in _start(t, 2, third_place=True)]
    first, second = t.pending_playoff_matches()
    if leaver == "semi-finalist":
        gone = first.team1[0].id
        t.withdraw(f"{gone}a")
        t.record_playoff_result(second.id, (6, 4))
    else:
        for semi in (first, second):
            t.record_playoff_result(semi.id, (6, 4))
        gone = first.team1[0].id if leaver == "finalist" else first.team2[0].id
        t.withdraw(f"{gone}a")
    while t.phase == PozoPhase.PLAYOFFS:
        match = t.pending_playoff_matches()[0]
        t.record_playoff_result(match.id, (6, 4))
    places = {line.player_ids[0]: line.place for line in t.final_places() if line.player_ids[0] in teams}
    assert places[gone] == place
    assert sorted(places.values()) == [1, 2, 3, 4]
    bracket = t.playoff_bracket
    final = next(m for m in bracket.matches if m.round_label == "Final")
    assert places[final.winner_team[0].id] == 1
    assert places[final.loser_team[0].id] == 2
    assert places[bracket.third_place_match.winner_team[0].id] == 3


@pytest.mark.parametrize(
    "options", [{"double_elimination": True}, {"espejo": True}, {"espejo_split": True}, {"num_winners": 2}]
)
def test_only_a_single_knockout_with_one_winner_is_accepted(options: dict) -> None:
    t = _event()
    _rounds(t, 2)
    t.end_rounds()
    with pytest.raises(ValueError, match="single knockout"):
        _start(t, 2, **options)
    assert t.playoff_bracket is None


# ── Start of round 1 ────────────────────────────────────────────────────────


def test_an_event_saved_before_first_draw_existed_is_random() -> None:
    t = _event()
    del t.__dict__["first_draw"]
    again = _reload(t)
    assert again.first_round == "random"
    assert len(again.generate_next_round()) == 3


def test_undo_and_draw_keep_the_starting_pairs() -> None:
    t = _reload(_event(starting_pairs=[["p00", "p07"]], first_round="rating", ratings={"p00": 1500.0}))
    t.generate_next_round()
    before = _courts(t)
    t.undo_round()
    t.generate_next_round()
    assert _courts(t) == before
    assert any({"p00", "p07"} == set(team) for court in before for team in court)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"starting_pairs": [["p00"]]}, "needs two players"),
        ({"starting_pairs": [["p00", "p01"], ["p01", "p02"]]}, "only one starting pair"),
        ({"starting_pairs": [["p00", "p00"]]}, "only one starting pair"),
        ({"starting_pairs": [["p00", "nobody"]]}, "not in the event"),
        ({"starting_pairs": [["p00", "p01"]], "team_mode": True}, "individual entry"),
    ],
)
def test_wrong_starting_pairs_are_refused(options: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _event(**options)
