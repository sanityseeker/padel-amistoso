"""Play-off start of every format: external placement, manual seeding, and edits before the first result."""

from __future__ import annotations

import pickle

import pytest
from fastapi.testclient import TestClient

from backend.api import state as state_mod
from backend.models import Court, GPPhase, InputFormat, MatchFormatOverride, MexPhase, Player
from backend.tournaments import GroupPlayoffTournament, MexicanoLeague, MexicanoTournament, PlayoffTournament
from backend.tournaments.errors import SeedingBlocked
from backend.tournaments.playoff import bracket_sides, first_matches
from backend.tournaments.playoff_start import ExternalEntry

# conftest stubs out saving; the reload test needs the real function.
_REAL_SAVE_TOURNAMENT = state_mod._save_tournament


def _groups_done(n: int = 8, *, team_mode: bool = True, groups: int = 2) -> GroupPlayoffTournament:
    """Groups finished; in team mode the lower player number always wins (3, 2, 1, 0 wins per group of 4)."""
    players = [Player(name=f"P{i:02d}") for i in range(n)]
    per_group = n // groups
    t = GroupPlayoffTournament(
        players,
        num_groups=groups,
        courts=[Court(name=f"Court {i}") for i in range(2)],
        team_mode=team_mode,
        group_assignments={
            "AB"[g]: [p.name for p in players[g * per_group : (g + 1) * per_group]] for g in range(groups)
        },
        group_names=list("AB"[:groups]),
    )
    t.generate()
    for m in t.pending_group_matches():
        first = min(p.name for p in m.team1) < min(p.name for p in m.team2)
        t.record_group_result(m.id, (10, 5) if first else (5, 10))
    return t


def _names(t: GroupPlayoffTournament, side: str = "main") -> list[str]:
    return [" & ".join(p.name for p in team) for team in bracket_sides(t.playoff_bracket)[side].original_teams]


def _ids(t: GroupPlayoffTournament, side: str = "main") -> list[list[str]]:
    return [[p.id for p in team] for team in bracket_sides(t.playoff_bracket)[side].original_teams]


def _rank_ids(t: GroupPlayoffTournament, *ranks: int) -> list[str]:
    return [r["player_id"] for r in t.recommend_playoff_participants() if r["group_rank"] in ranks]


class TestExternalPlacement:
    # Advancing wins per rank: 3, 3, 2, 2.
    @pytest.mark.parametrize(("score", "seed"), [(4, 1), (3, 3), (2, 5), (0, 5)])
    def test_score_places_external_above_fewer_wins(self, score: int, seed: int):
        t = _groups_done()
        t.start_playoffs(extra_players=[("Guest", score)], external_placement="score")
        assert _names(t).index("Guest") == seed - 1

    def test_default_keeps_externals_last(self):
        t = _groups_done()
        t.start_playoffs(extra_players=[("Guest", 100)])
        assert _names(t)[-1] == "Guest"

    def test_externals_ordered_by_score(self):
        t = _groups_done()
        t.start_playoffs(extra_players=[("Low", 5), ("High", 9)], external_placement="score")
        assert _names(t)[:2] == ["High", "Low"]

    def test_split_uses_each_side(self):
        t = _groups_done()
        t.start_playoffs(
            espejo_split=True,
            oro_player_ids=_rank_ids(t, 1, 2),
            plata_player_ids=_rank_ids(t, 3, 4),
            plata_extra_players=[("Guest", 2)],
            external_placement="score",
        )
        assert _names(t, "plata")[0] == "Guest"

    def test_individual_mode_pairs_strong_external_with_weakest(self):
        t = _groups_done(team_mode=False)
        ids = _rank_ids(t, 1, 2)[:3]
        t.start_playoffs(ids, [("Guest", 50)], external_placement="score")
        assert "Guest" in _names(t)[0]


