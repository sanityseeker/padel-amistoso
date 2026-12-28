"""Pozo routes: who may do what, the guards on rounds and scores, and the ratings they keep."""

from __future__ import annotations

import pickle
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from backend.api import db as db_mod
from backend.api import routes_pozo, state as state_mod
from backend.api.elo_integration import elo_recalculate_tournament
from backend.api.helpers import _find_match_full
from backend.api.player_secret_store import extract_history_stats
from backend.auth.models import User, UserRole
from backend.auth.security import create_access_token, create_profile_token
from backend.auth.store import user_store
from backend.models import Sport, TournamentType
from backend.tournaments.pozo import PozoTournament

Headers = dict[str, str]

_NAMES = [f"P{n:02d}" for n in range(12)]
_BODY = {"name": "Friday", "player_names": _NAMES, "court_names": ["A", "B", "C"], "num_rounds": 4}


class Event(BaseModel):
    """A Pozo owned by alice, with everyone who may call a route."""

    tid: str
    owner: Headers
    co_editor: Headers
    other: Headers
    admin: Headers

    def url(self, path: str) -> str:
        return f"/api/tournaments/{self.tid}{path}"


def _headers(username: str) -> Headers:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _hub_headers(profile_id: str) -> Headers:
    return {"Authorization": f"Bearer {create_profile_token(profile_id)}"}


def _create(client: TestClient, **body: Any) -> Event:
    r = client.post("/api/tournaments/pozo", json={**_BODY, **body}, headers=_headers("alice"))
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    user_store._users["carol"] = User(username="carol", password_hash="x", role=UserRole.USER)
    r = client.post(f"/api/tournaments/{tid}/collaborators", json={"username": "carol"}, headers=_headers("alice"))
    assert r.status_code == 200, r.text
    return Event(
        tid=tid,
        owner=_headers("alice"),
        co_editor=_headers("carol"),
        other=_headers("bob"),
        admin=_headers("admin"),
    )


def _engine(ev: Event) -> PozoTournament:
    return state_mod._tournaments[ev.tid]["tournament"]


