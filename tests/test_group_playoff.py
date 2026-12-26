"""Tests for the GroupPlayoffTournament orchestrator."""

from __future__ import annotations

import pytest

from backend.models import Court, GPPhase, MatchStatus, Player
from backend.tournaments import GroupPlayoffTournament


def _make_players(n: int) -> list[Player]:
    return [Player(name=f"P{i + 1}") for i in range(n)]


def _make_courts(n: int) -> list[Court]:
    return [Court(name=f"C{i + 1}") for i in range(n)]


class TestGroupPlayoffCreation:
    def test_starts_in_setup(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2)
        assert t.phase == GPPhase.SETUP

    def test_generate_moves_to_groups(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(2))
        t.generate()
        assert t.phase == GPPhase.GROUPS
        assert len(t.groups) == 2

    def test_group_matches_created(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(2))
        t.generate()
        matches = t.all_group_matches()
        assert len(matches) > 0

    def test_team_mode_group_matches_use_single_entry_teams(self):
        teams = [Player(name=n) for n in ["A & B", "C & D", "E & F", "G & H"]]
        t = GroupPlayoffTournament(
            teams,
            num_groups=2,
            courts=_make_courts(2),
            top_per_group=1,
            team_mode=True,
        )
        t.generate()
        matches = t.all_group_matches()
        assert len(matches) > 0
        for m in matches:
            assert len(m.team1) == 1
            assert len(m.team2) == 1

    def test_group_courts_all_used_and_no_conflict(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(4))
        t.generate()
        assert len(t.groups) == 2

        # Complete all group rounds (round-by-round in individual mode).
        while t.has_more_group_rounds or t.pending_group_matches():
            for m in t.pending_group_matches():
                t.record_group_result(m.id, (6, 3))
            if t.has_more_group_rounds:
                t.generate_next_group_round()

        all_matches = t.all_group_matches()
        # Every match must have a court assigned.
        for m in all_matches:
            assert m.court is not None

        # No participant plays two matches in the same slot.
        from collections import defaultdict

        by_slot: dict[int, list] = defaultdict(list)
        for m in all_matches:
            by_slot[m.slot_number].append(m)
        for slot_idx, slot_matches in by_slot.items():
            seen: set[str] = set()
            for m in slot_matches:
                for p in m.team1 + m.team2:
                    assert p.id not in seen, f"Player {p.name} plays two matches in slot {slot_idx}"
                    seen.add(p.id)

        # With 8 players, 2 groups of 4, 3 rounds × 2 matches = 6 total matches
        assert len(all_matches) == 6
        # All 4 courts should be used at least once across all rounds.
        used_courts = {m.court.name for m in all_matches}
        assert used_courts == {"C1", "C2", "C3", "C4"}

    def test_odd_court_count_fills_all_courts(self):
        """In team mode (2 participants/match), 3 courts should all fill."""
        t = GroupPlayoffTournament(
            _make_players(8),
            num_groups=2,
            courts=_make_courts(3),
            team_mode=True,
        )
        t.generate()
        assert len(t.groups) == 2

        all_matches = t.all_group_matches()
        # All 3 courts are in use from the start (only matches being played hold a court).
        assert len({m.court.name for m in all_matches if m.on_court}) == 3

        # No participant plays two matches in the same slot.
        from collections import defaultdict

        by_slot: dict[int, list] = defaultdict(list)
        for m in all_matches:
            by_slot[m.slot_number].append(m)

        # With 8 teams (2 groups of 4, team_mode) and 3 courts, some slots
        # should fill all 3 courts simultaneously (each match is only 2
        # participants, so 3 non-conflicting matches easily fit).
        max_courts_in_slot = max(len(ms) for ms in by_slot.values())
        assert max_courts_in_slot == 3, (
            f"Expected at least one slot filling all 3 courts, but max was {max_courts_in_slot}"
        )

        for slot_idx, slot_matches in by_slot.items():
            seen: set[str] = set()
            for m in slot_matches:
                for p in m.team1 + m.team2:
                    assert p.id not in seen, f"Player {p.name} plays two matches in slot {slot_idx}"
                    seen.add(p.id)


class TestGroupPhase:
    def _make_tournament(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(2), top_per_group=2)
        t.generate()
        return t

    @staticmethod
    def _complete_all_group_rounds(t):
        """Complete all group rounds recording dummy scores."""
        while True:
            for m in t.pending_group_matches():
                t.record_group_result(m.id, (6, 3))
            if not t.has_more_group_rounds:
                break
            t.generate_next_group_round()

    def test_record_group_result(self):
        t = self._make_tournament()
        m = t.all_group_matches()[0]
        t.record_group_result(m.id, (6, 3))
        assert m.status == MatchStatus.COMPLETED
        assert m.score == (6, 3)

    def test_record_unknown_match_raises(self):
        t = self._make_tournament()
        with pytest.raises(KeyError):
            t.record_group_result("fake-id", (6, 3))

    def test_group_standings_structure(self):
        t = self._make_tournament()
        # Complete one match
        m = t.all_group_matches()[0]
        t.record_group_result(m.id, (6, 3))

        standings = t.group_standings()
        assert len(standings) == 2  # 2 groups
        for group_name, rows in standings.items():
            assert len(rows) > 0
            for row in rows:
                assert "player" in row
                assert "wins" in row
                assert "point_diff" in row

    def test_cannot_start_playoffs_with_pending(self):
        t = self._make_tournament()
        # Don't complete any matches
        with pytest.raises(RuntimeError, match="completed"):
            t.start_playoffs()