class TestPlan:
    def test_plan_changes_nothing(self):
        t = _groups_done()
        t.standings_token()  # fills the standings cache
        before = pickle.dumps(t)
        t.plan_playoffs(extra_players=[("Guest", 1)], double_elimination=True)
        assert pickle.dumps(t) == before

    @pytest.mark.parametrize(
        "options",
        [
            {"playoff_teams": [["nobody"], ["else"]]},
            {"advancing_player_ids": ["nobody"]},
            {"seed_order": [["nobody"]]},
        ],
    )
    def test_failed_start_leaves_options(self, options: dict):
        t = _groups_done()
        with pytest.raises((KeyError, ValueError)):
            t.start_playoffs(double_elimination=True, **options)
        assert t.phase == GPPhase.GROUPS and not t.double_elimination and t.playoff_bracket is None

    def test_manual_order_is_final_even_within_a_group(self):
        t = _groups_done()
        plan = t.plan_playoffs()
        by_name = {team[0].name: [team[0].id] for team in plan.bracket.original_teams}
        # Seeds 1 and 4 meet first: both from group A.
        order = ["P00", "P04", "P05", "P01"]
        t.start_playoffs(seed_order=[by_name[n] for n in order])
        assert _names(t) == order

    def test_manual_order_names_external_by_placeholder(self):
        t = _groups_done()
        ids = _rank_ids(t, 1)
        t.start_playoffs(ids, [ExternalEntry("Guest", 0, "ext_1")], seed_order=[["ext_1"], [ids[1]], [ids[0]]])
        assert _names(t)[0] == "Guest"
        assert list(t.playoff_externals.values()) == [0.0]

    @pytest.mark.parametrize("mutate", [lambda o: o[:-1], lambda o: [*o[:-1], o[0]], lambda o: [o[0] + o[1], *o[2:]]])
    def test_invalid_orders(self, mutate):
        t = _groups_done()
        order = [[p.id for p in team] for team in t.plan_playoffs().bracket.original_teams]
        with pytest.raises(ValueError, match="exactly once"):
            t.start_playoffs(seed_order=mutate(order))
        assert t.phase == GPPhase.GROUPS

    def test_composed_team_with_external(self):
        t = _groups_done(team_mode=False)
        ids = _rank_ids(t, 1, 2)
        t.start_playoffs(
            ids[:3], [ExternalEntry("Guest", 1, "ext_1")], playoff_teams=[[ids[0], "ext_1"], [ids[1], ids[2]]]
        )
        assert any("Guest" in n for n in _names(t))

    def test_player_in_two_teams_rejected(self):
        t = _groups_done(team_mode=False)
        ids = _rank_ids(t, 1, 2)
        with pytest.raises(ValueError, match="more than one"):
            t.start_playoffs(ids, playoff_teams=[[ids[0], ids[1]], [ids[0], ids[2]]])

    @pytest.mark.parametrize(
        ("extra", "expected"), [(0, [(0, 3), (1, 2)]), (1, [(1, 2), (3, 4)]), (2, [(2, 5), (3, 4)])]
    )
    def test_first_matches(self, extra: int, expected: list[tuple[int, int]]):
        t = _groups_done()
        t.start_playoffs(extra_players=[(f"G{i}", 0) for i in range(extra)])
        assert first_matches(t.playoff_bracket) == expected


FORMATS = [{}, {"third_place": True}, {"num_winners": 2}, {"double_elimination": True}, {"espejo": True}]