def _status(client: TestClient, ev: Event, headers: Headers | None = None) -> dict:
    r = client.get(ev.url("/pozo/status"), headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _matches(client: TestClient, ev: Event, headers: Headers | None = None) -> dict:
    r = client.get(ev.url("/pozo/matches"), headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _post(client: TestClient, ev: Event, path: str, body: dict | None = None, headers: Headers | None = None):
    return client.post(ev.url(path), json=body, headers=ev.owner if headers is None else headers)


def _next_round(client: TestClient, ev: Event) -> list[dict]:
    r = _post(client, ev, "/pozo/next-round", {"expected_round": _engine(ev).current_round})
    assert r.status_code == 200, r.text
    return _matches(client, ev, ev.owner)["current_matches"]


def _record(client: TestClient, ev: Event, mid: str, score=(4, 2), headers: Headers | None = None, path="record"):
    body = {"match_id": mid, "score1": score[0], "score2": score[1]}
    return _post(client, ev, f"/pozo/{path}", body, headers)


def _play_round(client: TestClient, ev: Event) -> list[dict]:
    matches = _next_round(client, ev)
    for m in matches:
        assert _record(client, ev, m["id"]).status_code == 200
    return matches


def _player(client: TestClient, ev: Event, pid: str) -> Headers:
    secrets = client.get(ev.url("/player-secrets"), headers=ev.owner).json()["players"]
    r = client.post(ev.url("/player-auth"), json={"passphrase": secrets[pid]["passphrase"]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _sides(client: TestClient, ev: Event, match: dict) -> tuple[Headers, Headers]:
    """A player of each side of *match*."""
    return _player(client, ev, match["team1_ids"][0]), _player(client, ev, match["team2_ids"][0])


def _require_confirmation(client: TestClient, ev: Event) -> None:
    r = client.patch(ev.url("/tv-settings"), json={"score_confirmation": "required"}, headers=ev.owner)
    assert r.status_code == 200


def _hide_schedule(client: TestClient, ev: Event) -> None:
    assert client.patch(ev.url("/tv-settings"), json={"hide_schedule": True}, headers=ev.owner).status_code == 200


def _to_playoffs(client: TestClient, ev: Event, courts: int = 2, rounds: int = 2) -> list[dict]:
    for _ in range(rounds):
        _play_round(client, ev)
    assert _post(client, ev, "/pozo/end").status_code == 200
    teams = _status(client, ev)["playoff_teams"][: 2 * courts]
    r = _post(client, ev, "/pozo/start-playoffs", {"advancing_player_ids": [p for team in teams for p in team]})
    assert r.status_code == 200, r.text
    return client.get(ev.url("/pozo/playoffs"), headers=ev.owner).json()["pending"]


# ── Creation ─────────────────────────────────────────────────────────────────


class TestCreate:
    def test_no_round_is_drawn(self, client: TestClient) -> None:
        ev = _create(client)
        status = _status(client, ev)
        assert (status["current_round"], status["phase"], status["started_at"]) == (0, "rounds", None)
        assert _matches(client, ev)["all_matches"] == []

    def test_match_ready_goes_by_push_and_the_rest_is_unchanged(self, client: TestClient) -> None:
        ev = _create(client)
        methods = client.get(ev.url("/email-settings"), headers=ev.owner).json()["methods"]
        assert methods["match_ready"] == "push"
        assert methods["score_review"] == "both"

    @pytest.mark.parametrize(("unit", "mode"), [("games", "sets"), ("points", "points")])
    def test_play_off_input_follows_the_unit(self, client: TestClient, unit: str, mode: str) -> None:
        ev = _create(client, unit=unit)
        tv = client.get(ev.url("/tv-settings")).json()
        assert tv["score_mode"]["pozo-playoff"] == mode

    def test_fixed_teams_share_the_result_and_log_in_alone(self, client: TestClient) -> None:
        teams = [_NAMES[i : i + 2] for i in range(0, 8, 2)]
        ev = _create(client, player_names=_NAMES[:8], team_mode=True, teams=teams, shuffle_every=2)
        status = _status(client, ev)
        assert status["shuffle_every"] == 0
        assert [p["name"] for p in status["players"]] == [" & ".join(t) for t in teams]
        match = _next_round(client, ev)[0]
        member = status["team_roster"][match["team1_ids"][0]][1]
        r = _record(client, ev, match["id"], headers=_player(client, ev, member))
        assert r.status_code == 200, r.text

    def test_one_against_one_needs_no_teams(self, client: TestClient) -> None:
        ev = _create(client, player_names=_NAMES[:4], team_mode=True, sport="tennis")
        match = _next_round(client, ev)[0]
        assert len(match["team1"]) == 1

    @pytest.mark.parametrize(
        "body",
        [
            {"court_names": ["A"]},
            {"player_names": _NAMES[:7]},
            {"num_rounds": 101},
            {"time_limit_minutes": 5},
            {"shuffle_every": -1},
            {"starting_pairs": [[_NAMES[0], "Nobody"]]},
        ],
    )
    def test_refused_settings_store_nothing(self, client: TestClient, body: dict) -> None:
        r = client.post("/api/tournaments/pozo", json={**_BODY, **body}, headers=_headers("alice"))
        assert r.status_code == 400, r.text
        assert state_mod._tournaments == {}

    def test_starting_pairs_and_ratings_decide_round_one(self, client: TestClient) -> None:
        names = _NAMES[:8]
        ev = _create(
            client,
            player_names=names,
            first_round="rating",
            starting_pairs=[[names[0], names[7]]],
            player_strengths={names[0]: 1900, names[7]: 1800},
        )
        status = _status(client, ev)
        assert (status["first_round"], status["starting_pairs"]) == ("rating", 1)
        assert set(_next_round(client, ev)[0]["team1"]) == {names[0], names[7]}

    def test_fixed_teams_start_by_the_strength_of_their_members(self, client: TestClient) -> None:
        teams = [_NAMES[i : i + 2] for i in range(0, 8, 2)]
        strengths = {name: 1000 + 100 * i for i, team in enumerate(teams) for name in team}
        ev = _create(
            client,
            player_names=_NAMES[:8],
            team_mode=True,
            teams=teams,
            first_round="rating",
            player_strengths=strengths,
        )
        top = _next_round(client, ev)[0]
        assert [top["team1"], top["team2"]] == [[" & ".join(teams[3])], [" & ".join(teams[2])]]

    def test_needs_an_account(self, client: TestClient) -> None:
        assert client.post("/api/tournaments/pozo", json=_BODY).status_code == 401


# ── Who may do what ──────────────────────────────────────────────────────────


def _ready_round(client: TestClient, ev: Event) -> None:
    _next_round(client, ev)


def _scored_round(client: TestClient, ev: Event) -> None:
    _play_round(client, ev)


def _ended(client: TestClient, ev: Event) -> None:
    _play_round(client, ev)
    assert _post(client, ev, "/pozo/end").status_code == 200


def _nothing(client: TestClient, ev: Event) -> None:
    return None


Request = Callable[[Event], tuple[str, str, dict | None]]

_ORGANIZER_ROUTES: dict[str, tuple[Callable[[TestClient, Event], None], Request]] = {
    "next-round": (_nothing, lambda ev: ("POST", "/pozo/next-round", {"expected_round": 0})),
    "undo-round": (_ready_round, lambda ev: ("POST", "/pozo/undo-round", {"expected_round": 1})),
    "redraw-round": (_ready_round, lambda ev: ("POST", "/pozo/redraw-round", {"expected_round": 1})),
    "walkover": (
        _ready_round,
        lambda ev: ("POST", f"/pozo/matches/{_engine(ev).rounds[0][0].id}/walkover", {"winner": 1}),
    ),
    "settings": (_nothing, lambda ev: ("PATCH", "/pozo/settings", {"num_rounds": 6})),
    "courts": (_nothing, lambda ev: ("PATCH", "/pozo/courts", {"court_names": ["X", "Y"]})),
    "end": (_scored_round, lambda ev: ("POST", "/pozo/end", None)),
    "undo-end": (_ended, lambda ev: ("POST", "/pozo/undo-end", None)),
    "finish": (_scored_round, lambda ev: ("POST", "/pozo/finish", None)),
    "start-playoffs": (
        _ended,
        lambda ev: (
            "POST",
            "/pozo/start-playoffs",
            {"advancing_player_ids": [p for team in _engine(ev).playoff_teams(1) for p in team]},
        ),
    ),
    "playoff-preview": (
        _ended,
        lambda ev: (
            "POST",
            "/pozo/playoff-preview",
            {"advancing_player_ids": [p for team in _engine(ev).playoff_teams(1) for p in team]},
        ),
    ),
    "playoff-seeding": (_ready_round, lambda ev: ("GET", "/pozo/playoff-seeding", None)),
    "set-playoff-seeding": (
        _nothing,
        lambda ev: ("PUT", "/pozo/playoff-seeding", {"seed_order": [["a", "b"]], "expected_revision": "x"}),
    ),
}


@pytest.mark.parametrize("route", _ORGANIZER_ROUTES)
def test_organizer_routes(client: TestClient, route: str) -> None:
    ev = _create(client)
    prepare, request = _ORGANIZER_ROUTES[route]
    prepare(client, ev)
    method, path, body = request(ev)
    engine = _engine(ev)
    before = pickle.dumps(engine)
    player = _player(client, ev, engine.players[0].id)

    for headers, expected in ((None, 401), (player, 401), (ev.other, 403)):
        r = client.request(method, ev.url(path), json=body, headers=headers)
        assert r.status_code == expected, (headers, r.text)
    assert pickle.dumps(engine) == before

    for headers in (ev.owner, ev.co_editor, ev.admin):
        state_mod._tournaments[ev.tid]["tournament"] = pickle.loads(before)
        r = client.request(method, ev.url(path), json=body, headers=headers)
        assert r.status_code not in (401, 403), r.text
        if route != "set-playoff-seeding":  # there is no bracket to reorder yet
            assert r.status_code == 200, r.text


@pytest.mark.parametrize("path", ["record", "record-playoff", "record-playoff-tennis"])
def test_score_routes(client: TestClient, path: str) -> None:
    ev = _create(client)
    if path == "record":
        first, second = _next_round(client, ev)[:2]
    else:
        first, second = _to_playoffs(client, ev)[:2]
    body = {"match_id": first["id"]}
    body |= {"sets": [[6, 4]]} if path.endswith("tennis") else {"score1": 6, "score2": 4}
    outsider = _player(client, ev, second["team1_ids"][0])
    engine = _engine(ev)
    before = pickle.dumps(engine)

    for headers in ({}, ev.other, outsider):
        assert _post(client, ev, f"/pozo/{path}", body, headers).status_code == 403
    assert pickle.dumps(engine) == before

    participant = _player(client, ev, first["team1_ids"][0])
    for headers in (participant, ev.owner, ev.co_editor, ev.admin):
        state_mod._tournaments[ev.tid]["tournament"] = pickle.loads(before)
        r = _post(client, ev, f"/pozo/{path}", body, headers)
        assert r.status_code == 200, r.text


def test_player_scoring_can_be_switched_off(client: TestClient) -> None:
    ev = _create(client)
    match = _next_round(client, ev)[0]
    assert (
        client.patch(ev.url("/tv-settings"), json={"allow_player_scoring": False}, headers=ev.owner).status_code == 200
    )
    player, _ = _sides(client, ev, match)
    assert _record(client, ev, match["id"], headers=player).status_code == 403


def test_a_token_of_another_event_is_refused(client: TestClient) -> None:
    ev, elsewhere = _create(client), _create(client)
    match = _next_round(client, ev)[0]
    foreign = _player(client, elsewhere, _engine(elsewhere).players[0].id)
    assert _record(client, ev, match["id"], headers=foreign).status_code == 403


def test_unknown_event_and_other_formats_are_not_found(client: TestClient) -> None:
    ev = _create(client)
    assert client.get("/api/tournaments/tm_nothing/pozo/status").status_code == 404
    assert client.get(ev.url("/mex/status")).status_code == 404
    assert _record(client, ev, "nothing").status_code == 404


# ── Anonymous reads ──────────────────────────────────────────────────────────


class TestReads:
    def test_a_private_event_is_read_by_link_and_not_listed(self, client: TestClient) -> None:
        ev = _create(client, public=False)
        _next_round(client, ev)
        assert len(_matches(client, ev)["current_matches"]) == 3
        assert client.get("/api/tournaments").json() == []

    def test_a_hidden_schedule_shows_only_what_was_played(self, client: TestClient) -> None:
        ev = _create(client, player_names=_NAMES[:10], court_names=["A", "B"])
        _play_round(client, ev)
        matches = _next_round(client, ev)
        assert _record(client, ev, matches[0]["id"]).status_code == 200
        _hide_schedule(client, ev)

        for headers in (None, ev.other):
            status = _status(client, ev, headers)
            assert status["round_players"] == {}
            assert status["resting"] == []
            assert status["return_position"] is None
            steps = [step for row in status["leaderboard"] for step in row["path"] if step["round"] == 2]
            assert {step["result"] for step in steps} == {"win", "loss"}
            assert len(steps) == 4
            data = _matches(client, ev, headers)
            assert data["current_matches"] == data["pending"] == []
            assert len(data["all_matches"]) == 3

        for headers in (ev.owner, ev.co_editor):
            status = _status(client, ev, headers)
            assert len(status["round_players"]) == 8
            assert len(status["resting"]) == 2
            assert len(_matches(client, ev, headers)["pending"]) == 1

    def test_hidden_play_offs(self, client: TestClient) -> None:
        ev = _create(client)
        _to_playoffs(client, ev, courts=1)
        _hide_schedule(client, ev)
        data = client.get(ev.url("/pozo/playoffs")).json()
        assert data["matches"] == data["pending"] == []
        assert client.get(ev.url("/pozo/playoffs-schema")).status_code == 404
        assert client.get(ev.url("/pozo/playoffs-schema?fmt=svg"), headers=ev.owner).status_code == 200

    def test_status_and_matches_say_where_everyone_is(self, client: TestClient) -> None:
        ev = _create(client)
        _play_round(client, ev)
        matches = _next_round(client, ev)
        status = _status(client, ev)
        assert [m["position"] for m in matches] == [1, 2, 3]
        assert status["round_shuffled"] is True
        for match in matches:
            for pid in match["team1_ids"] + match["team2_ids"]:
                row = status["round_players"][pid]
                assert row["position"] == match["position"]
                assert row["move"] in ("up", "down", "stay")
                assert row["from_position"] is not None
                assert row["new_partner"] is True

    def test_time_left_comes_from_the_server_clock(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        ev = _create(client, time_limit_minutes=30)
        now = [1_000_000.0]
        monkeypatch.setattr(routes_pozo.time, "time", lambda: now[0])
        assert _status(client, ev)["time_left_seconds"] is None
        _next_round(client, ev)
        now[0] += 600
        status = _status(client, ev)
        assert (status["started_at"], status["time_left_seconds"], status["end_due"]) == (1_000_000.0, 1200, False)
        now[0] += 1800
        assert _status(client, ev)["end_due"] is True


# ── Rounds ───────────────────────────────────────────────────────────────────


class TestRounds:
    @pytest.mark.parametrize("path", ["next-round", "undo-round", "redraw-round"])
    def test_a_stale_round_number_changes_nothing(self, client: TestClient, path: str) -> None:
        ev = _create(client)
        _next_round(client, ev)
        before = pickle.dumps(_engine(ev))
        for expected in (0, 2):
            assert _post(client, ev, f"/pozo/{path}", {"expected_round": expected}).status_code == 409
        assert pickle.dumps(_engine(ev)) == before

    def test_a_second_tap_on_next_round_is_refused(self, client: TestClient) -> None:
        ev = _create(client)
        body = {"expected_round": 0}
        assert _post(client, ev, "/pozo/next-round", body).status_code == 200
        assert _post(client, ev, "/pozo/next-round", body).status_code == 409
        assert _engine(ev).current_round == 1

    def test_a_refused_action_saves_nothing(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        ev = _create(client)
        match = _next_round(client, ev)[0]
        saved: list[str] = []

        async def spy(tid: str) -> bool:
            saved.append(tid)
            return True

        monkeypatch.setattr(routes_pozo, "save_tournament", spy)
        assert _post(client, ev, "/pozo/next-round", {"expected_round": 1}).status_code == 400
        assert _post(client, ev, "/pozo/end").status_code == 400
        assert _post(client, ev, "/pozo/finish").status_code == 400
        assert _record(client, ev, match["id"], (3, 3)).status_code == 400
        assert client.patch(ev.url("/pozo/courts"), json={"court_names": []}, headers=ev.owner).status_code == 400
        assert client.patch(ev.url("/pozo/settings"), json={"num_rounds": 500}, headers=ev.owner).status_code == 400
        assert saved == []

    def test_undo_stops_at_a_result(self, client: TestClient) -> None:
        ev = _create(client)
        match = _next_round(client, ev)[0]
        assert _status(client, ev)["can_undo_round"] is True
        _record(client, ev, match["id"])
        assert _status(client, ev)["can_undo_round"] is False
        assert _post(client, ev, "/pozo/undo-round", {"expected_round": 1}).status_code == 400

    def test_a_corrected_winner_offers_a_redraw(self, client: TestClient) -> None:
        ev = _create(client)
        first = _play_round(client, ev)[0]
        _next_round(client, ev)
        assert _record(client, ev, first["id"], (5, 1)).json()["next_round_can_be_redrawn"] is False
        r = _record(client, ev, first["id"], (1, 5))
        assert r.json()["next_round_can_be_redrawn"] is True
        # The status says it too, so a reloaded screen still offers the redraw.
        assert _status(client, ev)["redraw_due"] is True
        old = {m.id for m in _engine(ev).rounds[1]}
        r = _post(client, ev, "/pozo/redraw-round", {"expected_round": 2})
        assert r.status_code == 200, r.text
        assert _engine(ev).current_round == 2
        assert _status(client, ev)["redraw_due"] is False
        assert old.isdisjoint(m.id for m in _engine(ev).rounds[1])

    def test_the_first_round_table_names_the_courts(self, client: TestClient) -> None:
        ev = _create(client)
        assert {row["court"] for row in _status(client, ev)["leaderboard"]} == {None}
        matches = _next_round(client, ev)
        board = {row["player_id"]: row["court"] for row in _status(client, ev)["leaderboard"]}
        for match in matches:
            for pid in match["team1_ids"] + match["team2_ids"]:
                assert board[pid] == match["court"]
        _hide_schedule(client, ev)
        assert {row["court"] for row in _status(client, ev)["leaderboard"]} == {None}

    def test_save_reload_save(self, client: TestClient) -> None:
        ev = _create(client)
        _play_round(client, ev)
        once = pickle.loads(pickle.dumps(_engine(ev)))
        state_mod._tournaments[ev.tid]["tournament"] = once
        _play_round(client, ev)
        assert pickle.loads(pickle.dumps(once)).current_round == 2


class TestSettings:
    def test_only_the_sent_fields_change(self, client: TestClient) -> None:
        ev = _create(client, time_limit_minutes=60)
        r = client.patch(ev.url("/pozo/settings"), json={"shuffle_every": 3}, headers=ev.owner)
        assert r.json() == {"unit": "games", "num_rounds": 4, "time_limit_minutes": 60, "shuffle_every": 3}
        r = client.patch(ev.url("/pozo/settings"), json={"time_limit_minutes": None}, headers=ev.owner)
        assert r.json()["time_limit_minutes"] is None

    def test_unknown_field(self, client: TestClient) -> None:
        ev = _create(client)
        assert client.patch(ev.url("/pozo/settings"), json={"seed": 1}, headers=ev.owner).status_code == 422

    def test_the_unit_moves_the_play_off_input_and_changes_the_ratings(self, client: TestClient) -> None:
        ev = _create(client)
        assert client.patch(ev.url("/pozo/settings"), json={"unit": "points"}, headers=ev.owner).status_code == 200
        assert client.get(ev.url("/tv-settings")).json()["score_mode"]["pozo-playoff"] == "points"
        _play_round(client, ev)
        first = _engine(ev).rounds[0][0].team1[0].id

        def gain() -> float:
            board = _status(client, ev)["leaderboard"]
            return abs(next(row["elo"] for row in board if row["player_id"] == first) - 1000)

        in_points = gain()
        r = client.patch(ev.url("/pozo/settings"), json={"unit": "games"}, headers=ev.owner)
        assert r.status_code == 200
        assert client.get(ev.url("/tv-settings")).json()["score_mode"]["pozo-playoff"] == "sets"
        # The same score weighs more in games: the ratings are calculated again.
        assert gain() > in_points > 0


# ── Scores ───────────────────────────────────────────────────────────────────


class TestLadderScores:
    @pytest.mark.parametrize("score", [(0, 0), (3, 3), (100, 2)])
    def test_refused_scores(self, client: TestClient, score: tuple[int, int]) -> None:
        ev = _create(client)
        match = _next_round(client, ev)[0]
        assert _record(client, ev, match["id"], score).status_code == 400
        assert _find_match_full(_engine(ev), match["id"]).score is None

    def test_a_player_never_overwrites(self, client: TestClient) -> None:
        ev = _create(client)
        first, walked, third = _next_round(client, ev)
        players = [_sides(client, ev, m) for m in (first, walked, third)]
        assert _record(client, ev, first["id"], headers=players[0][0]).status_code == 200
        assert _post(client, ev, f"/pozo/matches/{walked['id']}/walkover", {"winner": 2}).status_code == 200
        _record(client, ev, third["id"])
        for match, (one, two) in zip((first, walked, third), players):
            for headers in (one, two):
                assert _record(client, ev, match["id"], (1, 4), headers).status_code == 409
        _next_round(client, ev)
        # An earlier round, even one whose score was taken away by the organizer's own hand.
        earlier = _find_match_full(_engine(ev), first["id"])
        earlier.score = None
        assert _record(client, ev, first["id"], (1, 4), players[0][0]).status_code == 409

    @pytest.mark.parametrize("action", ["accept", "accept-correction"])
    def test_a_player_cannot_settle_an_earlier_round(self, client: TestClient, action: str) -> None:
        ev = _create(client)
        match = _play_round(client, ev)[0]
        one, two = _sides(client, ev, match)
        _next_round(client, ev)
        earlier = _find_match_full(_engine(ev), match["id"])
        earlier.scored_by = match["team1_ids"][0]
        earlier.score_confirmed = False
        if action == "accept-correction":
            earlier.disputed, earlier.dispute_score = True, (1, 4)
        headers = two if action == "accept" else one
        assert _post(client, ev, f"/matches/{match['id']}/{action}", headers=headers).status_code == 409
        assert earlier.score == (4, 2)

    def test_replay_of_a_submission(self, client: TestClient) -> None:
        ev = _create(client)
        match = _next_round(client, ev)[0]
        one, _ = _sides(client, ev, match)
        body = {"match_id": match["id"], "score1": 4, "score2": 2, "submission_id": "abcdefgh1"}
        assert _post(client, ev, "/pozo/record", body, one).status_code == 200
        r = _post(client, ev, "/pozo/record", body, one)
        assert r.json()["replayed"] is True

    def test_pending_score_accept_and_dispute(self, client: TestClient) -> None:
        ev = _create(client)
        _require_confirmation(client, ev)
        matches = _next_round(client, ev)
        first, second = matches[0], matches[1]
        one, two = _sides(client, ev, first)
        three, four = _sides(client, ev, second)
        assert _record(client, ev, first["id"], (3, 3), one).status_code == 400
        assert _record(client, ev, first["id"], headers=one).status_code == 200
        engine_match = _find_match_full(_engine(ev), first["id"])
        assert engine_match.status == "in_progress"
        assert _status(client, ev)["leaderboard"][0]["wins"] == 0
        assert all(step["score"] is None for row in _status(client, ev)["leaderboard"] for step in row["path"])
        assert _post(client, ev, f"/matches/{first['id']}/accept", headers=one).status_code == 403
        assert _post(client, ev, f"/matches/{first['id']}/accept", headers=three).status_code == 403
        assert _post(client, ev, f"/matches/{first['id']}/accept", headers=two).status_code == 200
        assert engine_match.status == "completed"

        _record(client, ev, second["id"], headers=three)
        correct = f"/matches/{second['id']}/correct"
        level = {"match_id": second["id"], "score1": 2, "score2": 2}
        assert _post(client, ev, correct, level, four).status_code == 400
        assert _post(client, ev, correct, {**level, "score2": 4}, four).status_code == 200
        _record(client, ev, matches[2]["id"])
        r = _post(client, ev, "/pozo/next-round", {"expected_round": 1})
        assert r.status_code == 400
        assert _post(client, ev, f"/matches/{second['id']}/accept-correction", headers=three).status_code == 200
        assert _find_match_full(_engine(ev), second["id"]).score == (2, 4)
        assert _post(client, ev, "/pozo/next-round", {"expected_round": 1}).status_code == 200

    def test_an_open_dispute_blocks_the_round_and_the_end(self, client: TestClient) -> None:
        ev = _create(client)
        _require_confirmation(client, ev)
        matches = _next_round(client, ev)
        one, two = _sides(client, ev, matches[0])
        _record(client, ev, matches[0]["id"], headers=one)
        for m in matches[1:]:
            _record(client, ev, m["id"])
        assert _post(client, ev, f"/matches/{matches[0]['id']}/accept", headers=two).status_code == 200
        match = _find_match_full(_engine(ev), matches[0]["id"])
        match.disputed, match.dispute_score = True, (1, 4)

        assert _post(client, ev, "/pozo/next-round", {"expected_round": 1}).status_code == 400
        assert _post(client, ev, "/pozo/end").status_code == 400
        assert _post(client, ev, "/pozo/finish").status_code == 400

        resolve = f"/matches/{matches[0]['id']}/resolve-dispute"
        assert _post(client, ev, resolve, {"chosen": "correction"}, one).status_code == 401
        assert _post(client, ev, resolve, {"chosen": "correction"}, ev.other).status_code == 403
        assert _post(client, ev, resolve, {"chosen": "custom", "sets": [[6, 4]]}).status_code == 400
        assert _post(client, ev, resolve, {"chosen": "custom", "score1": 3, "score2": 3}).status_code == 400
        r = _post(client, ev, resolve, {"chosen": "correction"})
        assert r.json() == {"ok": True, "next_round_can_be_redrawn": False}
        assert match.score == (1, 4)
        assert _post(client, ev, "/pozo/end").status_code == 200

    def test_set_routes_refuse_a_ladder_match(self, client: TestClient) -> None:
        ev = _create(client)
        match = _next_round(client, ev)[0]
        one, two = _sides(client, ev, match)
        sets = {"match_id": match["id"], "sets": [[6, 4]]}
        assert _post(client, ev, f"/matches/{match['id']}/correct-tennis", sets, two).status_code == 400
        for override in ({"mode": "sets"}, {"points_target": 24}, None):
            r = client.patch(ev.url(f"/matches/{match['id']}/format"), json={"override": override}, headers=ev.owner)
            assert r.status_code == 400
        for path, body in (("record-playoff", {"score1": 6, "score2": 4}), ("record-playoff-tennis", sets)):
            r = _post(client, ev, f"/pozo/{path}", {"match_id": match["id"], **body}, one)
            assert r.status_code == 404
        engine_match = _find_match_full(_engine(ev), match["id"])
        assert (engine_match.score, engine_match.format_review, engine_match.format_override) == (None, False, None)

    def test_clear(self, client: TestClient) -> None:
        ev = _create(client)
        first = _play_round(client, ev)[0]
        walked = _next_round(client, ev)[0]
        _post(client, ev, f"/pozo/matches/{walked['id']}/walkover", {"winner": 1})
        one, _ = _sides(client, ev, walked)
        clear = f"/matches/{walked['id']}/clear"
        assert _post(client, ev, clear, headers=one).status_code == 401
        assert _post(client, ev, clear, headers=ev.other).status_code == 403
        assert _post(client, ev, f"/matches/{first['id']}/clear").status_code == 409
        assert _post(client, ev, clear).status_code == 200
        match = _find_match_full(_engine(ev), walked["id"])
        assert (match.score, match.walkover) == (None, False)


# ── End and play-offs ────────────────────────────────────────────────────────


class TestEnd:
    def test_finish_without_play_offs(self, client: TestClient) -> None:
        ev = _create(client)
        match = _play_round(client, ev)[0]
        ended = {"phase": "rounds", "rounds_ended": True}
        assert _post(client, ev, "/pozo/end").json() == {**ended, "ended_now": True}
        # A second call did not end them, so its caller must not take the end back.
        assert _post(client, ev, "/pozo/end").json() == {**ended, "ended_now": False}
        assert _post(client, ev, "/pozo/next-round", {"expected_round": 1}).status_code == 400
        assert _post(client, ev, "/pozo/undo-end").json()["rounds_ended"] is False
        assert _post(client, ev, "/pozo/finish").json() == {"phase": "finished", "is_finished": True}
        status = _status(client, ev)
        assert len(status["winners"][0]) == 2
        assert _post(client, ev, f"/matches/{match['id']}/clear").status_code == 409

    def test_play_offs_from_preview_to_champion(self, client: TestClient) -> None:
        ev = _create(client)
        for _ in range(2):
            _play_round(client, ev)
        _post(client, ev, "/pozo/end")
        status = _status(client, ev)
        assert status["playoff_court_choices"] == [1, 2]
        ids = [p for team in status["playoff_teams"][:4] for p in team]
        preview = _post(client, ev, "/pozo/playoff-preview", {"advancing_player_ids": ids}).json()
        assert len(preview["sides"][0]["entries"]) == 4
        stale = {"advancing_player_ids": ids, "expected_standings": "old"}
        assert _post(client, ev, "/pozo/start-playoffs", stale).status_code == 409
        outsiders = {"advancing_player_ids": ids, "extra_participants": [{"name": "Guest", "score": 1}]}
        assert _post(client, ev, "/pozo/start-playoffs", outsiders).status_code == 400
        r = _post(client, ev, "/pozo/start-playoffs", {**stale, "expected_standings": preview["standings_token"]})
        assert r.json() == {"phase": "playoffs"}

        seeding = client.get(ev.url("/pozo/playoff-seeding"), headers=ev.owner).json()
        order = [[m["id"] for m in team] for team in seeding["sides"][0]["entries"]]
        order[0], order[1] = order[1], order[0]
        body = {"seed_order": order, "expected_revision": seeding["revision"]}
        r = client.put(ev.url("/pozo/playoff-seeding"), json=body, headers=ev.owner)
        assert r.status_code == 200, r.text

        while pending := client.get(ev.url("/pozo/playoffs"), headers=ev.owner).json()["pending"]:
            r = _record(client, ev, pending[0]["id"], (16, 9), path="record-playoff")
            assert r.status_code == 200, r.text
        status = _status(client, ev)
        assert (status["phase"], status["is_finished"], len(status["champion"])) == ("finished", True, 2)

    def test_a_start_with_teams_a_correction_replaced_is_refused(self, client: TestClient) -> None:
        ev = _create(client)
        _play_round(client, ev)
        last = _play_round(client, ev)
        _post(client, ev, "/pozo/end")
        shown = _status(client, ev)["playoff_teams"][:2]
        _record(client, ev, last[0]["id"], (2, 4))  # another organizer, after the dialog opened
        fresh = _status(client, ev)["playoff_teams"][:2]
        assert {p for team in fresh for p in team} != {p for team in shown for p in team}

        def start(teams: list[list[str]]):
            body = {"advancing_player_ids": [p for team in teams for p in team], "seed_order": teams}
            return _post(client, ev, "/pozo/start-playoffs", body)

        r = start(shown)
        assert (r.status_code, r.json()["detail"]) == (409, "The teams changed; look at them again")
        assert _engine(ev).phase == "rounds"
        assert start(fresh).status_code == 200

    @pytest.mark.parametrize("pick", ["lower courts", "half a court", "other pairs"])
    def test_a_start_takes_the_teams_of_the_first_courts_only(self, client: TestClient, pick: str) -> None:
        ev = _create(client)
        _play_round(client, ev)
        _post(client, ev, "/pozo/end")
        teams = _status(client, ev)["playoff_teams"]
        (a, b), (c, d) = teams[:2]
        body = {
            "lower courts": {"advancing_player_ids": [p for team in teams[2:] for p in team]},
            "half a court": {"advancing_player_ids": [a, b]},
            "other pairs": {"advancing_player_ids": [a, b, c, d], "playoff_teams": [[a, c], [b, d]]},
        }[pick]
        assert _post(client, ev, "/pozo/start-playoffs", body).status_code == 409
        assert _engine(ev).phase == "rounds"

    def test_a_partner_who_left_is_replaced_and_the_old_teams_are_refused(self, client: TestClient) -> None:
        ev = _create(client, player_names=[f"P{i}" for i in range(9)])
        _play_round(client, ev)
        _post(client, ev, "/pozo/end")
        old = [p for team in _status(client, ev)["playoff_teams"][:2] for p in team]
        assert client.delete(ev.url(f"/players/{old[0]}"), headers=ev.owner).status_code == 200
        new = [p for team in _status(client, ev)["playoff_teams"][:2] for p in team]
        assert _post(client, ev, "/pozo/start-playoffs", {"advancing_player_ids": old}).status_code == 409
        assert _post(client, ev, "/pozo/start-playoffs", {"advancing_player_ids": new}).status_code == 200

    def test_the_organizer_may_change_the_seed_order(self, client: TestClient) -> None:
        ev = _create(client)
        _play_round(client, ev)
        _post(client, ev, "/pozo/end")
        teams = _status(client, ev)["playoff_teams"][:4]
        body = {"advancing_player_ids": [p for team in teams for p in team], "seed_order": teams[::-1]}
        assert _post(client, ev, "/pozo/start-playoffs", body).status_code == 200
        bracket = _engine(ev).playoff_bracket
        assert [[p.id for p in team] for team in bracket.original_teams] == teams[::-1]

    def test_the_last_round_keeps_its_winner_once_the_play_offs_run(self, client: TestClient) -> None:
        ev = _create(client)
        _to_playoffs(client, ev, courts=1)
        match = _engine(ev).rounds[-1][0]
        assert _record(client, ev, match.id, (2, 4)).status_code == 409
        assert _record(client, ev, match.id, (5, 2)).status_code == 200

    def test_a_player_score_in_the_other_format_waits_for_the_organizer(self, client: TestClient) -> None:
        ev = _create(client)  # games: play-offs in sets
        final = _to_playoffs(client, ev, courts=1)[0]
        one, _ = _sides(client, ev, final)
        r = _record(client, ev, final["id"], (16, 9), one, path="record-playoff")
        assert r.json() == {"ok": True, "review": True}
        assert _engine(ev).phase == "playoffs"
        assert _post(client, ev, f"/matches/{final['id']}/approve-review", headers=one).status_code == 401
        assert _post(client, ev, f"/matches/{final['id']}/approve-review").status_code == 200
        assert _engine(ev).phase == "finished"

    def test_lifecycle_actions_on_a_play_off_match(self, client: TestClient) -> None:
        ev = _create(client)
        _require_confirmation(client, ev)
        semi = _to_playoffs(client, ev, courts=2)[0]
        one, two = _sides(client, ev, semi)
        sets = {"match_id": semi["id"], "sets": [[6, 4]]}
        assert _post(client, ev, "/pozo/record-playoff-tennis", sets, one).status_code == 200
        # A play-off score counts at once, so there is nothing to accept or to dispute.
        score = {"match_id": semi["id"], "score1": 1, "score2": 6}
        for path, body in (("accept", None), ("correct", score), ("correct-tennis", sets)):
            assert _post(client, ev, f"/matches/{semi['id']}/{path}", body, two).status_code == 409
        assert _post(client, ev, f"/matches/{semi['id']}/resolve-dispute", {"chosen": "original"}).status_code == 409
        r = client.patch(
            ev.url(f"/matches/{semi['id']}/format"), json={"override": {"mode": "points"}}, headers=ev.owner
        )
        assert r.status_code == 200, r.text
        assert _post(client, ev, f"/matches/{semi['id']}/clear").status_code == 200
        assert _find_match_full(_engine(ev), semi["id"]).score is None

    def test_a_dispute_on_a_play_off_match_is_resolved_in_sets(self, client: TestClient) -> None:
        ev = _create(client)
        semi = _to_playoffs(client, ev, courts=2)[0]
        _record(client, ev, semi["id"], (10, 5), path="record-playoff")
        match = _find_match_full(_engine(ev), semi["id"])
        match.disputed = True
        r = _post(client, ev, f"/matches/{semi['id']}/resolve-dispute", {"chosen": "custom", "sets": [[6, 3]]})
        assert r.status_code == 200, r.text
        assert match.sets == [(6, 3)]

    def test_withdrawal_uses_the_play_off_stage(self, client: TestClient) -> None:
        ev = _create(client)
        final = _to_playoffs(client, ev, courts=1)[0]
        leaver = final["team1_ids"][0]
        preview = client.get(ev.url(f"/withdrawals/preview?player_id={leaver}"), headers=ev.owner).json()
        body = {"player_id": leaver, "expected_kind": preview["kind"], "walkover": {"sets": [[6, 0], [6, 0]]}}
        r = _post(client, ev, "/withdrawals", body)
        assert r.status_code == 200, r.text
        assert _find_match_full(_engine(ev), final["id"]).sets == [(0, 6), (0, 6)]


# ── Workspace ────────────────────────────────────────────────────────────────


def test_workspace_in_every_phase(client: TestClient) -> None:
    ev = _create(client)

    def workspace() -> dict:
        r = client.get(ev.url("/workspace"), headers=ev.owner)
        assert r.status_code == 200, r.text
        return r.json()

    data = workspace()
    assert (data["prefix"], data["path"], data["tournament"]["type"]) == ("pozo", "matches", "pozo")
    _to_playoffs(client, ev, courts=1)
    data = workspace()
    assert data["path"] == "playoffs"
    assert len(data["rounds"]["all_matches"]) == 6


# ── Ratings ──────────────────────────────────────────────────────────────────


def _ratings(ev: Event) -> tuple[list[dict], list[dict]]:
    """The rating log and the current ratings of the event."""
    with db_mod.get_db() as conn:
        log = conn.execute(
            "SELECT match_id, player_id, elo_before, elo_after, updated_at FROM player_elo_log"
            " WHERE tournament_id = ? AND is_manual = 0 ORDER BY match_id, player_id",
            (ev.tid,),
        ).fetchall()
        current = conn.execute(
            "SELECT player_id, elo_before, elo_after, matches_played FROM player_elo"
            " WHERE tournament_id = ? ORDER BY player_id",
            (ev.tid,),
        ).fetchall()
    return [dict(r) for r in log], [dict(r) for r in current]


def _assert_equal_to_a_rebuild(ev: Event) -> tuple[list[dict], list[dict]]:
    live = _ratings(ev)
    elo_recalculate_tournament(ev.tid)
    assert _ratings(ev) == live
    return live


class TestRatings:
    def _two_rounds(self, client: TestClient) -> tuple[Event, str]:
        ev = _create(client)
        first = _play_round(client, ev)[0]
        _play_round(client, ev)
        return ev, first["id"]

    def test_score_walkover_score(self, client: TestClient) -> None:
        ev, mid = self._two_rounds(client)
        start = _assert_equal_to_a_rebuild(ev)
        rated = [r for r in start[0] if r["match_id"] == mid]
        assert len(rated) == 4

        assert _post(client, ev, f"/pozo/matches/{mid}/walkover", {"winner": 1}).status_code == 200
        walked = _assert_equal_to_a_rebuild(ev)
        assert [r for r in walked[0] if r["match_id"] == mid] == []
        assert walked[1] != start[1]

        # The same score again goes back to its place in the order: everything is as before.
        assert _record(client, ev, mid).status_code == 200
        assert _assert_equal_to_a_rebuild(ev) == start

    def test_clear_takes_the_rating_back(self, client: TestClient) -> None:
        ev = _create(client)
        match = _next_round(client, ev)[0]
        _record(client, ev, match["id"])
        assert len(_ratings(ev)[0]) == 4
        assert _post(client, ev, f"/matches/{match['id']}/clear").status_code == 200
        assert _assert_equal_to_a_rebuild(ev)[0] == []

    def test_a_walkover_first_is_rated_once_it_gets_a_score(self, client: TestClient) -> None:
        ev = _create(client)
        match = _next_round(client, ev)[0]
        _post(client, ev, f"/pozo/matches/{match['id']}/walkover", {"winner": 1})
        assert _ratings(ev)[0] == []
        _record(client, ev, match["id"])
        assert len(_assert_equal_to_a_rebuild(ev)[0]) == 4

    def test_a_pending_score_is_rated_when_accepted(self, client: TestClient) -> None:
        ev = _create(client)
        _require_confirmation(client, ev)
        match = _next_round(client, ev)[0]
        one, two = _sides(client, ev, match)
        _record(client, ev, match["id"], headers=one)
        assert _ratings(ev)[0] == []
        _post(client, ev, f"/matches/{match['id']}/accept", headers=two)
        assert len(_assert_equal_to_a_rebuild(ev)[0]) == 4


# ── Every format ─────────────────────────────────────────────────────────────


class _Format(BaseModel):
    """How one format is created, and where its first open match is scored."""

    path: str
    body: dict
    record: str
    draw: str | None = None


_PADEL_8 = {"player_names": _NAMES[:8], "court_names": ["A", "B"], "sport": Sport.PADEL}

_FORMATS: dict[TournamentType, _Format] = {
    TournamentType.GROUP_PLAYOFF: _Format(
        path="group-playoff", body={**_PADEL_8, "num_groups": 2, "top_per_group": 2}, record="gp/record-group"
    ),
    TournamentType.PLAYOFF: _Format(
        path="playoff",
        body={"participant_names": _NAMES[:4], "court_names": ["A"], "team_mode": True},
        record="po/record",
    ),
    TournamentType.MEXICANO: _Format(path="mexicano", body=_PADEL_8, record="mex/record", draw="mex/next-round"),
    TournamentType.POZO: _Format(path="pozo", body=_PADEL_8, record="pozo/record", draw="pozo/next-round"),
}


def test_every_type_is_listed() -> None:
    assert set(_FORMATS) == set(TournamentType)


@pytest.mark.parametrize("kind", list(TournamentType))
def test_every_type_can_be_repeated_and_made_from_a_lobby(client: TestClient, kind: TournamentType) -> None:
    fmt = _FORMATS[kind]
    headers = _headers("alice")
    r = client.post(f"/api/tournaments/{fmt.path}", json={"name": "All", **fmt.body}, headers=headers)
    assert r.status_code == 200, r.text
    r = client.get(f"/api/tournaments/{r.json()['id']}/repeat-settings", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["type"] == kind
    # What the create form posts back: the settings, with players again.
    players = {key: fmt.body[key] for key in ("player_names", "participant_names") if key in fmt.body}
    settings = {key: value for key, value in r.json().items() if key != "league_config"}  # a league only
    again = client.post(f"/api/tournaments/{fmt.path}", json={**settings, **players}, headers=headers)
    assert again.status_code == 200, again.text
    assert state_mod._tournaments[again.json()["id"]]["type"] == kind

    r = client.post("/api/registrations", json={"name": "All"}, headers=headers)
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    for name in _NAMES[:8]:
        assert client.post(f"/api/registrations/{rid}/register", json={"player_name": name}).status_code == 200
    pairs = [_NAMES[i : i + 2] for i in range(0, 8, 2)]
    teams = {"team_mode": True, "teams": pairs} if kind == TournamentType.PLAYOFF else {}
    body = {"tournament_type": kind, "court_names": ["A", "B"], **teams}
    r = client.post(f"/api/registrations/{rid}/convert", json=body, headers=headers)
    assert r.status_code == 200, r.text
    assert state_mod._tournaments[r.json()["tournament_id"]]["type"] == kind


@pytest.mark.parametrize("kind", list(TournamentType))
def test_every_type_can_be_scored_cleared_and_opened(client: TestClient, kind: TournamentType) -> None:
    """A format that a switch on the type forgot fails here: scores, card, history, Hub path and match list."""
    fmt = _FORMATS[kind]
    headers = _headers("alice")
    r = client.post(f"/api/tournaments/{fmt.path}", json={"name": "All", **fmt.body}, headers=headers)
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    base = f"/api/tournaments/{tid}"
    if fmt.draw:
        assert client.post(f"{base}/{fmt.draw}", json={"expected_round": 0}, headers=headers).status_code == 200

    workspace = client.get(f"{base}/workspace", headers=headers)
    assert workspace.status_code == 200, workspace.text
    assert workspace.json()["type"] == kind

    t = state_mod._tournaments[tid]["tournament"]
    matches = [m for group in getattr(t, "groups", []) for m in group.matches]
    if kind == TournamentType.PLAYOFF:
        matches = t.pending_matches()
    elif not matches:
        matches = t.current_round_matches()
    match = matches[0]
    pid = match.team1[0].id
    secret = client.get(f"{base}/player-secrets", headers=headers).json()["players"][pid]
    login = client.post(f"{base}/player-auth", json={"passphrase": secret["passphrase"]}).json()
    player = {"Authorization": f"Bearer {login['access_token']}"}
    listed = client.get(f"{base}/player/opponents", headers=player)
    assert listed.status_code == 200, listed.text
    others = {p.id for p in match.team1 + match.team2} - {pid}
    assert others <= {o["player_id"] for o in listed.json()["opponents"] if o["match_id"] == match.id}
    with db_mod.get_db() as conn:
        conn.execute(
            "INSERT INTO player_profiles (id, passphrase, name, created_at) VALUES ('hub', 'hub-pp', 'Hub', '')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO player_secrets (tournament_id, player_id, player_name, passphrase, token, profile_id)"
            " VALUES (?, ?, 'P', 'x-pp', 'x-token', 'hub')",
            (tid, pid),
        )
    target = getattr(t, "total_points_per_match", None)
    score = (target - 10, 10) if target else (6, 3)
    body = {"match_id": match.id, "score1": score[0], "score2": score[1]}
    r = client.post(f"{base}/{fmt.record}", json=body, headers=headers)
    assert r.status_code == 200, r.text
    assert _find_match_full(t, match.id).score == score

    card = client.get(f"{base}/players/{pid}/public-card")
    assert card.status_code == 200, card.text
    assert [m["match_id"] for m in card.json()["recent_matches"]] == [match.id]
    assert card.json()["wins"] == int(score[0] > score[1])
    assert card.json()["type"] == kind  # it names the rounds stage on the card

    history = extract_history_stats(state_mod._tournaments[tid])[pid]
    assert (history["wins"], history["losses"]) == (int(score[0] > score[1]), int(score[0] < score[1]))

    path = client.get(f"/api/player-profile/tournament-path/{tid}/{pid}", headers=_hub_headers("hub"))
    if kind == TournamentType.PLAYOFF:
        assert path.status_code == 400  # a bracket has no round path
    else:
        assert path.status_code == 200, path.text
        assert [r["round_number"] for r in path.json()["rounds"] if r["played"]] == [1]

    r = client.post(f"{base}/matches/{match.id}/clear", headers=headers)
    assert r.status_code == 200, r.text
    assert _find_match_full(t, match.id).score is None


@pytest.mark.parametrize("path", ["/pozo/start-playoffs", "/pozo/playoff-preview"])
def test_a_finished_event_stays_finished(client: TestClient, path: str) -> None:
    ev = _create(client)
    _play_round(client, ev)
    ids = [pid for team in _engine(ev).playoff_teams(1) for pid in team]
    assert _post(client, ev, "/pozo/end").status_code == 200
    assert _post(client, ev, "/pozo/finish").status_code == 200

    r = client.post(ev.url(path), json={"advancing_player_ids": ids}, headers=ev.owner)

    assert r.status_code == 400
    assert r.json()["detail"] == "The tournament is finished"
    assert _engine(ev).phase == "finished"
    assert _engine(ev).playoff_bracket is None
