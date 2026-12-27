"""
Tests for registration → tournament conversion with composite teams and initial strength.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import backend.api.db as db_mod
from backend.api.elo_store import get_tournament_elos, get_tournament_match_counts


class TestConvertWithTeams:
    """Composite team formation during registration conversion."""

    def _setup_registration(self, client: TestClient, auth_headers: dict, names: list[str]) -> str:
        """Create a registration and register the given player names."""
        r = client.post("/api/registrations", json={"name": "Team Tourney"}, headers=auth_headers)
        assert r.status_code == 200
        rid = r.json()["id"]
        for name in names:
            res = client.post(f"/api/registrations/{rid}/register", json={"player_name": name})
            assert res.status_code == 200
        return rid

    def test_convert_gp_with_composite_teams(self, client, auth_headers):
        """Converting with teams creates synthetic team entries in group standings."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Charlie", "Dave"]],
                "team_names": ["Team AB", "Team CD"],
                "num_groups": 1,
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["tournament_id"]

        # Verify group standings contain the composite team names
        groups = client.get(f"/api/tournaments/{tid}/gp/groups").json()
        all_players = []
        for group_standings in groups["standings"].values():
            all_players.extend(s["player"] for s in group_standings)
        assert "Team AB" in all_players
        assert "Team CD" in all_players
        assert "Alice" not in all_players  # Individual names should NOT appear

    def test_convert_gp_teams_auto_names(self, client, auth_headers):
        """When team_names are empty, teams are named after members joined by ' & '."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Charlie", "Dave"]],
                "num_groups": 1,
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["tournament_id"]
        groups = client.get(f"/api/tournaments/{tid}/gp/groups").json()
        all_players = []
        for group_standings in groups["standings"].values():
            all_players.extend(s["player"] for s in group_standings)
        assert "Alice & Bob" in all_players
        assert "Charlie & Dave" in all_players

    def test_convert_gp_team_roster_in_status(self, client, auth_headers):
        """GP status includes team_roster for composite teams."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Charlie", "Dave"]],
                "num_groups": 1,
            },
            headers=auth_headers,
        )
        tid = r.json()["tournament_id"]
        status = client.get(f"/api/tournaments/{tid}/gp/status").json()
        roster = status.get("team_roster", {})
        assert len(roster) == 2
        # Each team should have 2 member IDs
        for _team_pid, member_ids in roster.items():
            assert len(member_ids) == 2

    def test_convert_playoff_with_teams(self, client, auth_headers):
        """Converting to playoff with teams preserves team formation."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "playoff",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Charlie", "Dave"]],
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["tournament_id"]
        status = client.get(f"/api/tournaments/{tid}/po/status").json()
        assert status is not None

    def test_convert_playoff_rejects_individual_mode_for_padel(self, client, auth_headers):
        """Padel play-off conversion requires team mode."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "playoff",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "team_mode": False,
                "sport": "padel",
            },
            headers=auth_headers,
        )
        assert r.status_code == 422
        detail = r.json().get("detail", [])
        assert any("requires team_mode=True" in str(item) for item in detail)

    def test_convert_mexicano_team_mode_forms_composite_teams(self, client, auth_headers):
        """Converting to Mexicano with teams creates fixed team Players, not individual players."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "mexicano",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Charlie", "Dave"]],
                "team_names": ["Team AB", "Team CD"],
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["tournament_id"]

        status = client.get(f"/api/tournaments/{tid}/mex/status").json()
        player_names = [p["name"] for p in status["players"]]

        # Tournament should have 2 team players, not 4 individual players
        assert len(player_names) == 2
        assert "Team AB" in player_names
        assert "Team CD" in player_names
        assert "Alice" not in player_names
        assert "Bob" not in player_names

        # Leaderboard should also reflect those team names
        leaderboard_names = [e["player"] for e in status["leaderboard"]]
        assert "Team AB" in leaderboard_names
        assert "Team CD" in leaderboard_names

    def test_convert_mexicano_team_mode_auto_names(self, client, auth_headers):
        """Mexicano team conversion uses member names as fallback when team_names is absent."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "mexicano",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Charlie", "Dave"]],
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["tournament_id"]
        status = client.get(f"/api/tournaments/{tid}/mex/status").json()
        player_names = [p["name"] for p in status["players"]]
        assert "Alice & Bob" in player_names
        assert "Charlie & Dave" in player_names

        """Providing teams without team_mode=True is rejected."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": ["Alice", "Bob"],
                "team_mode": False,
                "teams": [["Alice", "Bob"]],
            },
            headers=auth_headers,
        )
        assert r.status_code == 422  # validation error

    def test_convert_teams_rejects_duplicate_player(self, client, auth_headers):
        """A player in multiple teams is rejected at the schema level."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": ["Alice", "Bob", "Charlie"],
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Alice", "Charlie"]],
            },
            headers=auth_headers,
        )
        assert r.status_code == 422

    def test_convert_teams_rejects_unknown_member(self, client, auth_headers):
        """Team members must belong to selected player_names."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Charlie", "Mallory"]],
                "num_groups": 1,
            },
            headers=auth_headers,
        )
        assert r.status_code == 400
        assert "not in player_names" in r.json()["detail"]

    def test_convert_teams_rejects_missing_selected_player(self, client, auth_headers):
        """All selected players must be assigned to a team when teams are provided."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "team_mode": True,
                "teams": [["Alice", "Bob"]],
                "num_groups": 1,
            },
            headers=auth_headers,
        )
        assert r.status_code == 400
        assert "missing from teams" in r.json()["detail"]