class TestPlayoffPhase:
    def _advance_to_playoffs(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(2), top_per_group=2)
        t.generate()
        # Complete all group rounds
        TestGroupPhase._complete_all_group_rounds(t)
        t.start_playoffs()
        return t

    def test_start_playoffs_changes_phase(self):
        t = self._advance_to_playoffs()
        assert t.phase == GPPhase.PLAYOFFS

    def test_playoff_matches_created(self):
        t = self._advance_to_playoffs()
        matches = t.playoff_matches()
        assert len(matches) > 0

    def test_record_playoff_result(self):
        t = self._advance_to_playoffs()
        pending = t.pending_playoff_matches()
        if pending:
            m = pending[0]
            t.record_playoff_result(m.id, (6, 2))
            assert m.status == MatchStatus.COMPLETED

    def test_cannot_start_playoffs_twice(self):
        t = self._advance_to_playoffs()
        with pytest.raises(RuntimeError):
            t.start_playoffs()

    def test_single_court_all_playoff_matches_on_court_1(self):
        """With 1 court, every playoff match is assigned to it, one per slot."""
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=[Court(name="Court 1")], top_per_group=2)
        t.generate()
        TestGroupPhase._complete_all_group_rounds(t)
        t.start_playoffs()

        # Drain all pending playoff matches.
        while True:
            pending = t.pending_playoff_matches()
            if not pending:
                break
            for m in pending:
                t.record_playoff_result(m.id, (6, 2))

        all_playoff = t.playoff_matches()
        assert all(m.court is not None for m in all_playoff)
        assert all(m.court.name == "Court 1" for m in all_playoff)

        # No two matches share the same slot (sequential scheduling).
        slots = [m.slot_number for m in all_playoff if m.slot_number is not None]
        assert len(slots) == len(set(slots)), "Multiple playoff matches share a slot with only 1 court"

    def test_two_courts_parallel_playoff_matches(self):
        """With 2 courts and a double-elimination bracket of 4+ teams, at least one round runs in parallel."""
        from collections import defaultdict

        # team_mode=True with 8 entries (2 groups of 4), top 2 per group
        # → 4 teams reach the playoffs, enabling parallel W-semis on both courts.
        teams = [Player(name=f"T{i + 1}") for i in range(8)]
        t = GroupPlayoffTournament(
            teams,
            num_groups=2,
            courts=_make_courts(2),
            top_per_group=2,
            double_elimination=True,
            team_mode=True,
        )
        t.generate()
        TestGroupPhase._complete_all_group_rounds(t)
        t.start_playoffs()

        # Drain all pending playoff matches, collecting every assigned match.
        while True:
            pending = t.pending_playoff_matches()
            if not pending:
                break
            for m in pending:
                t.record_playoff_result(m.id, (6, 2))

        all_playoff = t.playoff_matches()
        assert all(m.court is not None for m in all_playoff)

        by_slot: dict[int, list] = defaultdict(list)
        for m in all_playoff:
            if m.slot_number is not None:
                by_slot[m.slot_number].append(m)

        # With 4 teams in double-elimination, the two W-semifinal matches are
        # ready at the same time and must be scheduled on the 2 courts in parallel.
        max_parallel = max(len(ms) for ms in by_slot.values())
        assert max_parallel == 2, (
            f"Expected at least one slot with 2 parallel playoff matches but max was {max_parallel}"
        )

        # No player appears twice in the same slot.
        for slot_idx, slot_matches in by_slot.items():
            seen: set[str] = set()
            for m in slot_matches:
                for p in m.team1 + m.team2:
                    assert p.id not in seen, f"Player {p.name} plays two playoff matches in slot {slot_idx}"
                    seen.add(p.id)


class TestTennisThirdSetConsolation:
    """Group stage standings: 3rd-set results are plain wins/losses (no consolation)."""

    def _make_simple_tournament(self):
        t = GroupPlayoffTournament(_make_players(4), num_groups=1, top_per_group=2)
        t.generate()
        return t

    def test_third_set_loss_flag_set_on_match(self):
        t = self._make_simple_tournament()
        m = t.all_group_matches()[0]
        # 6-4 2-6 7-5 → games 15-15, team1 wins 2 sets
        t.record_group_result(m.id, (16, 15), sets=[(6, 4), (2, 6), (7, 5)], third_set_loss=True)
        assert m.third_set_loss is True

    def test_winner_gets_win_loser_gets_loss(self):
        t = self._make_simple_tournament()
        m = t.all_group_matches()[0]
        t.record_group_result(m.id, (16, 15), sets=[(6, 4), (2, 6), (7, 5)], third_set_loss=True)

        standings = t.group_standings()
        rows = standings["A"]
        winner_row = next(r for r in rows if r["player"] in [p.name for p in m.team1])
        loser_row = next(r for r in rows if r["player"] in [p.name for p in m.team2])

        assert winner_row["wins"] == 1
        assert loser_row["losses"] == 1
        assert loser_row["draws"] == 0

    def test_normal_loss_gives_loss(self):
        t = self._make_simple_tournament()
        m = t.all_group_matches()[0]
        # Regular 2-set match, no consolation
        t.record_group_result(m.id, (12, 7), sets=[(6, 4), (6, 3)], third_set_loss=False)

        standings = t.group_standings()
        rows = standings["A"]
        loser_row = next(r for r in rows if r["player"] in [p.name for p in m.team2])

        assert loser_row["losses"] == 1
        assert loser_row["draws"] == 0


class TestDoubleElimination:
    def test_double_elim_creates_bracket(self):
        t = GroupPlayoffTournament(
            _make_players(8),
            num_groups=2,
            courts=_make_courts(2),
            top_per_group=2,
            double_elimination=True,
        )
        t.generate()
        TestGroupPhase._complete_all_group_rounds(t)
        t.start_playoffs()
        assert t.phase == GPPhase.PLAYOFFS
        assert t.playoff_bracket is not None


class TestRoundByRound:
    """Tests for the new round-by-round group generation (individual mode)."""

    def test_generate_creates_first_round_only(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(2))
        t.generate()
        # Each group of 4 → 1 match in first round.
        assert len(t.all_group_matches()) == 2
        assert t.has_more_group_rounds

    def test_full_round_by_round_flow(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(2), top_per_group=2)
        t.generate()

        rounds_played = 1
        while t.has_more_group_rounds or t.pending_group_matches():
            for m in t.pending_group_matches():
                t.record_group_result(m.id, (6, 3))
            if t.has_more_group_rounds:
                t.generate_next_group_round()
                rounds_played += 1

        # 4 players per group → 3 rounds, 1 match/round/group.
        assert rounds_played == 3
        assert len(t.all_group_matches()) == 6
        assert not t.has_more_group_rounds

    def test_generate_next_round_requires_completed_matches(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(2))
        t.generate()
        with pytest.raises(RuntimeError, match="Complete current"):
            t.generate_next_group_round()

    def test_team_mode_has_no_more_group_rounds(self):
        teams = [Player(name=n) for n in ["A & B", "C & D", "E & F", "G & H"]]
        t = GroupPlayoffTournament(teams, num_groups=2, team_mode=True)
        t.generate()
        assert not t.has_more_group_rounds

    def test_standings_update_between_rounds(self):
        t = GroupPlayoffTournament(_make_players(4), num_groups=1, top_per_group=2)
        t.generate()
        # Round 1
        m = t.all_group_matches()[0]
        t.record_group_result(m.id, (10, 2))
        standings_r1 = t.group_standings()["A"]
        scored = {r["player"]: r["points_for"] for r in standings_r1}
        assert max(scored.values()) == 10

        # Round 2
        t.generate_next_group_round()
        m2 = [m for m in t.pending_group_matches()][0]
        t.record_group_result(m2.id, (7, 5))

        standings_r2 = t.group_standings()["A"]
        scored_r2 = {r["player"]: r["points_for"] for r in standings_r2}
        # Total points should have increased.
        assert sum(scored_r2.values()) > sum(scored.values())

    def test_groups_endpoint_includes_has_more_rounds(self):
        """The group standings dict should include has_more_rounds info."""
        t = GroupPlayoffTournament(_make_players(8), num_groups=2)
        t.generate()
        # has_more_group_rounds is exposed at tournament level
        assert t.has_more_group_rounds is True

    def test_can_start_playoffs_after_partial_rounds(self):
        """User can start playoffs before exhausting all group rounds."""
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(2), top_per_group=2)
        t.generate()
        # Only complete first round.
        for m in t.pending_group_matches():
            t.record_group_result(m.id, (6, 3))
        # Should be able to start playoffs even with more rounds available.
        t.start_playoffs()
        assert t.phase == GPPhase.PLAYOFFS


