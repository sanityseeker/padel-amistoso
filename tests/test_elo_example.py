"""Tests for the ELO calculator (``POST /api/explain/elo``)."""

from __future__ import annotations

import pytest

from backend.api import routes_explain
from backend.api.db import get_db
from backend.api.elo_integration import elo_match_weight
from backend.models import Match, MatchStatus, Player, SetDecider
from backend.tournaments import MexicanoTournament
from backend.tournaments.elo import compute_match_elo_updates

URL = "/api/explain/elo"
SINGLES = {"rating": 1000, "matches_played": 30, "opponent_ratings": [1000]}
SETS_WIN = [[6, 2], [6, 2]]


@pytest.fixture(autouse=True)
def _clear_example_cache():
    routes_explain._elo_example.cache_clear()


def _sets(sets, **extra) -> dict:
    return SINGLES | {"score_format": "one_set" if len(sets) == 1 else "sets", "sets": sets} | extra


def _points(a: int, b: int, **extra) -> dict:
    return SINGLES | {"score_format": "points", "points": [a, b]} | extra


def _ask(client, body) -> dict:
    response = client.post(URL, json=body)
    assert response.status_code == 200, response.text
    return response.json()


class TestFormula:
    @pytest.mark.parametrize(
        ("sets", "delta"),
        [(SETS_WIN, 9), ([[6, 4], [3, 6], [7, 5]], 6), ([[4, 6], [6, 3], [5, 7]], -6), ([[2, 6], [2, 6]], -9)],
    )
    def test_equal_ratings(self, client, sets, delta):
        body = _ask(client, _sets(sets))
        assert round(body["delta"]) == delta
        assert body["rating_after"] == pytest.approx(1000 + body["delta"])

    def test_doubles_equals_the_engine_with_the_real_weight(self, client):
        tournament = MexicanoTournament(
            [Player(name=n, id=n) for n in "abcd"], [], total_points_per_match=32, num_rounds=0
        )
        match = Match(
            team1=[Player(name="a", id="a"), Player(name="b", id="b")],
            team2=[Player(name="c", id="c"), Player(name="d", id="d")],
            status=MatchStatus.COMPLETED,
            score=(20, 12),
        )
        expected = compute_match_elo_updates(
            match,
            {"a": 1100, "b": 900, "c": 1050, "d": 1000},
            {"a": 5, "b": 20, "c": 20, "d": 20},
            team_mode=True,
            weight=elo_match_weight({"tournament": tournament, "type": "mexicano"}, match),
        )[0]
        body = _ask(
            client,
            _points(20, 12, rating=1100, partner_rating=900, opponent_ratings=[1050, 1000], matches_played=5),
        )
        assert body["rating_after"] == pytest.approx(expected.elo_after)

    def test_match_tiebreak_counts_as_one_game(self, client):
        sets = [[6, 4], [3, 6], [10, 8]]
        match = Match(
            team1=[Player(name="a", id="a")],
            team2=[Player(name="b", id="b")],
            status=MatchStatus.COMPLETED,
            sets=[tuple(s) for s in sets],
            decider=SetDecider.MATCH_TIEBREAK,
            score=(11, 10),
        )
        expected = compute_match_elo_updates(match, {"a": 1000, "b": 1000}, {"a": 30, "b": 20}, team_mode=False)[0]
        assert _ask(client, _sets(sets))["rating_after"] == pytest.approx(expected.elo_after)

    @pytest.mark.parametrize(
        ("rating", "opponent", "score", "delta"),
        [(4000, 0, (17, 15), 1.0), (0, 4000, (15, 17), -1.0)],
    )
    def test_a_win_and_a_loss_move_at_least_one_point(self, client, rating, opponent, score, delta):
        body = _ask(client, _points(*score, rating=rating, opponent_ratings=[opponent]))
        assert body["delta"] == pytest.approx(delta)

    def test_a_draw_has_no_minimum(self, client):
        assert _ask(client, _points(16, 16))["delta"] == pytest.approx(0)
        assert _ask(client, _points(0, 0))["delta"] == pytest.approx(0)
        # The stronger side loses rating for a draw and the weaker side gains it.
        assert _ask(client, _points(16, 16, rating=1400))["delta"] < -1
        assert _ask(client, _points(16, 16, rating=600))["delta"] > 1
        assert -1 < _ask(client, _points(16, 16, rating=1001))["delta"] < 0


class TestAccessAndIsolation:
    def test_needs_no_login_and_touches_nothing(self, client):
        with get_db() as conn:
            before = list(conn.iterdump())
        _ask(client, _sets(SETS_WIN))
        with get_db() as conn:
            assert list(conn.iterdump()) == before

    def test_rate_limit(self, client, monkeypatch):
        monkeypatch.setattr(routes_explain._elo_rate_limiter, "_max_attempts", 2)
        statuses = [client.post(URL, json=_points(20, 12)).status_code for _ in range(3)]
        assert statuses == [200, 200, 429]

    @pytest.mark.parametrize(
        "body",
        [
            _points(20, 12, opponent_ratings=[1000, 1000]),
            _points(20, 12, partner_rating=1000),
            _points(20, 12, rating=4001),
            _points(20, 12, rating=-1),
            _points(20, 12, matches_played=10_001),
            _points(1001, 0),
            _points(20, 12, sets=[[6, 2]]),
            _points(20, 12, profile_id="p1"),
            SINGLES | {"score_format": "points"},
            _sets(SETS_WIN, points=[1, 2]),
            _sets([[6, 5]]),
            _sets([[6, 6]]),
            _sets([[100, 0]]),
            _sets([[6, 2], [2, 6]]),
            _sets([[6, 2], [6, 2], [6, 2]]),
            _sets([[6, 4], [3, 6], [10, 9]]),
            SINGLES | {"score_format": "sets", "sets": [[6, 2]]},
            SINGLES | {"score_format": "one_set", "sets": []},
            SINGLES | {"score_format": "sets", "sets": [[6, 2]] * 4},
        ],
    )
    def test_rejects(self, client, body):
        assert client.post(URL, json=body).status_code == 422

    @pytest.mark.parametrize("field", ["rating", "matches_played"])
    @pytest.mark.parametrize("value", ["NaN", "Infinity", "1e400"])
    def test_rejects_non_finite(self, client, field, value):
        body = f'{{"{field}": {value}, "opponent_ratings": [NaN], "score_format": "points", "points": [1, 2]}}'
        response = client.post(URL, content=body, headers={"Content-Type": "application/json"})
        assert response.status_code == 422