class TestConvertWithStrength:
    """Initial strength scoring during registration conversion."""

    def _setup_registration(self, client: TestClient, auth_headers: dict, names: list[str]) -> str:
        r = client.post("/api/registrations", json={"name": "Strength Tourney"}, headers=auth_headers)
        assert r.status_code == 200
        rid = r.json()["id"]
        for name in names:
            res = client.post(f"/api/registrations/{rid}/register", json={"player_name": name})
            assert res.status_code == 200
        return rid

    def test_convert_gp_with_strength_sorts_players(self, client, auth_headers):
        """Players with higher strength should be placed earlier (top seed)."""
        names = ["Weak", "Medium", "Strong", "Best"]
        rid = self._setup_registration(client, auth_headers, names)
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": names,
                "team_mode": True,
                "player_strengths": {"Weak": 10, "Medium": 50, "Strong": 80, "Best": 100},
                "num_groups": 2,
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["tournament_id"]
        groups = client.get(f"/api/tournaments/{tid}/gp/groups").json()

        # Collect all player names across groups in seed order
        all_standings = []
        for _gname, standings in groups["standings"].items():
            all_standings.extend(standings)
        # "Best" and "Strong" should be in different groups (snake draft)
        # Find which group each is in
        group_map = {}
        for gname, standings in groups["standings"].items():
            for s in standings:
                group_map[s["player"]] = gname
        assert group_map["Best"] != group_map["Strong"], "Top 2 seeds should be in different groups"

    def test_convert_mexicano_with_strength(self, client, auth_headers):
        """Mexicano conversion with strength scores should succeed."""
        names = ["P1", "P2", "P3", "P4"]
        rid = self._setup_registration(client, auth_headers, names)
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "mexicano",
                "player_names": names,
                "player_strengths": {"P1": 100, "P2": 80, "P3": 60, "P4": 40},
            },
            headers=auth_headers,
        )
        assert r.status_code == 200

    def test_convert_playoff_with_strength_seeds(self, client, auth_headers):
        """Playoff conversion with strength should seed bracket correctly."""
        names = ["Seed1", "Seed2", "Seed3", "Seed4"]
        rid = self._setup_registration(client, auth_headers, names)
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "playoff",
                "player_names": names,
                "team_mode": True,
                "player_strengths": {"Seed1": 100, "Seed2": 80, "Seed3": 60, "Seed4": 40},
            },
            headers=auth_headers,
        )
        assert r.status_code == 200

    def test_convert_gp_teams_with_aggregated_strength(self, client, auth_headers):
        """Team strength is the sum of member strengths."""
        names = ["Alice", "Bob", "Charlie", "Dave"]
        rid = self._setup_registration(client, auth_headers, names)
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": names,
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Charlie", "Dave"]],
                "team_names": ["Strong Team", "Weak Team"],
                "player_strengths": {"Alice": 90, "Bob": 80, "Charlie": 20, "Dave": 10},
                "num_groups": 1,
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["tournament_id"]
        groups = client.get(f"/api/tournaments/{tid}/gp/groups").json()
        # Both teams in one group; Strong Team should appear first (higher combined strength)
        for _gname, standings in groups["standings"].items():
            players = [s["player"] for s in standings]
            assert players.index("Strong Team") < players.index("Weak Team")

    def test_convert_mexicano_team_mode_strength_aggregated(self, client, auth_headers):
        """Team strength is the sum of member strengths; top-2 teams play each other in round 1.

        After conversion no round is auto-generated — admin must propose and commit pairings,
        just like the direct admin creation flow.  Initial strengths are used by the proposal
        engine to rank teams, so the recommended option should pair the top-2 teams together.
        """
        names = ["Alice", "Bob", "Charlie", "Dave", "Eve", "Frank", "Grace", "Henry"]
        rid = self._setup_registration(client, auth_headers, names)
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "mexicano",
                "player_names": names,
                "team_mode": True,
                "teams": [["Alice", "Bob"], ["Charlie", "Dave"], ["Eve", "Frank"], ["Grace", "Henry"]],
                # Explicit team names so we can match by name
                "team_names": ["Team AB", "Team CD", "Team EF", "Team GH"],
                # Individual strengths: AB→190, CD→150, EF→50, GH→15
                "player_strengths": {
                    "Alice": 100,
                    "Bob": 90,
                    "Charlie": 80,
                    "Dave": 70,
                    "Eve": 30,
                    "Frank": 20,
                    "Grace": 10,
                    "Henry": 5,
                },
                "court_names": ["Court 1", "Court 2"],
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["tournament_id"]

        # After conversion, no round should be auto-generated — admin controls pairings.
        matches_data = client.get(f"/api/tournaments/{tid}/mex/matches").json()
        assert matches_data["all_matches"] == []
        assert matches_data["current_round"] == 0

        # Propose pairings — proposals must use initial_strength for ranking.
        proposals_data = client.get(f"/api/tournaments/{tid}/mex/propose-pairings?n=3", headers=auth_headers).json()
        proposals = proposals_data["proposals"]
        assert len(proposals) >= 1

        # Commit the recommended pairing proposal.
        recommended = next((p for p in proposals if p.get("recommended")), proposals[0])
        option_id = recommended["option_id"]
        nr = client.post(
            f"/api/tournaments/{tid}/mex/next-round",
            json={"option_id": option_id},
            headers=auth_headers,
        )
        assert nr.status_code == 200

        # Round 1 must respect initial strength: AB (190) vs CD (150), EF (50) vs GH (15).
        matches_data = client.get(f"/api/tournaments/{tid}/mex/matches").json()
        all_matches = matches_data["all_matches"]
        round1 = [m for m in all_matches if m["round_number"] == 1]
        assert len(round1) == 2

        match_pairs = {frozenset(round1[i]["team1"] + round1[i]["team2"]) for i in range(len(round1))}
        assert frozenset(["Team AB", "Team CD"]) in match_pairs
        assert frozenset(["Team EF", "Team GH"]) in match_pairs

        """Conversion without strength scores should still work fine."""
        names = ["A", "B", "C", "D"]
        rid = self._setup_registration(client, auth_headers, names)
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": names,
                "num_groups": 1,
            },
            headers=auth_headers,
        )
        assert r.status_code == 200