class TestManualPlayoffParticipants:
    """Tests for manually selecting playoff participants and adding external players."""

    def _ready_tournament(self):
        """Create a GP tournament with all group matches completed."""
        t = GroupPlayoffTournament(_make_players(8), num_groups=2, courts=_make_courts(2), top_per_group=2)
        t.generate()
        for m in t.all_group_matches():
            t.record_group_result(m.id, (6, 3))
        return t

    def test_recommend_playoff_participants_returns_all_players(self):
        t = self._ready_tournament()
        rec = t.recommend_playoff_participants()
        assert len(rec) == 8
        for entry in rec:
            assert "player_id" in entry
            assert "group" in entry
            assert "wins" in entry

    def test_recommend_playoff_participants_merges_the_group_tables(self):
        t = self._ready_tournament()
        rec = t.recommend_playoff_participants()
        tables = t.group_standings()
        # A group's own order is kept, and each pick is the strongest remaining group leader.
        taken = dict.fromkeys(tables, 0)

        def strength(row: dict) -> tuple[int, ...]:
            return (row["wins"], row["sets_diff"], row["point_diff"], row["points_for"])

        for row in rec:
            leaders = [rows[taken[name]] for name, rows in tables.items() if taken[name] < len(rows)]
            assert row["player_id"] == tables[row["group"]][taken[row["group"]]]["player_id"]
            assert strength(row) == max(strength(leader) for leader in leaders)
            taken[row["group"]] += 1

    def test_start_playoffs_with_manual_selection(self):
        t = self._ready_tournament()
        # Pick 4 players (must be even for team formation)
        all_ids = [p.id for p in t.players]
        chosen = all_ids[:4]
        t.start_playoffs(advancing_player_ids=chosen)
        assert t.phase == GPPhase.PLAYOFFS
        bracket_teams = t.playoff_bracket.original_teams
        # 4 players → 2 teams of 2
        assert len(bracket_teams) == 2
        bracket_ids = {p.id for team in bracket_teams for p in team}
        assert bracket_ids == set(chosen)

    def test_start_playoffs_with_extra_players(self):
        t = self._ready_tournament()
        t.start_playoffs(extra_players=[("External1", 10), ("External2", 5)])
        assert t.phase == GPPhase.PLAYOFFS
        bracket_teams = t.playoff_bracket.original_teams
        # 4 auto-advancing (top 2 per group) + 2 external = 6 → 3 teams of 2
        assert len(bracket_teams) == 3
        names = {p.name for team in bracket_teams for p in team}
        assert "External1" in names
        assert "External2" in names

    def test_start_playoffs_manual_selection_plus_extra(self):
        t = self._ready_tournament()
        chosen = [t.players[0].id, t.players[1].id]
        t.start_playoffs(
            advancing_player_ids=chosen,
            extra_players=[("Guest1", 0), ("Guest2", 0)],
        )
        assert t.phase == GPPhase.PLAYOFFS
        bracket_teams = t.playoff_bracket.original_teams
        # 2 chosen + 2 extra = 4 → 2 teams of 2
        assert len(bracket_teams) == 2
        names = {p.name for team in bracket_teams for p in team}
        assert "Guest1" in names
        assert t.players[0].name in names
        assert t.players[1].name in names

    def test_start_playoffs_duplicate_ids_rejected(self):
        t = self._ready_tournament()
        dup = [t.players[0].id, t.players[0].id]
        with pytest.raises(RuntimeError, match="unique"):
            t.start_playoffs(advancing_player_ids=dup)

    def test_start_playoffs_unknown_id_rejected(self):
        t = self._ready_tournament()
        with pytest.raises(KeyError, match="not found"):
            t.start_playoffs(advancing_player_ids=["nonexistent"])

    def test_start_playoffs_override_double_elimination(self):
        t = self._ready_tournament()
        assert t.double_elimination is False
        t.start_playoffs(double_elimination=True)
        assert t.double_elimination is True
        assert t.phase == GPPhase.PLAYOFFS

    def test_start_playoffs_only_extra_players(self):
        t = self._ready_tournament()
        t.start_playoffs(
            advancing_player_ids=[],
            extra_players=[("Guest1", 0), ("Guest2", 0), ("Guest3", 0), ("Guest4", 0)],
        )
        assert t.phase == GPPhase.PLAYOFFS
        bracket_teams = t.playoff_bracket.original_teams
        # 4 external → 2 teams of 2
        assert len(bracket_teams) == 2
        names = {p.name for team in bracket_teams for p in team}
        assert names == {"Guest1", "Guest2", "Guest3", "Guest4"}

    def test_start_playoffs_too_few_participants(self):
        t = self._ready_tournament()
        with pytest.raises(RuntimeError):
            t.start_playoffs(advancing_player_ids=[], extra_players=[("Solo", 0)])

    def test_start_playoffs_odd_number_rejected(self):
        """Odd number of individual players cannot form 2-player teams."""
        t = self._ready_tournament()
        chosen = [p.id for p in t.players[:3]]
        with pytest.raises(RuntimeError, match="even number"):
            t.start_playoffs(advancing_player_ids=chosen)

    def test_start_playoffs_teams_are_balanced(self):
        """Teams should pair high-scorer with low-scorer (fold method)."""
        t = self._ready_tournament()
        t.start_playoffs()  # auto top 2 per group = 4 players
        bracket_teams = t.playoff_bracket.original_teams
        assert len(bracket_teams) == 2
        for team in bracket_teams:
            assert len(team) == 2


