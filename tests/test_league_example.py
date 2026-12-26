"""Tests for the made-up league examples (``POST /api/explain/league``)."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from backend.api import routes_explain
from backend.api.db import get_db
from backend.tournaments.mexicano.league_example import build_league_example, build_participation_example

URL = "/api/explain/league"
TABLE_URL = "/api/explain/league/participation"


@pytest.fixture(autouse=True)
def _clear_example_cache():
    routes_explain._league_cache.clear()
    routes_explain._participation_example.cache_clear()


def _database_dump() -> list[str]:
    with get_db() as conn:
        return list(conn.iterdump())


class TestLeagueExample:
    # Averages over the fixed seeds.  A change of the matcher shows up here.
    @pytest.mark.parametrize(
        ("players", "rounds", "expected"),
        [(8, 6, [0.0, 0.2, 4.4]), (16, 8, [0.0, 0.6, 6.0]), (24, 8, [0.0, 0.4, 4.4])],
    )
    def test_average_rematches_of_the_quick_choices(self, players, rounds, expected):
        assert [build_league_example(players, rounds, c).rematches for c in (0, 25, 75)] == expected

    @pytest.mark.parametrize(("players", "rounds"), [(6, 5), (7, 7), (8, 7), (11, 11), (13, 2), (20, 6), (32, 3)])
    def test_no_rematch_at_balance_0_while_a_new_opponent_is_left(self, players, rounds):
        assert build_league_example(players, rounds, 0).rematches == 0

    @pytest.mark.parametrize(("players", "rounds"), [(6, 12), (8, 12)])
    def test_rematches_are_forced_in_a_long_small_league(self, players, rounds):
        assert build_league_example(players, rounds, 0).rematches > 0

    @pytest.mark.parametrize(("players", "rounds", "leagues"), [(20, 10, 5), (21, 10, 3), (32, 16, 3)])
    def test_large_leagues_average_fewer_runs(self, players, rounds, leagues):
        assert build_league_example(players, rounds, 25).leagues == leagues

    @pytest.mark.parametrize("players", [6, 7, 8])
    def test_season_of_one_player(self, players):
        result = build_league_example(players, 8, 50)
        assert [row.round for row in result.season] == list(range(1, 9))
        rests = [row for row in result.season if row.opponent is None]
        if players % 2:
            # The weakest player, who rests in round 1.
            assert result.player_level == players
            assert rests[0].round == 1
        else:
            assert result.player_level == players // 2
            assert not rests
        assert all(row.opponent != result.player for row in result.season)

    def test_same_result_in_another_process_and_no_global_random(self):
        code = (
            "import json\n"
            "from backend.tournaments.mexicano.league_example import build_league_example as b\n"
            "print(json.dumps([b(n, r, c).model_dump() for n, r in ((8, 6), (11, 9), (24, 8)) for c in (0, 75)]))\n"
        )
        cases = [(n, r, c) for n, r in ((8, 6), (11, 9), (24, 8)) for c in (0, 75)]
        state = random.getstate()
        here = [build_league_example(*case).model_dump() for case in cases]
        assert random.getstate() == state
        assert here == [build_league_example(*case).model_dump() for case in cases]
        for hash_seed in ("1", "2"):
            out = subprocess.run(
                [sys.executable, "-c", code],
                cwd=Path(__file__).resolve().parents[1],
                env=os.environ | {"PYTHONHASHSEED": hash_seed},
                capture_output=True,
                text=True,
                check=True,
            )
            assert json.loads(out.stdout) == here


class TestParticipationExample:
    def test_the_minimum_moves_the_absent_player_to_the_bottom(self):
        off, on = build_participation_example(0), build_participation_example(50)
        assert off.rows[0].player == off.absent
        assert off.rows[0].matches * 2 < max(row.matches for row in off.rows)
        assert on.rows[-1].player == on.absent
        assert not on.rows[-1].qualified
        assert all(row.qualified for row in on.rows[:-1])


class TestRoutes:
    @pytest.mark.parametrize("url", [URL, TABLE_URL])
    def test_requires_login(self, client, url):
        assert client.post(url, json={}).status_code == 401

    def test_leaves_tournaments_and_database_untouched(self, client, auth_headers):
        listed = client.get("/api/tournaments", headers=auth_headers).json()
        dump = _database_dump()
        state = random.getstate()

        for players, rounds in ((8, 6), (11, 4), (32, 2)):
            body = {"players": players, "rounds": rounds, "pairing_closeness": 25}
            response = client.post(URL, json=body, headers=auth_headers)
            assert response.json()["players"] == players
        assert client.post(TABLE_URL, json={"min_participation_pct": 50}, headers=auth_headers).status_code == 200

        assert random.getstate() == state
        assert client.get("/api/tournaments", headers=auth_headers).json() == listed
        assert _database_dump() == dump

    @pytest.mark.parametrize(
        "body",
        [
            '{"players": 5}',
            '{"players": 33}',
            '{"players": NaN}',
            '{"rounds": 1}',
            '{"rounds": 17}',
            '{"rounds": Infinity}',
            '{"pairing_closeness": NaN}',
            '{"pairing_closeness": 101}',
            '{"pairing_closeness": -1}',
            '{"extra": 1}',
        ],
    )
    def test_rejects_wrong_values(self, client, auth_headers, body):
        headers = auth_headers | {"Content-Type": "application/json"}
        assert client.post(URL, content=body, headers=headers).status_code == 422

    def test_table_rejects_non_finite(self, client, auth_headers):
        headers = auth_headers | {"Content-Type": "application/json"}
        response = client.post(TABLE_URL, content='{"min_participation_pct": -Infinity}', headers=headers)
        assert response.status_code == 422

    def test_rate_limit(self, client, auth_headers, monkeypatch):
        monkeypatch.setattr(routes_explain._league_rate_limiter, "_max_attempts", 2)
        statuses = [client.post(URL, json={}, headers=auth_headers).status_code for _ in range(3)]
        assert statuses == [200, 200, 429]

    def test_only_a_few_requests_wait_for_the_computation(self, client, auth_headers, monkeypatch):
        busy = threading.BoundedSemaphore(1)
        busy.acquire()
        cached = client.post(URL, json={"rounds": 2}, headers=auth_headers).json()
        monkeypatch.setattr(routes_explain, "_league_queue", busy)
        assert client.post(URL, json={"rounds": 3}, headers=auth_headers).status_code == 429
        # A cached league needs no turn.
        assert client.post(URL, json={"rounds": 2}, headers=auth_headers).json() == cached