class TestConvertMexicanoTeamLogins:
    """A Mexicano team conversion keeps one login per person, like direct creation."""

    _NAMES = ["Alice", "Bob", "Charlie", "Dave", "Eve", "Frank", "Grace", "Heidi"]

    @pytest.mark.parametrize("extra", [{}, {"league": True, "num_rounds": 0}], ids=["session", "league"])
    def test_every_member_keeps_their_own_login(self, client, auth_headers, extra):
        rid = client.post("/api/registrations", json={"name": "Teams"}, headers=auth_headers).json()["id"]
        players = {
            name: client.post(f"/api/registrations/{rid}/register", json={"player_name": name}).json()
            for name in self._NAMES
        }
        res = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "mexicano",
                "player_names": self._NAMES,
                "team_mode": True,
                "teams": [self._NAMES[i : i + 2] for i in range(0, len(self._NAMES), 2)],
                "assign_courts": False,  # one default court would leave a pair out of round 1
                **extra,
            },
            headers=auth_headers,
        )
        assert res.status_code == 200, res.text
        tid = res.json()["tournament_id"]
        assert res.json()["all_assigned"] is True

        lobby = client.get(f"/api/registrations/{rid}", headers=auth_headers).json()
        assert sorted(lobby["assigned_player_ids"]) == sorted(p["player_id"] for p in players.values())
        assert lobby["open"] is False

        tokens = {}
        for name, player in players.items():
            auth = client.post(f"/api/tournaments/{tid}/player-auth", json={"passphrase": player["passphrase"]})
            assert auth.status_code == 200, f"{name}: {auth.text}"
            assert auth.json()["player_name"] == name
            tokens[name] = auth.json()["access_token"]

        def post(path: str, body: dict, headers: dict = auth_headers) -> None:
            res = client.post(f"/api/tournaments/{tid}/mex/{path}", json=body, headers=headers)
            assert res.status_code == 200, res.text

        if extra:  # a league round is a draft until the organizer publishes it
            post("rounds/draft", {})
            post("rounds/1/publish", {})
        else:
            post("next-round", {})
        # Bob, the second member of his pair, scores the pair's match.
        matches = client.get(f"/api/tournaments/{tid}/mex/matches").json()["current_matches"]
        match = next(m for m in matches if "Alice & Bob" in [*m["team1"], *m["team2"]])
        bob = {"Authorization": f"Bearer {tokens['Bob']}"}
        if extra:
            post("record-tennis", {"match_id": match["id"], "sets": [[6, 4], [6, 4]]}, bob)
        else:
            post("record", {"match_id": match["id"], "score1": 20, "score2": 12}, bob)