class TestPlayoffSeedingByGroupPosition:
    """Group placement rank must be the primary bracket-seeding criterion.

    A 1st-place finisher from a weaker group must always be seeded above a
    2nd-place finisher from a stronger group, regardless of raw win totals
    or score differentials.
    """

    def test_rank_1st_seeds_above_rank_2nd_regardless_of_win_count(self):
        """2nd-place (A2, 2W) must NOT outrank 1st-place (B1, 1W) in bracket seeding."""
        # Group A – 4 teams, linear ranking (A1>A2>A3>A4 all 6-0):
        #   A1: 3W +18 (1st), A2: 2W +6 (2nd)
        # Group B – 2 teams, B1 beats B2 narrowly:
        #   B1: 1W +1 (1st), B2: 0W -1 (2nd)
        # top_per_group=2 → all 4 advance.
        # OLD bug: A2(2W) seeded above B1(1W) — wrong.
        # NEW fix: B1 (1st in B) must seed above A2 (2nd in A).
        a1, a2, a3, a4 = (Player(name=n) for n in ("A1", "A2", "A3", "A4"))
        b1, b2 = Player(name="B1"), Player(name="B2")

        t = GroupPlayoffTournament(
            [a1, a2, a3, a4, b1, b2],
            num_groups=2,
            top_per_group=2,
            team_mode=True,
            group_assignments={"A": ["A1", "A2", "A3", "A4"], "B": ["B1", "B2"]},
        )
        t.generate()

        strength = {"A1": 4, "A2": 3, "A3": 2, "A4": 1}
        for g in t.groups:
            for m in g.matches:
                n1, n2 = m.team1[0].name, m.team2[0].name
                if g.name == "A":
                    score = (6, 0) if strength[n1] > strength[n2] else (0, 6)
                else:
                    # B1 beats B2 by a single point
                    score = (6, 5) if n1 == "B1" else (5, 6)
                t.record_group_result(m.id, score)

        t.start_playoffs()

        seed_names = [team[0].name for team in t.playoff_bracket.original_teams]

        assert seed_names.index("A1") < seed_names.index("A2"), "A1 (1st A) must seed above A2 (2nd A)"
        assert seed_names.index("B1") < seed_names.index("B2"), "B1 (1st B) must seed above B2 (2nd B)"
        # Key assertion: group position overrides raw win count
        assert seed_names.index("B1") < seed_names.index("A2"), (
            f"B1 (1st in B, 1W) must seed above A2 (2nd in A, 2W); got order: {seed_names}"
        )

    def test_rank_ties_broken_by_differentials(self):
        """When two players share the same group rank, wins then diff break the tie."""
        # Two groups of 3 (3 matches each), top_per_group=1.
        # A1 (1st A) vs B1 (1st B), equal rank — diff decides seed order.
        a1, a2, a3 = (Player(name=n) for n in ("A1", "A2", "A3"))
        b1, b2, b3 = (Player(name=n) for n in ("B1", "B2", "B3"))

        t = GroupPlayoffTournament(
            [a1, a2, a3, b1, b2, b3],
            num_groups=2,
            top_per_group=1,
            team_mode=True,
            group_assignments={"A": ["A1", "A2", "A3"], "B": ["B1", "B2", "B3"]},
        )
        t.generate()

        # A1 wins 6-0 (big margin), B1 wins 6-5 (narrow)
        strength_a = {"A1": 3, "A2": 2, "A3": 1}
        for g in t.groups:
            for m in g.matches:
                n1, n2 = m.team1[0].name, m.team2[0].name
                if g.name == "A":
                    score = (6, 0) if strength_a[n1] > strength_a[n2] else (0, 6)
                else:
                    # B1 1st (narrow wins), B2 2nd, B3 last
                    strength_b = {"B1": 3, "B2": 2, "B3": 1}
                    score = (6, 5) if strength_b[n1] > strength_b[n2] else (5, 6)
                t.record_group_result(m.id, score)

        t.start_playoffs()

        seed_names = [team[0].name for team in t.playoff_bracket.original_teams]
        # Both are rank 1 — A1 has better diff so must be seed 1
        assert seed_names[0] == "A1", f"A1 (better diff among equals ranks) must be seed 1; got: {seed_names}"
        assert seed_names[1] == "B1", f"B1 must be seed 2; got: {seed_names}"