class TestReseed:
    @pytest.mark.parametrize("options", FORMATS)
    @pytest.mark.parametrize("extra", [1, 2, 3, 4])
    def test_rebuild_plays_to_the_end(self, options: dict, extra: int):
        t = _groups_done()
        t.start_playoffs(extra_players=[(f"G{i}", 0) for i in range(extra)], **options)
        labels = [(m.round_label, m.pair_index) for m in t.playoff_matches()]
        old_ids = {m.id for m in t.playoff_matches()}
        order = _ids(t)[::-1]
        t.reseed_playoffs({"main": order}, t.seeding_revision())
        assert _ids(t) == order
        assert [(m.round_label, m.pair_index) for m in t.playoff_matches()] == labels
        assert not old_ids & {m.id for m in t.playoff_matches()}
        on_court = [m.court.name for m in t.playoff_matches() if m.on_court]
        assert on_court and len(on_court) == len(set(on_court))
        while t.phase == GPPhase.PLAYOFFS:
            t.record_playoff_result(t.pending_playoff_matches()[0].id, (6, 3))
        assert len(t.winners()) == options.get("num_winners", 1)

    def test_split(self):
        t = _groups_done()
        t.start_playoffs(
            espejo_split=True, oro_player_ids=_rank_ids(t, 1, 2), plata_player_ids=_rank_ids(t, 3, 4), third_place=True
        )
        oro, plata = _ids(t, "oro")[::-1], _ids(t, "plata")
        with pytest.raises(ValueError):
            t.reseed_playoffs({"main": oro}, t.seeding_revision())
        with pytest.raises(ValueError):  # entries stay in their bracket
            t.reseed_playoffs({"oro": plata, "plata": oro}, t.seeding_revision())
        t.reseed_playoffs({"oro": oro, "plata": plata}, t.seeding_revision())
        assert _ids(t, "oro") == oro
        assert t.playoff_bracket.winners_bracket.third_place and not t.playoff_bracket.losers_bracket.third_place

    def test_returns_only_new_line_ups(self):
        t = _groups_done(n=16)
        t.start_playoffs(_rank_ids(t, 1, 2, 3, 4))
        order = _ids(t)
        order[0], order[1] = order[1], order[0]
        changed = t.reseed_playoffs({"main": order}, t.seeding_revision())
        assert len(changed) == 2

    def test_same_order_is_a_no_op(self):
        t = _groups_done()
        t.start_playoffs()
        revision = t.seeding_revision()
        assert t.reseed_playoffs({"main": _ids(t)}, revision) == []
        assert t.seeding_revision() == revision

    def test_overrides_and_comments(self):
        t = _groups_done()
        t.start_playoffs()
        semi_a, semi_b, final = t.playoff_matches()
        semi_a.format_override = MatchFormatOverride(mode=InputFormat.SETS)
        override = semi_a.format_override
        semi_a.comment, semi_b.comment, final.comment = "1 v 4", "2 v 3", "Trophy"
        order = _ids(t)
        # Seeds 1 and 4 swap sides: the same two entries still meet.
        order[0], order[3] = order[3], order[0]
        t.reseed_playoffs({"main": order}, t.seeding_revision())
        assert [m.comment for m in t.playoff_matches()] == ["1 v 4", "2 v 3", "Trophy"]
        assert t.playoff_matches()[0].format_override == override
        order[0], order[1] = order[1], order[0]
        t.reseed_playoffs({"main": order}, t.seeding_revision())
        assert [m.comment for m in t.playoff_matches()] == ["", "", "Trophy"]


class TestLock:
    def test_lifecycle(self):
        t = _groups_done()
        assert t.seeding_lock_reason() == "not_started"
        t.start_playoffs(double_elimination=True, extra_players=[("G", 0)])  # has automatic byes
        assert any(m.on_court for m in t.playoff_matches())
        assert t.seeding_lock_reason() is None
        match = t.pending_playoff_matches()[0]
        t.record_playoff_result(match.id, (6, 3))
        assert t.seeding_lock_reason() == "score"
        with pytest.raises(SeedingBlocked):
            t.reseed_playoffs({"main": _ids(t)[::-1]}, t.seeding_revision())
        t.clear_playoff_result(match.id)
        assert t.seeding_lock_reason() is None

    def test_parked_score_and_withdrawal_lock(self):
        t = _groups_done()
        t.start_playoffs()
        match = t.pending_playoff_matches()[0]
        match.format_review = True
        assert t.seeding_lock_reason() == "score"
        match.format_review = False
        t.withdraw(match.team1[0].id)
        assert t.seeding_lock_reason() == "withdrawal"

    def test_old_pickle(self):
        t = _groups_done()
        t.start_playoffs()
        t.__dict__.pop("playoff_externals")
        restored = pickle.loads(pickle.dumps(t))
        assert restored.playoff_externals == {} and restored.seeding_lock_reason() is None