class TestConvertPlayerAuth:
    """Player authentication through composite team roster."""

    def _setup_and_convert(
        self,
        client: TestClient,
        auth_headers: dict,
        names: list[str],
        teams: list[list[str]],
    ) -> tuple[str, dict[str, str]]:
        """Create registration, register players, convert with teams.

        Returns (tournament_id, {player_name: passphrase}).
        """
        r = client.post("/api/registrations", json={"name": "Auth Test"}, headers=auth_headers)
        rid = r.json()["id"]
        passphrases = {}
        for name in names:
            res = client.post(f"/api/registrations/{rid}/register", json={"player_name": name})
            passphrases[name] = res.json()["passphrase"]

        conv = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": names,
                "team_mode": True,
                "teams": teams,
                "num_groups": 1,
            },
            headers=auth_headers,
        )
        assert conv.status_code == 200
        return conv.json()["tournament_id"], passphrases

    def test_member_can_authenticate_with_original_passphrase(self, client, auth_headers):
        """Individual team members can auth using their registration passphrase."""
        tid, passphrases = self._setup_and_convert(
            client,
            auth_headers,
            ["Alice", "Bob", "Charlie", "Dave"],
            [["Alice", "Bob"], ["Charlie", "Dave"]],
        )
        # Alice should be able to authenticate
        r = client.post(
            f"/api/tournaments/{tid}/player-auth",
            json={"passphrase": passphrases["Alice"]},
        )
        assert r.status_code == 200
        assert r.json()["player_name"] == "Alice"

    def test_member_can_score_team_match(self, client, auth_headers):
        """A team member should be able to score their team's match."""
        tid, passphrases = self._setup_and_convert(
            client,
            auth_headers,
            ["Alice", "Bob", "Charlie", "Dave"],
            [["Alice", "Bob"], ["Charlie", "Dave"]],
        )
        # Get a pending match
        groups = client.get(f"/api/tournaments/{tid}/gp/groups").json()
        pending = []
        for _gname, matches in groups["matches"].items():
            pending.extend(m for m in matches if m["status"] != "completed")
        assert len(pending) > 0
        match = pending[0]

        # Authenticate as Alice (member of a team)
        auth = client.post(
            f"/api/tournaments/{tid}/player-auth",
            json={"passphrase": passphrases["Alice"]},
        )
        jwt_token = auth.json()["access_token"]

        # Score the match using Alice's JWT
        r = client.post(
            f"/api/tournaments/{tid}/gp/record-group",
            json={"match_id": match["id"], "score1": 6, "score2": 4},
            headers={"Authorization": f"Bearer {jwt_token}"},
        )
        assert r.status_code == 200