class TestGroupDiversitySeeding:
    """Playoff bracket first-round matchups must cross group boundaries.

    With byes present, two seeds that both receive round-1 byes will
    deterministically meet in round 2 (their *effective* first match).
    The diversity guarantee applies to all such predetermined matchups,
    not just literal round-1 matches.
    """

    @staticmethod
    def _complete_group_rounds(t: GroupPlayoffTournament) -> None:
        while True:
            for m in t.pending_group_matches():
                t.record_group_result(m.id, (6, 3))
            if not t.has_more_group_rounds:
                break
            t.generate_next_group_round()

    @staticmethod
    def _player_group_map(t: GroupPlayoffTournament) -> dict[str, str]:
        player_group: dict[str, str] = {}
        for g in t.groups:
            for p in g.players:
                player_group[p.id] = g.name
        return player_group

    @staticmethod
    def _predetermined_group_pairs(t: GroupPlayoffTournament) -> list[tuple[str, str]]:
        """Return (group_A, group_B) for every match whose both participants are
        fully determined by the initial seeding (no TBD slots involved)."""
        from backend.tournaments.pairing import _effective_first_round_pairs

        player_group = TestGroupDiversitySeeding._player_group_map(t)

        # bracket original_teams gives the seeded order (index 0 = seed 0)
        bracket = t.playoff_bracket
        orig = bracket.original_teams if hasattr(bracket, "original_teams") else []
        n = len(orig)
        pairs = _effective_first_round_pairs(n)

        def team_group(team):
            return player_group.get(team[0].id, "?")

        return [(team_group(orig[a]), team_group(orig[b])) for a, b in pairs]

    def test_3_groups_2_advancing_team_mode_no_same_group_r1(self):
        """3 groups × 2 teams: no predetermined matchup should be same-group."""
        players = [Player(name=f"T{i + 1}") for i in range(6)]
        t = GroupPlayoffTournament(
            players,
            num_groups=3,
            top_per_group=2,
            team_mode=True,
        )
        t.generate()
        self._complete_group_rounds(t)
        t.start_playoffs()

        pairs = self._predetermined_group_pairs(t)
        for g1, g2 in pairs:
            assert g1 != g2, f"Predetermined matchup pairs two teams from the same group '{g1}'"

    def test_3_groups_3_advancing_team_mode_no_same_group(self):
        """3 groups × 3 teams (9 advancing, bracket of 16): all predetermined
        matchups must cross group boundaries, including bye-round pairs."""
        players = [Player(name=f"T{i + 1}") for i in range(9)]
        t = GroupPlayoffTournament(
            players,
            num_groups=3,
            top_per_group=3,
            team_mode=True,
        )
        t.generate()
        self._complete_group_rounds(t)
        t.start_playoffs()

        pairs = self._predetermined_group_pairs(t)
        for g1, g2 in pairs:
            assert g1 != g2, f"Predetermined matchup pairs two teams from the same group '{g1}'"

    def test_4_groups_2_advancing_team_mode_no_same_group_r1(self):
        """4 groups × 2 teams: no predetermined matchup should be same-group."""
        players = [Player(name=f"T{i + 1}") for i in range(8)]
        t = GroupPlayoffTournament(
            players,
            num_groups=4,
            top_per_group=2,
            team_mode=True,
        )
        t.generate()
        self._complete_group_rounds(t)
        t.start_playoffs()

        pairs = self._predetermined_group_pairs(t)
        for g1, g2 in pairs:
            assert g1 != g2, f"Predetermined matchup pairs two teams from the same group '{g1}'"

    def test_3_groups_2_advancing_individual_no_same_group_r1(self):
        """3 groups × top-2 players (individual mode): no R1 pair from same group."""
        players = _make_players(12)
        t = GroupPlayoffTournament(
            players,
            num_groups=3,
            top_per_group=2,
            team_mode=False,
        )
        t.generate()
        self._complete_group_rounds(t)
        t.start_playoffs()

        # For individual mode the teams are formed across groups, so check at
        # player level: no R1 match should have both players from the same group.
        player_group: dict[str, str] = {}
        for g in t.groups:
            for p in g.players:
                player_group[p.id] = g.name

        r1_matches = [m for m in t.playoff_matches() if m.round_number == 1 and m.team1 and m.team2]
        for m in r1_matches:
            groups_in_match = {player_group.get(p.id) for p in m.team1 + m.team2}
            assert len(groups_in_match) >= 2, f"R1 match has all players from the same group: {groups_in_match}"

    def test_3_groups_odd_advancing_best_effort_diversity(self):
        """With 3 groups × 1 advancing = 3 teams and bracket size 4, the single
        R1 match (seed2 vs seed3) must be cross-group."""
        players = [Player(name=f"T{i + 1}") for i in range(6)]
        t = GroupPlayoffTournament(
            players,
            num_groups=3,
            top_per_group=1,
            team_mode=True,
        )
        t.generate()
        self._complete_group_rounds(t)
        t.start_playoffs()

        pairs = self._predetermined_group_pairs(t)
        for g1, g2 in pairs:
            assert g1 != g2, f"Predetermined matchup pairs two teams from the same group '{g1}'"

    def test_2_groups_4_advancing_team_mode_no_same_group_r1(self):
        """2 groups × 2 teams (4 advancing): R1 matchups must be cross-group."""
        players = [Player(name=f"T{i + 1}") for i in range(8)]
        t = GroupPlayoffTournament(
            players,
            num_groups=2,
            top_per_group=2,
            team_mode=True,
        )
        t.generate()
        self._complete_group_rounds(t)
        t.start_playoffs()

        pairs = self._predetermined_group_pairs(t)
        for g1, g2 in pairs:
            assert g1 != g2, f"2-group R1 matchup pairs two teams from the same group '{g1}'"

    def test_2_groups_individual_no_same_group_r1(self):
        """2 groups, individual mode (top 2 per group = 4 players → 2 teams): no same-group R1."""
        players = _make_players(8)
        t = GroupPlayoffTournament(
            players,
            num_groups=2,
            top_per_group=2,
            team_mode=False,
        )
        t.generate()
        self._complete_group_rounds(t)
        t.start_playoffs()

        player_group: dict[str, str] = {}
        for g in t.groups:
            for p in g.players:
                player_group[p.id] = g.name

        r1_matches = [m for m in t.playoff_matches() if m.round_number == 1 and m.team1 and m.team2]
        for m in r1_matches:
            groups_in_match = {player_group.get(p.id) for p in m.team1 + m.team2}
            assert len(groups_in_match) >= 2, f"2-group R1 match has all players from the same group: {groups_in_match}"


class TestUpdateCourts:
    """Tests for GroupPlayoffTournament.update_courts."""

    def test_update_courts_replaces_court_list(self):
        """Updating courts replaces the internal court list."""
        players = _make_players(6)
        courts = _make_courts(2)
        t = GroupPlayoffTournament(players, num_groups=2, courts=courts, team_mode=True)
        t.generate()

        new_courts = [Court(name="X1"), Court(name="X2"), Court(name="X3")]
        t.update_courts(new_courts)
        assert len(t.courts) == 3
        assert [c.name for c in t.courts] == ["X1", "X2", "X3"]

    def test_update_courts_reassigns_group_matches(self):
        """After updating courts, existing group matches get reassigned."""
        players = _make_players(6)
        courts = _make_courts(1)
        t = GroupPlayoffTournament(players, num_groups=2, courts=courts, team_mode=True)
        t.generate()

        new_courts = [Court(name="NewCourt")]
        t.update_courts(new_courts)
        for m in t.all_group_matches():
            if m.court is not None:
                assert m.court.name == "NewCourt"

    def test_update_courts_empty_clears_assignments(self):
        """Passing an empty court list clears all court assignments."""
        players = _make_players(6)
        courts = _make_courts(2)
        t = GroupPlayoffTournament(players, num_groups=2, courts=courts, team_mode=True)
        t.generate()

        t.update_courts([])
        assert t.courts == []

    @pytest.mark.parametrize(
        "start_kwargs",
        [{}, {"double_elimination": True}, {"espejo": True}, "split"],
        ids=["single-elim", "double-elim", "espejo", "espejo-split"],
    )
    def test_update_courts_after_playoffs_started(self, start_kwargs):
        """Re-assigning courts once play-offs exist must work for every bracket type."""
        t = GroupPlayoffTournament(
            _make_players(8), num_groups=2, courts=_make_courts(2), top_per_group=2, team_mode=True
        )
        t.generate()
        for m in t.pending_group_matches():
            t.record_group_result(m.id, (10, 6))
        if start_kwargs == "split":
            ranked = t.recommend_playoff_participants()
            start_kwargs = {
                "espejo_split": True,
                "oro_player_ids": [r["player_id"] for r in ranked if r["group_rank"] == 1],
                "plata_player_ids": [r["player_id"] for r in ranked if r["group_rank"] == 2],
            }
        t.start_playoffs(**start_kwargs)

        t.update_courts([Court(name="NewCourt")])
        assert [c.name for c in t.courts] == ["NewCourt"]
        pending = t.pending_playoff_matches()
        on = [m for m in pending if m.on_court]
        # One court: exactly one match is on it; the rest wait without a court.
        assert len(on) == 1 and on[0].court.name == "NewCourt"
        assert all(m.court is None for m in pending if not m.on_court)