@pytest.fixture()
def gp(client: TestClient, auth_headers: dict) -> str:
    """A tournament whose groups are finished (fixed teams, two groups of four)."""
    body = {
        "name": "Seeding",
        "player_names": [f"T{i}" for i in range(8)],
        "team_mode": True,
        "num_groups": 2,
        "court_names": ["C1", "C2"],
    }
    res = client.post("/api/tournaments/group-playoff", json=body, headers=auth_headers)
    assert res.status_code == 200, res.text
    tid = res.json()["id"]
    for matches in client.get(f"/api/tournaments/{tid}/gp/groups").json()["matches"].values():
        for m in matches:
            score = {"match_id": m["id"], "score1": 10, "score2": 4}
            assert (
                client.post(f"/api/tournaments/{tid}/gp/record-group", json=score, headers=auth_headers).status_code
                == 200
            )
    return tid


def _order(side: dict) -> list[list[str]]:
    return [[m["id"] for m in entry] for entry in side["entries"]]


class TestSeedingAPI:
    BODY = {
        "extra_participants": [{"name": " Guest ", "score": 50, "placeholder_id": "ext_1"}],
        "external_placement": "score",
    }

    def test_access(self, client: TestClient, gp: str, bob_headers: dict):
        base = f"/api/tournaments/{gp}/gp"
        calls = [
            ("POST", f"{base}/playoff-preview", {}),
            ("GET", f"{base}/playoff-seeding", None),
            ("PUT", f"{base}/playoff-seeding", {"seed_order": [["a"]], "expected_revision": "x"}),
        ]
        for method, url, body in calls:
            assert client.request(method, url, json=body).status_code == 401
            assert client.request(method, url, json=body, headers=bob_headers).status_code == 403

    def test_preview_start_reseed(self, client: TestClient, gp: str, auth_headers: dict, monkeypatch):
        from backend.api import routes_gp, routes_playoff_start

        notified: list[int] = []
        for routes in (routes_gp, routes_playoff_start):
            monkeypatch.setattr(routes, "notify_matches_ready", lambda tid, data, ms: notified.append(len(ms)))
        base = f"/api/tournaments/{gp}/gp"
        preview = client.post(f"{base}/playoff-preview", json=self.BODY, headers=auth_headers).json()
        (side,) = preview["sides"]
        (guest,) = side["entries"][0]
        assert (guest["id"], guest["name"], guest["external"], guest["score"]) == ("ext_1", "Guest", True, 50)
        assert client.get(f"{base}/status").json()["phase"] == "groups"

        order = _order(side)[::-1]
        body = {**self.BODY, "seed_order": order, "expected_standings": preview["standings_token"]}
        assert client.post(f"{base}/start-playoffs", json=body, headers=auth_headers).status_code == 200
        assert client.get(f"{base}/status").json()["seeding_editable"] is True
        assert client.post(f"{base}/start-playoffs", json=body, headers=auth_headers).status_code == 400

        seeding = client.get(f"{base}/playoff-seeding", headers=auth_headers).json()
        assert seeding["locked"] is None
        assert seeding["sides"][0]["entries"][-1][0]["name"] == "Guest"
        assert seeding["sides"][0]["entries"][-1][0]["score"] == 50
        old_match = client.get(f"{base}/playoffs").json()["pending"][0]

        new_order = _order(seeding["sides"][0])[::-1]
        put = {"seed_order": new_order, "expected_revision": seeding["revision"]}
        res = client.put(f"{base}/playoff-seeding", json=put, headers=auth_headers)
        assert res.status_code == 200, res.text
        assert _order(res.json()["sides"][0]) == new_order
        assert len(notified) == 2
        # The same request again is stale, and so is a score for a match that no longer exists.
        assert client.put(f"{base}/playoff-seeding", json=put, headers=auth_headers).status_code == 409
        score = {"match_id": old_match["id"], "score1": 6, "score2": 3}
        assert client.post(f"{base}/record-playoff", json=score, headers=auth_headers).status_code == 404

        # Survives a reload from the database.
        assert _REAL_SAVE_TOURNAMENT(gp) is True
        state_mod._tournaments.clear()
        state_mod._load_state()
        assert _order(client.get(f"{base}/playoff-seeding", headers=auth_headers).json()["sides"][0]) == new_order

        current = client.get(f"{base}/playoffs").json()["pending"][0]
        score["match_id"] = current["id"]
        assert client.post(f"{base}/record-playoff", json=score, headers=auth_headers).status_code == 200
        locked = client.get(f"{base}/playoff-seeding", headers=auth_headers).json()
        assert locked["locked"] == "score"
        assert client.get(f"{base}/status").json()["seeding_editable"] is False
        put = {"seed_order": new_order, "expected_revision": locked["revision"]}
        assert client.put(f"{base}/playoff-seeding", json=put, headers=auth_headers).status_code == 409

    def test_stale_standings(self, client: TestClient, gp: str, auth_headers: dict):
        base = f"/api/tournaments/{gp}/gp"
        token = client.post(f"{base}/playoff-preview", json={}, headers=auth_headers).json()["standings_token"]
        match = next(iter(client.get(f"{base}/groups").json()["matches"].values()))[0]
        edit = {"match_id": match["id"], "score1": 1, "score2": 12}
        assert client.post(f"{base}/record-group", json=edit, headers=auth_headers).status_code == 200
        res = client.post(f"{base}/start-playoffs", json={"expected_standings": token}, headers=auth_headers)
        assert res.status_code == 409
        assert client.get(f"{base}/status").json()["phase"] == "groups"

    @pytest.mark.parametrize(
        "body",
        [
            {"extra_participants": [{"name": "  "}]},
            {"oro_seed_order": [["a"]]},
            {"oro_seed_order": [["a"]], "plata_seed_order": [["b"]]},
            {"espejo_split": True, "seed_order": [["a"]]},
        ],
    )
    def test_schema_rejections(self, client: TestClient, gp: str, auth_headers: dict, body: dict):
        url = f"/api/tournaments/{gp}/gp/start-playoffs"
        assert client.post(url, json=body, headers=auth_headers).status_code == 422