class TestMultiTournamentConversion:
    """Splitting one registration lobby into multiple independent tournaments."""

    def _setup_registration(
        self, client: TestClient, auth_headers: dict, names: list[str]
    ) -> tuple[str, dict[str, str]]:
        """Create a registration, register players, return (rid, {name: passphrase})."""
        r = client.post("/api/registrations", json={"name": "Multi Split Tourney"}, headers=auth_headers)
        assert r.status_code == 200
        rid = r.json()["id"]
        passphrases: dict[str, str] = {}
        for name in names:
            res = client.post(f"/api/registrations/{rid}/register", json={"player_name": name})
            assert res.status_code == 200
            passphrases[name] = res.json()["passphrase"]
        return rid, passphrases

    # ── Core multi-conversion ────────────────────────────────────────

    def test_convert_twice_disjoint_subsets_succeeds(self, client, auth_headers):
        """Two separate convert calls with non-overlapping player subsets both succeed."""
        rid, _ = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        r1 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )
        assert r1.status_code == 200
        tid1 = r1.json()["tournament_id"]

        r2 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Charlie", "Dave"], "team_mode": True},
            headers=auth_headers,
        )
        assert r2.status_code == 200
        tid2 = r2.json()["tournament_id"]

        # Both tournament IDs should be different
        assert tid1 != tid2

    def test_convert_overlap_allowed_with_warning(self, client, auth_headers):
        """Including a player already assigned to a previous tournament is allowed.

        The response must include the overlapping player names so the caller can warn the user.
        The created tournament must still exist and contain the overlapping player.
        """
        rid, _ = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        r1 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )
        assert r1.status_code == 200

        # Alice is already assigned — a second conversion with Alice must still succeed
        r2 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Charlie"], "team_mode": True},
            headers=auth_headers,
        )
        assert r2.status_code == 200
        data = r2.json()
        assert "Alice" in data["overlapping_players"]
        assert data["tournament_id"] is not None
        # Verify Alice actually appears in the new tournament's player secrets
        from backend.api.db import get_db

        with get_db() as conn:
            row = conn.execute(
                "SELECT * FROM player_secrets WHERE tournament_id = ?",
                (data["tournament_id"],),
            ).fetchall()
        names_in_t = {r["player_name"] for r in row}
        assert "Alice" in names_in_t

    def test_convert_partial_does_not_auto_close(self, client, auth_headers):
        """Converting a subset of players leaves the registration open."""
        rid, _ = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )
        assert r.status_code == 200
        assert r.json()["all_assigned"] is False

        # Registration must still be open
        detail = client.get(f"/api/registrations/{rid}", headers=auth_headers).json()
        assert detail["open"] is True
        assert detail["archived"] is False

    def test_convert_all_players_auto_closes_registration(self, client, auth_headers):
        """Once every registrant is assigned the registration auto-closes."""
        rid, _ = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )
        r2 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Charlie", "Dave"], "team_mode": True},
            headers=auth_headers,
        )
        assert r2.status_code == 200
        assert r2.json()["all_assigned"] is True

        # Registration must now be closed but not archived
        detail = client.get(f"/api/registrations/{rid}", headers=auth_headers).json()
        assert detail["open"] is False
        assert detail["archived"] is False

    def test_registration_admin_out_has_converted_to_tids(self, client, auth_headers):
        """RegistrationAdminOut exposes converted_to_tids as a list."""
        rid, _ = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        r1 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )
        tid1 = r1.json()["tournament_id"]

        r2 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Charlie", "Dave"], "team_mode": True},
            headers=auth_headers,
        )
        tid2 = r2.json()["tournament_id"]

        detail = client.get(f"/api/registrations/{rid}", headers=auth_headers).json()
        assert isinstance(detail["converted_to_tids"], list)
        assert set(detail["converted_to_tids"]) == {tid1, tid2}
        linked = detail["linked_tournaments"]
        assert [item["id"] for item in linked] == [tid1, tid2]
        assert all(item["name"] for item in linked)
        assert all("type" in item for item in linked)
        # Legacy field still points to the first tournament
        assert detail["converted_to_tid"] == tid1

    def test_assigned_player_ids_populated(self, client, auth_headers):
        """assigned_player_ids reflects the players that have been placed in tournaments."""
        rid, _ = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        # Before any conversion: no assigned players
        detail_before = client.get(f"/api/registrations/{rid}", headers=auth_headers).json()
        assert detail_before["assigned_player_ids"] == []

        # Convert first pair
        client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )

        detail_after = client.get(f"/api/registrations/{rid}", headers=auth_headers).json()
        registrant_map = {r["player_name"]: r["player_id"] for r in detail_after["registrants"]}
        assigned = set(detail_after["assigned_player_ids"])
        assert registrant_map["Alice"] in assigned
        assert registrant_map["Bob"] in assigned
        assert registrant_map["Charlie"] not in assigned
        assert registrant_map["Dave"] not in assigned

    def test_convert_second_tournament_using_unassigned_from_detail_succeeds(self, client, auth_headers):
        """Using assigned_player_ids from registration detail to pick remaining players allows a second conversion."""
        rid, _ = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        first = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )
        assert first.status_code == 200

        detail = client.get(f"/api/registrations/{rid}", headers=auth_headers).json()
        registrants: list[dict[str, str]] = detail["registrants"]
        assigned_ids = set(detail["assigned_player_ids"])

        remaining_names = [
            registrant["player_name"] for registrant in registrants if registrant["player_id"] not in assigned_ids
        ]

        assert set(remaining_names) == {"Charlie", "Dave"}

        second = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": remaining_names, "team_mode": True},
            headers=auth_headers,
        )
        assert second.status_code == 200
        assert second.json()["all_assigned"] is True

        detail_after = client.get(f"/api/registrations/{rid}", headers=auth_headers).json()
        all_ids = {registrant["player_id"] for registrant in detail_after["registrants"]}
        assert set(detail_after["assigned_player_ids"]) == all_ids

    def test_passphrases_preserved_across_multiple_conversions(self, client, auth_headers):
        """Registrant passphrases carry over to their respective tournaments."""
        # Use Mexicano (needs 4 players each); 8 registrants split into two groups of 4
        names = ["Alice", "Bob", "Charlie", "Dave", "Eve", "Frank", "Grace", "Henry"]
        rid, passphrases = self._setup_registration(client, auth_headers, names)

        r1 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "mexicano", "player_names": ["Alice", "Bob", "Charlie", "Dave"]},
            headers=auth_headers,
        )
        assert r1.status_code == 200
        tid1 = r1.json()["tournament_id"]

        r2 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "mexicano", "player_names": ["Eve", "Frank", "Grace", "Henry"]},
            headers=auth_headers,
        )
        assert r2.status_code == 200
        tid2 = r2.json()["tournament_id"]

        # Alice should authenticate in tournament 1 with her original passphrase
        auth_alice = client.post(
            f"/api/tournaments/{tid1}/player-auth",
            json={"passphrase": passphrases["Alice"]},
        )
        assert auth_alice.status_code == 200

        # Eve should authenticate in tournament 2 with her original passphrase
        auth_eve = client.post(
            f"/api/tournaments/{tid2}/player-auth",
            json={"passphrase": passphrases["Eve"]},
        )
        assert auth_eve.status_code == 200

    def test_assigned_player_cannot_cancel(self, client, auth_headers):
        """A registrant already placed in a tournament cannot cancel their registration."""
        rid, passphrases = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie"])

        client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )

        r = client.post(
            f"/api/registrations/{rid}/player-cancel",
            json={"passphrase": passphrases["Alice"]},
        )
        assert r.status_code == 400

    def test_unassigned_player_can_still_cancel(self, client, auth_headers):
        """A registrant NOT yet placed in a tournament can still cancel."""
        rid, passphrases = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie"])

        # Only Alice and Bob are converted
        client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )

        r = client.post(
            f"/api/registrations/{rid}/player-cancel",
            json={"passphrase": passphrases["Charlie"]},
        )
        assert r.status_code == 200

    def test_public_view_shows_converted_tournament_metadata(self, client, auth_headers):
        """Public registration endpoint exposes all linked tournaments with metadata."""
        rid, _ = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        r1 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Alice", "Bob"], "team_mode": True},
            headers=auth_headers,
        )
        tid1 = r1.json()["tournament_id"]

        r2 = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Charlie", "Dave"], "team_mode": True},
            headers=auth_headers,
        )
        tid2 = r2.json()["tournament_id"]

        pub = client.get(f"/api/registrations/{rid}/public").json()
        assert pub["converted"] is True
        assert pub["converted_to_tids"] == [tid1, tid2]
        linked = pub["linked_tournaments"]
        assert [item["id"] for item in linked] == [tid1, tid2]
        assert all(item["name"] for item in linked)
        assert all("finished" in item for item in linked)