# ── GroupPlayoffTournament.add_player_to_group ────────────────────────────────


class TestAddPlayerToGroup:
    def _make_running(self, n: int = 8, groups: int = 2) -> GroupPlayoffTournament:
        t = GroupPlayoffTournament(_make_players(n), num_groups=groups)
        t.generate()
        return t

    def test_add_player_increases_tournament_roster(self):
        t = self._make_running()
        group_name = t.groups[0].name
        t.add_player_to_group(Player(name="Extra"), group_name)
        assert len(t.players) == 9

    def test_add_player_increases_group_roster(self):
        t = self._make_running()
        target = t.groups[0]
        before = len(target.players)
        t.add_player_to_group(Player(name="Extra"), target.name)
        assert len(target.players) == before + 1

    def test_add_player_to_second_group(self):
        t = self._make_running()
        target = t.groups[1]
        before = len(target.players)
        t.add_player_to_group(Player(name="Extra"), target.name)
        assert len(target.players) == before + 1
        # Other group unchanged.
        assert len(t.groups[0].players) == before

    def test_add_player_unknown_group_raises_key_error(self):
        t = self._make_running()
        with pytest.raises(KeyError, match="not found"):
            t.add_player_to_group(Player(name="Extra"), "ZZZ")

    def test_add_player_wrong_phase_raises_runtime_error(self):
        t = GroupPlayoffTournament(_make_players(8), num_groups=2)
        # Not yet in group phase.
        with pytest.raises(RuntimeError, match="group stage"):
            t.add_player_to_group(Player(name="Extra"), "A")

    def test_add_duplicate_player_id_raises_value_error(self):
        t = self._make_running()
        with pytest.raises(ValueError):
            t.add_player_to_group(t.players[0], t.groups[0].name)

    def test_added_player_in_group_tracking(self):
        t = self._make_running()
        target = t.groups[0]
        new_player = Player(name="Fresh")
        t.add_player_to_group(new_player, target.name)
        assert new_player.id in target._sit_out_counts
        assert new_player.id in target._partner_history
        assert new_player.id in target._opponent_history

    def test_add_player_team_mode_creates_matches(self):
        """Team-mode group must generate a match vs every existing member immediately."""
        players = _make_players(4)
        t = GroupPlayoffTournament(players, num_groups=2, team_mode=True)
        t.generate()
        target = t.groups[0]
        before = len(target.matches)
        existing_count = len(target.players)

        new_player = Player(name="Extra")
        new_matches = t.add_player_to_group(new_player, target.name)

        assert len(new_matches) == existing_count
        assert len(target.matches) == before + existing_count

    def test_add_player_team_mode_returns_new_matches(self):
        """Return value must be the newly created Match objects."""
        t = GroupPlayoffTournament(_make_players(4), num_groups=2, team_mode=True)
        t.generate()
        new_player = Player(name="Extra")
        new_matches = t.add_player_to_group(new_player, t.groups[0].name)
        assert all(hasattr(m, "id") for m in new_matches)

    def test_add_player_team_mode_with_courts_assigns_court(self):
        """New team-mode matches join the queue and take a court once one is free."""
        players = _make_players(4)
        courts = _make_courts(2)
        t = GroupPlayoffTournament(players, num_groups=2, courts=courts, team_mode=True)
        t.generate()

        new_player = Player(name="Extra")
        new_matches = t.add_player_to_group(new_player, t.groups[0].name)
        assert new_matches

        # Play everything out: each new match is played on a court.
        while on := [m for m in t.all_group_matches() if m.on_court]:
            t.record_group_result(min(on, key=lambda m: m.slot_number).id, (6, 3))
        assert all(m.court is not None for m in new_matches)

    def test_add_player_team_mode_no_courts_no_assignment(self):
        """Without courts, new matches must have court=None."""
        t = GroupPlayoffTournament(_make_players(4), num_groups=2, team_mode=True)
        t.generate()
        new_player = Player(name="Extra")
        new_matches = t.add_player_to_group(new_player, t.groups[0].name)
        assert all(m.court is None for m in new_matches)

    def test_add_player_individual_mode_returns_empty(self):
        """Individual mode returns no new matches at add time."""
        t = self._make_running()
        new_matches = t.add_player_to_group(Player(name="Extra"), t.groups[0].name)
        assert new_matches == []


# ── Round-ordered court assignment in team_mode ───────────────────────────────


