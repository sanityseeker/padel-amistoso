"""Tests for the round timer (``tournaments.round_timer``, routes_round_timer)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import backend.api.routes_round_timer as timer_mod
from backend.api import state
from backend.auth.security import create_player_token

_FOUR = ["Alice", "Bob", "Carol", "Dave"]
# conftest disables persistence; keep the real function for the restart test.
_REAL_SAVE_TOURNAMENT = state._save_tournament


class _Clock:
    now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(timer_mod, "_now", fake)
    return fake


def _create(client: TestClient, headers: dict, kind: str, **body: object) -> str:
    r = client.post(f"/api/tournaments/{kind}", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _mex(client: TestClient, headers: dict, start: bool = True, **extra: object) -> str:
    tid = _create(
        client,
        headers,
        "mexicano",
        player_names=_FOUR,
        court_names=["Court 1"],
        total_points_per_match=32,
        num_rounds=2,
        **extra,
    )
    if start:
        assert client.post(f"/api/tournaments/{tid}/mex/next-round", headers=headers).status_code == 200
    return tid


def _gp(client: TestClient, headers: dict) -> str:
    return _create(
        client,
        headers,
        "group-playoff",
        player_names=[*_FOUR, "Eve", "Frank", "Grace", "Hank"],
        num_groups=2,
        top_per_group=2,
        num_courts=2,
    )


def _play_round(client: TestClient, headers: dict, tid: str) -> None:
    for match in client.get(f"/api/tournaments/{tid}/mex/matches").json()["current_matches"]:
        r = client.post(
            f"/api/tournaments/{tid}/mex/record",
            json={"match_id": match["id"], "score1": 20, "score2": 12},
            headers=headers,
        )
        assert r.status_code == 200, r.text


def _get(client: TestClient, tid: str) -> dict:
    r = client.get(f"/api/tournaments/{tid}/round-timer")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def _post(client: TestClient, headers: dict, tid: str, action: str, minutes: int | None = None):
    body = {"action": action} if minutes is None else {"action": action, "minutes": minutes}
    return client.post(f"/api/tournaments/{tid}/round-timer", json=body, headers=headers)


def _do(client: TestClient, headers: dict, tid: str, action: str, minutes: int | None = None) -> tuple:
    r = _post(client, headers, tid, action, minutes)
    assert r.status_code == 200, r.text
    body = r.json()
    return body["state"], body["remaining_seconds"]


def test_all_transitions(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _mex(client, auth_headers)
    assert _get(client, tid) == {"available": True, "state": "off", "minutes": None, "remaining_seconds": None}
    assert _post(client, auth_headers, tid, "start").json()["detail"] == "Set the minutes first"
    assert _do(client, auth_headers, tid, "reset", 10) == ("ready", 600)
    assert _do(client, auth_headers, tid, "pause") == ("ready", 600)
    assert _do(client, auth_headers, tid, "start") == ("running", 600)
    clock.now += 100
    # A second start (double tap, second organizer) does not extend the round.
    assert _do(client, auth_headers, tid, "start", 90) == ("running", 500)
    assert _do(client, auth_headers, tid, "pause") == ("paused", 500)
    clock.now += 1000
    assert _get(client, tid)["remaining_seconds"] == 500
    assert _do(client, auth_headers, tid, "start") == ("running", 500)
    clock.now += 501
    assert _get(client, tid)["state"] == "finished"
    assert _do(client, auth_headers, tid, "pause") == ("finished", 0)
    assert _do(client, auth_headers, tid, "start") == ("running", 600)
    assert _do(client, auth_headers, tid, "reset", 12) == ("ready", 720)
    assert _do(client, auth_headers, tid, "off") == ("off", None)
    assert _do(client, auth_headers, tid, "start", 5) == ("running", 300)


def test_a_new_round_is_ready_with_the_full_time(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _mex(client, auth_headers)
    _do(client, auth_headers, tid, "start", 10)
    clock.now += 60
    _play_round(client, auth_headers, tid)
    assert client.post(f"/api/tournaments/{tid}/mex/next-round", headers=auth_headers).status_code == 200
    assert _get(client, tid) == {"available": True, "state": "ready", "minutes": 10, "remaining_seconds": 600}
    assert _do(client, auth_headers, tid, "start") == ("running", 600)


def test_group_stage_has_a_timer_and_play_offs_do_not(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _gp(client, auth_headers)
    assert _do(client, auth_headers, tid, "start", 20) == ("running", 1200)
    groups = client.get(f"/api/tournaments/{tid}/gp/groups", headers=auth_headers).json()
    for match in (m for ms in groups["matches"].values() for m in ms):
        client.post(
            f"/api/tournaments/{tid}/gp/record-group",
            json={"match_id": match["id"], "score1": 6, "score2": 3},
            headers=auth_headers,
        )
    r = client.post(f"/api/tournaments/{tid}/gp/start-playoffs", json={}, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert _get(client, tid) == {"available": False, "state": "off", "minutes": None, "remaining_seconds": None}
    assert _post(client, auth_headers, tid, "start").status_code == 409


@pytest.mark.parametrize("case", ["round-0", "league", "play-offs-format", "ended", "finished"])
def test_unavailable(client: TestClient, auth_headers: dict, case: str) -> None:
    if case == "play-offs-format":
        tid = _create(client, auth_headers, "playoff", participant_names=_FOUR, court_names=["Court 1"])
    elif case == "league":
        tid = _mex(client, auth_headers, league=True)
        assert client.post(f"/api/tournaments/{tid}/mex/rounds/1/publish", headers=auth_headers).status_code == 200
    else:
        tid = _mex(client, auth_headers, start=case != "round-0")
    if case in ("ended", "finished"):
        _play_round(client, auth_headers, tid)
        assert client.post(f"/api/tournaments/{tid}/mex/end", headers=auth_headers).status_code == 200
    if case == "finished":
        assert client.post(f"/api/tournaments/{tid}/mex/finish", headers=auth_headers).status_code == 200
    assert _get(client, tid)["available"] is False
    r = _post(client, auth_headers, tid, "start", 10)
    assert r.status_code == 409
    assert r.json()["detail"] == "The round timer is not available now"


def test_survives_a_save_and_a_restart(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _mex(client, auth_headers)
    _do(client, auth_headers, tid, "start", 10)
    # The upsert of a real save leaves the timer column alone.
    assert _REAL_SAVE_TOURNAMENT(tid) is True
    state._tournaments.clear()
    state._load_state()
    clock.now += 30
    assert _get(client, tid)["remaining_seconds"] == 570


def test_who_may_change_it(client: TestClient, auth_headers: dict, alice_headers: dict) -> None:
    tid = _mex(client, auth_headers)
    assert _get(client, tid)["available"] is True  # no login needed
    body = {"action": "start", "minutes": 10}
    url = f"/api/tournaments/{tid}/round-timer"
    assert client.post(url, json=body).status_code == 401
    player = {"Authorization": f"Bearer {create_player_token('someone', tid)}"}
    assert client.post(url, json=body, headers=player).status_code == 401
    assert client.post(url, json=body, headers=alice_headers).status_code == 403
    r = client.post(f"/api/tournaments/{tid}/collaborators", json={"username": "alice"}, headers=auth_headers)
    assert r.status_code in (200, 201), r.text
    assert client.post(url, json=body, headers=alice_headers).status_code == 200


def test_version_goes_up_once_per_change(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _mex(client, auth_headers)
    version = lambda: client.get(f"/api/tournaments/{tid}/version").json()["version"]  # noqa: E731
    before = version()
    _do(client, auth_headers, tid, "start", 10)
    assert version() == before + 1
    _do(client, auth_headers, tid, "start")
    assert version() == before + 1
    _do(client, auth_headers, tid, "off")
    assert version() == before + 2
    _do(client, auth_headers, tid, "off")
    assert version() == before + 2


@pytest.mark.parametrize("minutes", [0, 181])
def test_minutes_out_of_range(client: TestClient, auth_headers: dict, minutes: int) -> None:
    tid = _mex(client, auth_headers)
    assert _post(client, auth_headers, tid, "reset", minutes).status_code == 422


def test_unknown_tournament(client: TestClient, auth_headers: dict) -> None:
    assert client.get("/api/tournaments/nope/round-timer").status_code == 404
    assert _post(client, auth_headers, "nope", "off").status_code == 404