class TestConvertClosedRegistration:
    """Closed (non-archived) registrations can still be converted to tournaments."""

    def _setup_registration(self, client: TestClient, auth_headers: dict, names: list[str]) -> str:
        """Create a registration and register the given player names."""
        r = client.post("/api/registrations", json={"name": "Closed Reg"}, headers=auth_headers)
        assert r.status_code == 200
        rid = r.json()["id"]
        for name in names:
            res = client.post(f"/api/registrations/{rid}/register", json={"player_name": name})
            assert res.status_code == 200
        return rid

    def test_convert_closed_registration_succeeds(self, client, auth_headers):
        """Closing a registration does not prevent conversion to a tournament."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        close = client.patch(f"/api/registrations/{rid}", json={"open": False}, headers=auth_headers)
        assert close.status_code == 200
        assert client.get(f"/api/registrations/{rid}", headers=auth_headers).json()["open"] is False

        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "mexicano", "player_names": ["Alice", "Bob", "Charlie", "Dave"]},
            headers=auth_headers,
        )
        assert r.status_code == 200
        assert r.json()["tournament_id"]

    def test_convert_closed_registration_gp_succeeds(self, client, auth_headers):
        """Closed registration converts to a group-playoff tournament."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        client.patch(f"/api/registrations/{rid}", json={"open": False}, headers=auth_headers)

        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "group_playoff",
                "player_names": ["Alice", "Bob", "Charlie", "Dave"],
                "num_groups": 1,
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        assert r.json()["tournament_id"]

    def test_convert_archived_registration_fails(self, client, auth_headers):
        """Archived registrations cannot be converted."""
        rid = self._setup_registration(client, auth_headers, ["Alice", "Bob", "Charlie", "Dave"])

        client.patch(f"/api/registrations/{rid}", json={"archived": True}, headers=auth_headers)

        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "mexicano", "player_names": ["Alice", "Bob", "Charlie", "Dave"]},
            headers=auth_headers,
        )
        assert r.status_code == 400
        assert "archived" in r.json()["detail"].lower()