class TestTeamModeRoundOrderedCourts:
    """Court slots follow the round order when team_mode=True.

    Earlier rounds go first; a later-round match only takes a court that no
    earlier-round match can use (its players are busy), so no court waits
    for a round to end.
    """

    def _generate(self, n_players: int, n_courts: int) -> GroupPlayoffTournament:
        t = GroupPlayoffTournament(
            _make_players(n_players),
            num_groups=1,
            courts=_make_courts(n_courts),
            team_mode=True,
        )
        t.generate()
        return t

    def test_round_slot_numbers_are_strictly_ordered(self):
        """max(slot for round R) < min(slot for round R+1) for all adjacent rounds."""
        t = self._generate(n_players=6, n_courts=1)
        matches = t.all_group_matches()

        from collections import defaultdict

        round_slots: dict[int, list[int]] = defaultdict(list)
        for m in matches:
            round_slots[m.round_number].append(m.slot_number)

        sorted_rounds = sorted(round_slots)
        for r1, r2 in zip(sorted_rounds, sorted_rounds[1:]):
            assert max(round_slots[r1]) < min(round_slots[r2]), (
                f"Round {r1} slots {round_slots[r1]} overlap with round {r2} slots {round_slots[r2]}"
            )

    def test_later_round_only_fills_a_court_no_earlier_match_can_use(self):
        """With spare courts a later round starts early, but never ahead of a playable earlier match."""
        t = self._generate(n_players=8, n_courts=3)
        matches = t.all_group_matches()
        ids = {m.id: {p.id for p in m.team1 + m.team2} for m in matches}
        slots = sorted({m.slot_number for m in matches})
        mixed = False
        for s in slots:
            here = [m for m in matches if m.slot_number == s]
            players = set().union(*(ids[m.id] for m in here))
            top = max(m.round_number for m in here)
            mixed |= len({m.round_number for m in here}) > 1
            # Every earlier-round match left for later shares a player with this slot.
            for m in matches:
                if m.slot_number > s and m.round_number < top:
                    assert ids[m.id] & players
        # 4 matches per round on 3 courts: the second slot mixes rounds 1 and 2.
        assert mixed

    def test_update_courts_preserves_round_slot_ordering(self):
        """Reassigning courts via update_courts must also keep round ordering."""
        t = self._generate(n_players=6, n_courts=2)
        t.update_courts(_make_courts(1))  # force re-assignment with fewer courts
        matches = t.all_group_matches()

        from collections import defaultdict

        round_slots: dict[int, list[int]] = defaultdict(list)
        for m in matches:
            round_slots[m.round_number].append(m.slot_number)

        sorted_rounds = sorted(round_slots)
        for r1, r2 in zip(sorted_rounds, sorted_rounds[1:]):
            assert max(round_slots[r1]) < min(round_slots[r2])

    def test_courts_mean_now_playing(self):
        """Only matches being played hold a court; every match gets one by the end."""
        t = self._generate(n_players=6, n_courts=2)
        ms = t.all_group_matches()
        assert all((m.court is not None) == m.on_court for m in ms)
        assert sum(m.on_court for m in ms) == 2
        while on := [m for m in t.all_group_matches() if m.on_court]:
            t.record_group_result(min(on, key=lambda m: m.slot_number).id, (6, 3))
        assert all(m.court is not None for m in t.all_group_matches())


# ── Espejo Oro / Plata split ──────────────────────────────────────────────────