def _mexicano_done(n: int = 8, *, team_mode: bool = False) -> MexicanoTournament:
    t = MexicanoTournament(
        [Player(name=f"M{i}") for i in range(n)],
        courts=[Court(name=f"Court {i}") for i in range(4)],
        total_points_per_match=24,
        num_rounds=2,
        team_mode=team_mode,
    )
    for _ in range(2):
        t.generate_next_round()
        for i, m in enumerate(t.pending_matches()):
            t.record_result(m.id, (13 + i, 11 - i))
    t.end_mexicano()
    return t


def _finish(t) -> None:
    while pending := t.pending_playoff_matches():
        t.record_playoff_result(pending[0].id, (6, 3))


class TestMexicano:
    def test_plan_changes_nothing(self):
        t = _mexicano_done()
        ids = [r["player_id"] for r in t.leaderboard()]
        t.standings_token()
        t.seed_info()
        before = pickle.dumps(t)
        t.plan_playoffs(ids[:4], [("A", 5), ("B", 90)], double_elimination=True)
        assert pickle.dumps(t) == before

    def test_external_is_placed_by_points(self):
        t = _mexicano_done(team_mode=True)
        rows = t.recommend_playoff_teams(4)
        score = rows[1]["playoff_points"] + 0.5
        t.start_planned_playoffs(t.plan_playoffs([r["player_id"] for r in rows], [("Guest", score), ("Last", 0)]))
        place = sum(r["playoff_points"] >= score for r in rows)
        assert _names(t)[place] == "Guest" and _names(t)[-1] == "Last"
        assert sorted(t.playoff_externals.values()) == [0, score]

    def test_neighbours_form_pairs(self):
        t = _mexicano_done()
        ids = [r["player_id"] for r in t.leaderboard()]
        t.start_planned_playoffs(t.plan_playoffs(ids[:3][::-1], [("Guest", 1000)]))
        assert {frozenset(e) for e in _ids(t)} >= {frozenset(ids[1:3])}
        with pytest.raises(RuntimeError, match="even number"):
            _mexicano_odd = _mexicano_done()
            _mexicano_odd.plan_playoffs([r["player_id"] for r in _mexicano_odd.leaderboard()][:5])

    @pytest.mark.parametrize(
        ("options", "winners"),
        [
            ({}, 1),
            ({"third_place": True}, 1),
            ({"num_winners": 2}, 2),
            ({"double_elimination": True}, 1),
            ({"espejo": True}, 1),
        ],
    )
    def test_every_format_finishes(self, options: dict, winners: int):
        t = _mexicano_done(team_mode=True)
        t.start_planned_playoffs(t.plan_playoffs([p.id for p in t.players], **options))
        _finish(t)
        assert t.phase == MexPhase.FINISHED and t.is_finished
        assert len(t.winners()) == winners
        assert (t.champion() is None) == (winners > 1)
        assert t.seeding_lock_reason() == "finished"

    def test_split_and_reseed(self):
        t = _mexicano_done(team_mode=True)
        ids = [r["player_id"] for r in t.leaderboard()]
        t.start_planned_playoffs(
            t.plan_playoffs(espejo_split=True, oro_player_ids=ids[:4], plata_player_ids=ids[4:], third_place=True)
        )
        sides = {"oro": _ids(t, "oro")[::-1], "plata": _ids(t, "plata")}
        t.reseed_playoffs(sides, t.seeding_revision())
        assert _ids(t, "oro") == sides["oro"]
        _finish(t)
        assert t.phase == MexPhase.FINISHED
        with pytest.raises(SeedingBlocked):
            t.reseed_playoffs(sides, t.seeding_revision())

    @pytest.mark.parametrize("extra", [{"num_winners": 2}, {"double_elimination": True}, {"espejo_split": False}])
    def test_split_options_do_not_mix(self, extra: dict):
        t = _mexicano_done(team_mode=True)
        ids = [p.id for p in t.players]
        options = {"espejo_split": True, "oro_player_ids": ids[:4], "plata_player_ids": ids[4:]}
        with pytest.raises((RuntimeError, ValueError)):
            t.plan_playoffs(**(options | extra))

    def test_failed_plan_registers_no_guest(self):
        t = _mexicano_done()
        known = set(t._player_map)
        with pytest.raises(ValueError):
            t.plan_playoffs([p.id for p in t.players], [("A", 1), ("B", 1)], seed_order=[["nobody"]])
        assert set(t._player_map) == known and t.phase == MexPhase.MEXICANO

    def test_removed_player_cannot_advance(self):
        t = _mexicano_done(9)
        gone = t.players.pop(0)
        t._removed_players.append(gone)
        with pytest.raises(KeyError):
            t.plan_playoffs([gone.id, *(p.id for p in t.players[:3])])

    def test_league_uses_table_points(self):
        t = MexicanoLeague(
            [Player(name=f"L{i}") for i in range(6)],
            courts=[Court(name="C1")],
            num_rounds=1,
            team_mode=True,
        )
        t.create_draft()
        t.publish()
        for m in t.pending_matches():
            t.record_result_sets(m.id, [(6, 3), (6, 3)])
        t.close_round()
        t.end_mexicano()
        rows = t.recommend_playoff_teams(4)
        assert [r["playoff_points"] for r in rows] == [3, 3, 3, 0]
        t.start_planned_playoffs(t.plan_playoffs([r["player_id"] for r in rows], [("Guest", 2)]))
        assert _names(t).index("Guest") == 3
        info = t.seed_info()
        assert info[rows[0]["player_id"]].points == 3
        _finish(t)
        assert t.is_finished and t.champion()