class TestConvertEloContinuity:
    """A known player's profile ELO must carry into a converted tournament and
    pre-seed ordering, rather than resetting to the 1000 default."""

    def _register(self, client, auth_headers, names):
        r = client.post("/api/registrations", json={"name": "ELO Tourney"}, headers=auth_headers)
        rid = r.json()["id"]
        for name in names:
            assert client.post(f"/api/registrations/{rid}/register", json={"player_name": name}).status_code == 200
        return rid

    def _link_profile_with_elo(self, rid, player_name, elo, matches, community_id="open"):
        """Link a registrant to a fresh profile carrying a prior community ELO.

        Returns the registrant's ``player_id``.
        """
        profile_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with db_mod.get_db() as conn:
            conn.execute(
                "INSERT INTO player_profiles (id, passphrase, name, email, contact, created_at, is_ghost)"
                " VALUES (?, ?, ?, ?, '', ?, 0)",
                (profile_id, f"pp-{uuid.uuid4().hex[:12]}", player_name, f"{player_name}@ex.com", now),
            )
            conn.execute(
                "INSERT INTO profile_community_elo (profile_id, community_id, sport, elo, matches)"
                " VALUES (?, ?, 'padel', ?, ?)",
                (profile_id, community_id, elo, matches),
            )
            conn.execute(
                "UPDATE registrants SET profile_id = ? WHERE registration_id = ? AND player_name = ?",
                (profile_id, rid, player_name),
            )
            row = conn.execute(
                "SELECT player_id FROM registrants WHERE registration_id = ? AND player_name = ?",
                (rid, player_name),
            ).fetchone()
        return row["player_id"]

    def _pid_of(self, rid, player_name):
        with db_mod.get_db() as conn:
            row = conn.execute(
                "SELECT player_id FROM registrants WHERE registration_id = ? AND player_name = ?",
                (rid, player_name),
            ).fetchone()
        return row["player_id"]

    def test_converted_mexicano_carries_profile_elo(self, client, auth_headers):
        """Converting a lobby seeds each linked player's profile ELO + match count."""
        names = ["Nadal", "Bob", "Charlie", "Dave"]
        rid = self._register(client, auth_headers, names)
        nadal_pid = self._link_profile_with_elo(rid, "Nadal", elo=1300, matches=20)

        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "mexicano", "player_names": names, "num_rounds": 1},
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["tournament_id"]

        elos = get_tournament_elos(tid)
        counts = get_tournament_match_counts(tid)
        # Known player keeps their rating and cumulative match count (continuity).
        assert round(elos[nadal_pid]) == 1300
        assert counts[nadal_pid] == 20
        # An unknown player starts from the default.
        bob_pid = self._pid_of(rid, "Bob")
        assert round(elos[bob_pid]) == 1000
        assert counts[bob_pid] == 0

    def test_converted_gp_seeds_groups_by_profile_elo(self, client, auth_headers):
        """Highest-ELO players are snake-drafted into different groups (pre-seeding).

        Individual GP mode needs >=4 players per group, so use 8 players across
        2 groups with the two top seeds carrying a high profile ELO.
        """
        names = ["Nadal", "Federer", "R1", "R2", "R3", "R4", "R5", "R6"]
        rid = self._register(client, auth_headers, names)
        self._link_profile_with_elo(rid, "Nadal", elo=1400, matches=30)
        self._link_profile_with_elo(rid, "Federer", elo=1350, matches=30)

        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "group_playoff", "player_names": names, "num_groups": 2},
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        tid = r.json()["tournament_id"]

        groups = client.get(f"/api/tournaments/{tid}/gp/groups").json()
        group_members = [set(s["player"] for s in standings) for standings in groups["standings"].values()]
        # Snake-draft on ELO puts the two top seeds in separate groups.
        nadal_group = next(g for g in group_members if "Nadal" in g)
        assert "Federer" not in nadal_group
