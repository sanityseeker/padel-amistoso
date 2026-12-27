"""Tests for the stateless Mexicano example (``POST /api/explain/mexicano``)."""

from __future__ import annotations

import random

import pytest

from backend.api import routes_explain
from backend.api.db import get_db
from backend.models import Court, Player
from backend.tournaments import MexicanoTournament
from backend.tournaments.mexicano.example import build_mexicano_example

URL = "/api/explain/mexicano"
WINNING_MATTERS = {"win_bonus": 2, "loss_discount": 0.9}
SOCIAL_EVENING = {"skill_gap": 48, "teammate_repeat_weight": 3}


@pytest.fixture(autouse=True)
def _clear_example_cache():
    routes_explain._example.cache_clear()


def _explain(client, headers, **options) -> dict:
    response = client.post(URL, json=options, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _by_player(body: dict) -> dict[str, dict]:
    return {row["player"]: row for row in body["standings"]}


def _pairs(body: dict) -> set[frozenset[frozenset[str]]]:
    return {frozenset([frozenset(m["team1"]), frozenset(m["team2"])]) for m in body["next_round"]["matches"]}


def _database_dump() -> list[str]:
    with get_db() as conn:
        return list(conn.iterdump())


class TestAccessAndIsolation:
    def test_requires_login(self, client):
        assert client.post(URL, json={}).status_code == 401

    def test_leaves_tournaments_and_database_untouched(self, client, auth_headers):
        listed = client.get("/api/tournaments", headers=auth_headers).json()
        dump = _database_dump()

        for options in ({}, WINNING_MATTERS, SOCIAL_EVENING):
            _explain(client, auth_headers, **options)

        assert client.get("/api/tournaments", headers=auth_headers).json() == listed
        assert _database_dump() == dump

    def test_same_result_whatever_the_global_random_state(self):
        results = set()
        for seed in range(30):
            random.seed(seed)
            before = random.getstate()
            results.add(build_mexicano_example(SOCIAL_EVENING, (18, 14)).model_dump_json())
            assert random.getstate() == before
        assert len(results) == 1

    def test_rate_limit_is_per_user(self, client, auth_headers, alice_headers, monkeypatch):
        monkeypatch.setattr(routes_explain._rate_limiter, "_max_attempts", 2)
        for _ in range(2):
            _explain(client, auth_headers)
        assert client.post(URL, json={}, headers=auth_headers).status_code == 429
        _explain(client, alice_headers)


class TestValidation:
    @pytest.mark.parametrize(
        "options",
        [
            {"skill_gap": -1},
            {"win_bonus": -1},
            {"strength_weight": 1.1},
            {"loss_discount": -0.1},
            {"balance_tolerance": -0.1},
            {"teammate_repeat_weight": -1},
            {"opponent_repeat_weight": -1},
            {"repeat_decay": -1},
            {"partner_balance_weight": -1},
            {"strength_min_matches": -1},
            {"strength_win_factor": 1.1},
            {"strength_draw_factor": -0.1},
            {"strength_loss_factor": 1.1},
            {"sample_score": [18, 15]},
            {"sample_score": [33, -1]},
            {"sample_score": [32]},
        ],
    )
    def test_out_of_bounds(self, client, auth_headers, options):
        assert client.post(URL, json=options, headers=auth_headers).status_code == 422

    @pytest.mark.parametrize(
        "body",
        [
            '{"balance_tolerance": NaN}',
            '{"teammate_repeat_weight": Infinity}',
            '{"repeat_decay": 1e999}',
            '{"skill_gap": NaN}',
            '{"sample_score": [NaN, 14]}',
        ],
    )
    def test_non_finite_numbers(self, client, auth_headers, body):
        response = client.post(URL, content=body, headers=auth_headers | {"Content-Type": "application/json"})
        assert response.status_code == 422

    @pytest.mark.parametrize("value", [10**400, 1e308])
    def test_huge_values_do_not_break_the_engine(self, client, auth_headers, value):
        options = dict.fromkeys(
            ["balance_tolerance", "teammate_repeat_weight", "opponent_repeat_weight", "repeat_decay"], 1e308
        )
        options["partner_balance_weight"] = 1e308
        if isinstance(value, int):
            options |= {"skill_gap": value, "win_bonus": value, "strength_min_matches": value}
        _explain(client, auth_headers, **options)


class TestScenarios:
    def test_default_history_and_next_round(self, client, auth_headers):
        body = _explain(client, auth_headers)

        assert [row["rank"] for row in body["standings"]] == list(range(1, 9))
        assert body["sample"]["team1"] == ["Gala", "Diego"]
        assert body["sample"]["team2"] == ["Ana", "Carla"]
        assert body["sample"]["score"] == [18, 14]
        assert {p: c["final"] for p, c in body["sample"]["credits"].items()} == {
            "Gala": 18,
            "Diego": 18,
            "Ana": 14,
            "Carla": 14,
        }
        assert len(body["next_round"]["matches"]) == 2
        assert body["next_round"]["skill_gap_violations"] == 0

    def test_winning_matters(self, client, auth_headers):
        default = _by_player(_explain(client, auth_headers))
        wins = _by_player(_explain(client, auth_headers, **WINNING_MATTERS))

        assert (default["Beto"]["total"], default["Elena"]["total"]) == (64, 63)
        assert default["Beto"]["rank"] < default["Elena"]["rank"]
        assert (wins["Elena"]["total"], wins["Beto"]["total"]) == (65, 63)
        assert wins["Elena"]["rank"] < wins["Beto"]["rank"]

    def test_social_evening_narrows_the_partner_gap(self, client, auth_headers):
        default = _explain(client, auth_headers)
        social = _explain(client, auth_headers, **SOCIAL_EVENING)

        assert _pairs(social) != _pairs(default)
        assert max(m["partner_gap"] for m in default["next_round"]["matches"]) == 30
        assert max(m["partner_gap"] for m in social["next_round"]["matches"]) == 25

    @pytest.mark.parametrize(("weight", "credited"), [(0.5, 21), (1.0, 23)])
    def test_tough_opponents_raise_the_weaker_teams_points(self, client, auth_headers, weight, credited):
        body = _explain(client, auth_headers, strength_weight=weight, strength_min_matches=2)

        assert body["sample"]["credits"]["Gala"]["raw"] == 18
        assert body["sample"]["credits"]["Gala"]["final"] == credited


def _wide_partner_share(events: int, **options: float) -> float:
    """Share of teams whose partners are at least half the field apart in hidden true rank.

    Simulates 8-player, 6-round events, committing the recommended proposal each round.
    """
    wide = teams = 0
    for seed in range(events):
        rng = random.Random(seed)
        players = [Player(name=f"P{i}", id=f"P{i}") for i in range(8)]
        levels = [7 - i + rng.uniform(-0.5, 0.5) for i in range(8)]
        rng.shuffle(levels)
        skill = {p.id: level for p, level in zip(players, levels, strict=True)}
        rank = {pid: i for i, pid in enumerate(sorted(skill, key=lambda pid: -skill[pid]))}
        tournament = MexicanoTournament(players, [Court(name="1"), Court(name="2")], num_rounds=0, **options)
        tournament._rng = random.Random(seed)
        for _ in range(6):
            best = next(p for p in tournament.propose_pairings() if p["recommended"])
            for match in tournament.generate_next_round(best["option_id"]):
                for first, second in (match.team1, match.team2):
                    teams += 1
                    wide += abs(rank[first.id] - rank[second.id]) >= 4
                edge = sum(skill[p.id] for p in match.team1) - sum(skill[p.id] for p in match.team2)
                points = max(2, min(30, round(16 + 1.2 * edge + rng.uniform(-4, 4))))
                tournament.record_result(match.id, (points, 32 - points))
    return wide / teams


class TestWholeEvents:
    def test_social_evening_settings_give_fewer_lopsided_partnerships(self):
        # 14 events: the settings came out ahead in every one of 43 independent batches of this size.
        assert _wide_partner_share(14, **SOCIAL_EVENING) < _wide_partner_share(14)

    def test_everyone_rests_equally_often(self):
        names = [f"P{i}" for i in range(10)]
        tournament = MexicanoTournament(
            [Player(name=n, id=n) for n in names], [Court(name="1"), Court(name="2")], num_rounds=5
        )
        tournament._rng = random.Random(0)
        for _ in range(5):
            for match in tournament.generate_next_round():
                tournament.record_result(match.id, (18, 14))

        rests = [p.id for sitting in tournament.sit_outs for p in sitting]
        assert {name: rests.count(name) for name in names} == dict.fromkeys(names, 1)