class TestDirectPlayoff:
    @pytest.mark.parametrize("options", [{}, {"double_elimination": True}, {"espejo": True}])
    def test_reseed_until_the_first_result(self, options: dict):
        teams = [[Player(name=f"T{i}")] for i in range(5)]
        t = PlayoffTournament(teams, courts=[Court(name="C1"), Court(name="C2")], **options)
        assert t.seeding_lock_reason() is None
        order = _bracket_ids(t)[::-1]
        t.reseed_playoffs({"main": order}, t.seeding_revision())
        assert [[p.id for p in team] for team in t.original_teams] == order
        assert all(m.court for m in t.pending_matches()[:2])
        t.record_result(t.pending_matches()[0].id, (6, 3))
        assert t.seeding_lock_reason() == "score"
        with pytest.raises(SeedingBlocked):
            t.reseed_playoffs({"main": order[::-1]}, t.seeding_revision())


def _bracket_ids(t: PlayoffTournament) -> list[list[str]]:
    return [[p.id for p in team] for team in bracket_sides(t.bracket)["main"].original_teams]


class TestOtherFormatsAPI:
    def test_mexicano(self, client: TestClient, auth_headers: dict):
        body = {
            "name": "Mex",
            "player_names": [f"P{i}" for i in range(8)],
            "court_names": ["C1", "C2"],
            "total_points_per_match": 24,
            "num_rounds": 1,
        }
        res = client.post("/api/tournaments/mexicano", json=body, headers=auth_headers)
        assert res.status_code == 200, res.text
        base = f"/api/tournaments/{res.json()['id']}/mex"
        assert client.post(f"{base}/next-round", json={}, headers=auth_headers).status_code == 200
        for m in client.get(f"{base}/matches").json()["current_matches"]:
            score = {"match_id": m["id"], "score1": 14, "score2": 10}
            assert client.post(f"{base}/record", json=score, headers=auth_headers).status_code == 200
        assert client.post(f"{base}/end", headers=auth_headers).status_code == 200
        rows = client.get(f"{base}/recommend-playoffs?n_teams=100").json()["recommended_teams"]
        ids = [r["player_id"] for r in rows]
        start = {
            "espejo_split": True,
            "oro_player_ids": ids[:4],
            "plata_player_ids": ids[4:7],
            "plata_extra_participants": [{"name": "Guest", "score": 99, "placeholder_id": "ext_1"}],
        }
        preview = client.post(f"{base}/playoff-preview", json=start, headers=auth_headers)
        assert preview.status_code == 200, preview.text
        oro, plata = preview.json()["sides"]
        assert oro["entries"][0][0]["points"] == rows[0]["playoff_points"]
        assert plata["entries"][0][0]["id"] == "ext_1"
        start |= {
            "oro_seed_order": _order(oro)[::-1],
            "plata_seed_order": _order(plata),
            "expected_standings": preview.json()["standings_token"],
        }
        assert client.post(f"{base}/start-playoffs", json=start, headers=auth_headers).status_code == 200
        status = client.get(f"{base}/status").json()
        assert status["espejo"] and status["espejo_split"] and status["seeding_editable"]
        assert status["double_elimination"] is False
        for side in ("winners", "losers"):
            assert client.get(f"{base}/playoffs-schema?side={side}&fmt=svg").status_code == 200
        pending = client.get(f"{base}/playoffs").json()["pending"]
        assert len(pending) == 2
        for m in pending:
            score = {"match_id": m["id"], "score1": 14, "score2": 10}
            assert client.post(f"{base}/record-playoff", json=score, headers=auth_headers).status_code == 200
        status = client.get(f"{base}/status").json()
        assert status["phase"] == "finished" and status["losers_champion"] and status["winners_champion"]

    def test_direct_playoff(self, client: TestClient, auth_headers: dict):
        body = {"name": "PO", "participant_names": [f"T{i}" for i in range(4)], "court_names": ["C1"]}
        res = client.post("/api/tournaments/playoff", json=body, headers=auth_headers)
        assert res.status_code == 200, res.text
        base = f"/api/tournaments/{res.json()['id']}/po"
        assert client.get(f"{base}/status").json()["seeding_editable"] is True
        seeding = client.get(f"{base}/playoff-seeding", headers=auth_headers).json()
        order = _order(seeding["sides"][0])[::-1]
        put = {"seed_order": order, "expected_revision": seeding["revision"]}
        res = client.put(f"{base}/playoff-seeding", json=put, headers=auth_headers)
        assert res.status_code == 200, res.text
        assert _order(res.json()["sides"][0]) == order
        # There is nothing to start, and another format's address does not fit.
        assert client.post(f"{base}/playoff-preview", json={}, headers=auth_headers).status_code == 422
        assert client.get(f"{base[:-2]}gp/playoff-seeding", headers=auth_headers).status_code == 404