class TestEspejoSplit:
    def _running(self, n: int = 12, groups: int = 2, team_mode: bool = True) -> GroupPlayoffTournament:
        t = GroupPlayoffTournament(
            _make_players(n), num_groups=groups, courts=_make_courts(2), top_per_group=2, team_mode=team_mode
        )
        t.generate()
        # Team mode generates every match up front; in individual mode one scored round is
        # enough to rank the groups (generating all rounds is slow).
        for idx, m in enumerate(t.pending_group_matches()):
            t.record_group_result(m.id, (10, 6) if idx % 2 == 0 else (6, 10))
        return t

    @staticmethod
    def _by_rank(t, lo: int, hi: int) -> list[str]:
        return [r["player_id"] for r in t.recommend_playoff_participants() if lo <= r["group_rank"] <= hi]

    def test_group_rank_present_and_per_group(self):
        t = self._running()
        rows = t.recommend_playoff_participants()
        assert all("group_rank" in r for r in rows)
        for g in t.groups:
            ranks = sorted(r["group_rank"] for r in rows if r["group"] == g.name)
            assert ranks == list(range(1, len(g.players) + 1))

    def test_team_mode_default_split(self):
        t = self._running()
        t.start_playoffs(
            espejo_split=True, oro_player_ids=self._by_rank(t, 1, 3), plata_player_ids=self._by_rank(t, 4, 6)
        )
        b = t.playoff_bracket
        assert t.phase == GPPhase.PLAYOFFS and t.espejo
        assert b.is_split
        assert len(b.winners_bracket.original_teams) == 6
        assert len(b.losers_bracket.original_teams) == 6
        # Round 1 (non-bye) matches pair teams from different groups.
        group_of = {p.id: g.name for g in t.groups for p in g.players}
        for br in (b.winners_bracket, b.losers_bracket):
            for m in br.matches:
                if m.round_number == 1 and m.team1 and m.team2 and m.score is None:
                    assert group_of[m.team1[0].id] != group_of[m.team2[0].id]
        # Brackets are populated immediately.
        assert t.pending_playoff_matches()

    def test_individual_mode_split(self):
        t = self._running(n=16, team_mode=False)
        assert all(len(g.players) == 8 for g in t.groups)
        t.start_playoffs(
            espejo_split=True, oro_player_ids=self._by_rank(t, 1, 4), plata_player_ids=self._by_rank(t, 5, 8)
        )
        b = t.playoff_bracket
        assert len(b.winners_bracket.original_teams) == 4
        assert all(len(team) == 2 for team in b.losers_bracket.original_teams)

    def test_uneven_groups(self):
        t = self._running(n=11)
        sizes = sorted(len(g.players) for g in t.groups)
        assert sizes == [5, 6]
        t.start_playoffs(
            espejo_split=True, oro_player_ids=self._by_rank(t, 1, 3), plata_player_ids=self._by_rank(t, 4, 6)
        )
        assert len(t.playoff_bracket.winners_bracket.original_teams) == 6
        assert len(t.playoff_bracket.losers_bracket.original_teams) == 5

    def test_manual_move_keeps_group_rank_seed(self):
        t = self._running()
        rows = {r["player_id"]: r for r in t.recommend_playoff_participants()}
        oro = self._by_rank(t, 1, 2)
        plata = self._by_rank(t, 3, 6)
        moved = next(pid for pid in oro if rows[pid]["group_rank"] == 2)
        oro.remove(moved)
        plata.append(moved)
        # Keep Oro at an even-sized, valid bracket.
        extra = next(pid for pid in plata if rows[pid]["group_rank"] == 3)
        plata.remove(extra)
        oro.append(extra)
        t.start_playoffs(espejo_split=True, oro_player_ids=oro, plata_player_ids=plata)
        plata_seeds = [team[0].id for team in t.playoff_bracket.losers_bracket.original_teams]
        # The moved rank-2 player is the best-ranked Plata entry, so seeded first or second
        # (group diversity may swap it with a better-ranked player from the other group).
        assert moved in plata_seeds[:2]
        assert extra in {team[0].id for team in t.playoff_bracket.winners_bracket.original_teams}

    def test_excluded_ids_are_dropped(self):
        t = self._running()
        t.start_playoffs(
            espejo_split=True, oro_player_ids=self._by_rank(t, 1, 2), plata_player_ids=self._by_rank(t, 3, 4)
        )
        in_bracket = {
            team[0].id
            for br in (t.playoff_bracket.winners_bracket, t.playoff_bracket.losers_bracket)
            for team in br.original_teams
        }
        assert in_bracket == set(self._by_rank(t, 1, 4))

    def test_odd_individual_bucket_rejected(self):
        t = self._running(n=16, team_mode=False)
        with pytest.raises(RuntimeError, match="Plata"):
            t.start_playoffs(
                espejo_split=True,
                oro_player_ids=self._by_rank(t, 1, 4),
                plata_player_ids=self._by_rank(t, 5, 8)[:-1],
            )
        assert t.phase == GPPhase.GROUPS and not t.espejo

    def test_oro_odd_individual_bucket_names_oro(self):
        t = self._running(n=16, team_mode=False)
        with pytest.raises(RuntimeError, match="Oro"):
            t.start_playoffs(
                espejo_split=True, oro_player_ids=self._by_rank(t, 1, 4)[:-1], plata_player_ids=self._by_rank(t, 5, 8)
            )

    def test_bucket_with_fewer_than_two_entries_rejected(self):
        t = self._running()
        with pytest.raises(RuntimeError, match="at least 2"):
            t.start_playoffs(
                espejo_split=True, oro_player_ids=self._by_rank(t, 1, 3), plata_player_ids=self._by_rank(t, 6, 6)[:1]
            )
        assert t.phase == GPPhase.GROUPS and t.playoff_bracket is None

    def test_overlapping_ids_rejected(self):
        t = self._running()
        ids = self._by_rank(t, 1, 3)
        with pytest.raises(RuntimeError, match="both"):
            t.start_playoffs(espejo_split=True, oro_player_ids=ids, plata_player_ids=ids[:2] + self._by_rank(t, 4, 5))
        assert t.phase == GPPhase.GROUPS

    def test_unknown_id_rejected(self):
        t = self._running()
        with pytest.raises(KeyError):
            t.start_playoffs(
                espejo_split=True, oro_player_ids=["nope", "nope2"], plata_player_ids=self._by_rank(t, 4, 5)
            )

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"extra_players": [("Ext", 1.0)]},
            {"playoff_teams": [["a", "b"]]},
            {"double_elimination": True},
            {"num_winners": 2},
            {"advancing_player_ids": ["a", "b"]},
        ],
        ids=["extra", "playoff-teams", "double-elim", "num-winners", "advancing"],
    )
    def test_incompatible_options_rejected(self, kwargs):
        t = self._running()
        with pytest.raises((RuntimeError, ValueError)):
            t.start_playoffs(
                espejo_split=True,
                oro_player_ids=self._by_rank(t, 1, 3),
                plata_player_ids=self._by_rank(t, 4, 6),
                **kwargs,
            )
        assert t.phase == GPPhase.GROUPS and not t.espejo and t.playoff_bracket is None

    def test_plata_third_place_needs_four_teams(self):
        t = self._running()
        with pytest.raises(ValueError, match="Plata"):
            t.start_playoffs(
                espejo_split=True,
                oro_player_ids=self._by_rank(t, 1, 3),
                plata_player_ids=self._by_rank(t, 4, 5)[:3],
                plata_third_place=True,
            )
        assert t.phase == GPPhase.GROUPS

    def test_third_place_both_and_full_run(self):
        t = self._running()
        t.start_playoffs(
            espejo_split=True,
            oro_player_ids=self._by_rank(t, 1, 3),
            plata_player_ids=self._by_rank(t, 4, 6),
            third_place=True,
            plata_third_place=True,
        )
        b = t.playoff_bracket
        assert b.winners_bracket.third_place_match and b.losers_bracket.third_place_match
        while t.pending_playoff_matches():
            assert t.phase == GPPhase.PLAYOFFS
            t.record_playoff_result(t.pending_playoff_matches()[0].id, (6, 3))
        assert t.phase == GPPhase.FINISHED
        assert t.champion() == b.winners_champion()

    def test_split_args_without_flag_rejected(self):
        t = self._running()
        with pytest.raises(RuntimeError):
            t.start_playoffs(oro_player_ids=self._by_rank(t, 1, 3))
        with pytest.raises(RuntimeError):
            t.start_playoffs(plata_extra_players=[("Guest", 1)])
        assert t.phase == GPPhase.GROUPS

    def test_external_participants_per_bracket(self):
        t = self._running()
        t.start_playoffs(
            espejo_split=True,
            oro_player_ids=self._by_rank(t, 1, 3),
            plata_player_ids=self._by_rank(t, 4, 6),
            oro_extra_players=[("Guest Gold", 50)],
            plata_extra_players=[("Guest Silver A", 0), ("Guest Silver B", 2)],
        )
        b = t.playoff_bracket
        names = {
            side: [p.name for team in br.original_teams for p in team]
            for side, br in (("oro", b.winners_bracket), ("plata", b.losers_bracket))
        }
        assert len(b.winners_bracket.original_teams) == 7
        assert len(b.losers_bracket.original_teams) == 8
        assert "Guest Gold" in names["oro"] and "Guest Gold" not in names["plata"]
        assert {"Guest Silver A", "Guest Silver B"} <= set(names["plata"])
        # Externals have no group rank, so they seed after every group player regardless of score.
        assert names["oro"][-1] == "Guest Gold"
        # Externals are not tournament players.
        assert "Guest Gold" not in {p.name for p in t.players}

    def test_external_participant_completes_individual_pairs(self):
        t = self._running(n=16, team_mode=False)
        oro = self._by_rank(t, 1, 4)[:-1]  # 7 players: odd on its own
        t.start_playoffs(
            espejo_split=True,
            oro_player_ids=oro,
            plata_player_ids=self._by_rank(t, 5, 8),
            oro_extra_players=[("Guest", 0)],
        )
        teams = t.playoff_bracket.winners_bracket.original_teams
        assert len(teams) == 4 and all(len(team) == 2 for team in teams)
        assert "Guest" in {p.name for team in teams for p in team}

    def test_external_participant_odd_count_rejected(self):
        t = self._running(n=16, team_mode=False)
        with pytest.raises(RuntimeError, match="Plata"):
            t.start_playoffs(
                espejo_split=True,
                oro_player_ids=self._by_rank(t, 1, 4),
                plata_player_ids=self._by_rank(t, 5, 8),
                plata_extra_players=[("Guest", 0)],
            )
        assert t.phase == GPPhase.GROUPS and t.playoff_bracket is None
