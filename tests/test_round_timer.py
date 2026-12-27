"""Tests for the round timer (``tournaments.round_timer``, routes_round_timer): Pozo only."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import backend.api.routes_pozo as pozo_mod
import backend.api.routes_round_timer as timer_mod
from backend.api import state
from backend.auth.security import create_player_token

_NAMES = [f"P{n:02d}" for n in range(8)]
_OFF = {"available": False, "state": "off", "minutes": None, "remaining_seconds": None, "run": None}
# conftest disables persistence; keep the real function for the save tests.
_REAL_SAVE_TOURNAMENT = state._save_tournament


class _Clock:
    now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """One clock for the timer and for the draw (``time`` of routes_pozo)."""
    fake = _Clock()
    monkeypatch.setattr(timer_mod, "_now", fake)
    monkeypatch.setattr(pozo_mod.time, "time", fake)
    return fake


def _create(client: TestClient, headers: dict, kind: str, **body: object) -> str:
    r = client.post(f"/api/tournaments/{kind}", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _post_round(client: TestClient, headers: dict, tid: str, path: str) -> None:
    current = state._tournaments[tid]["tournament"].current_round
    r = client.post(f"/api/tournaments/{tid}/pozo/{path}", json={"expected_round": current}, headers=headers)
    assert r.status_code == 200, r.text


def _pozo(client: TestClient, headers: dict, minutes: int | None = 10, draw: bool = True, **extra: object) -> str:
    tid = _create(
        client,
        headers,
        "pozo",
        name="Friday",
        player_names=_NAMES,
        court_names=["A", "B"],
        round_timer_minutes=minutes,
        **extra,
    )
    if draw:
        _post_round(client, headers, tid, "next-round")
    return tid


def _play(client: TestClient, headers: dict, tid: str) -> None:
    """Give every match of the current round a result."""
    matches = client.get(f"/api/tournaments/{tid}/pozo/matches", headers=headers).json()["current_matches"]
    for match in matches:
        r = client.post(
            f"/api/tournaments/{tid}/pozo/record",
            json={"match_id": match["id"], "score1": 4, "score2": 2},
            headers=headers,
        )
        assert r.status_code == 200, r.text


def _call(client: TestClient, headers: dict, tid: str, path: str, body: dict | None = None) -> None:
    r = client.post(f"/api/tournaments/{tid}/pozo/{path}", json=body, headers=headers)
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


def _ready(minutes: int) -> dict:
    return {"available": True, "state": "ready", "minutes": minutes, "remaining_seconds": minutes * 60, "run": None}


def _started_at(tid: str) -> float | None:
    return state._tournaments[tid]["tournament"].started_at


# ── The countdown ────────────────────────────────────────────────────────────


def test_all_transitions(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _pozo(client, auth_headers, minutes=None)
    assert _get(client, tid) == {
        "available": True,
        "state": "off",
        "minutes": None,
        "remaining_seconds": None,
        "run": None,
    }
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


# ── Creation ─────────────────────────────────────────────────────────────────


def test_the_minutes_of_the_create_form_are_ready_in_round_1(client: TestClient, auth_headers: dict) -> None:
    tid = _pozo(client, auth_headers, minutes=15, draw=False)
    assert _get(client, tid) == _OFF
    assert _post(client, auth_headers, tid, "start").status_code == 409
    _post_round(client, auth_headers, tid, "next-round")
    assert _get(client, tid) == _ready(15)


@pytest.mark.parametrize("minutes", [0, 181])
def test_minutes_out_of_range(client: TestClient, auth_headers: dict, minutes: int) -> None:
    body = {"name": "Friday", "player_names": _NAMES, "round_timer_minutes": minutes}
    assert client.post("/api/tournaments/pozo", json=body, headers=auth_headers).status_code == 422
    tid = _pozo(client, auth_headers)
    assert _post(client, auth_headers, tid, "reset", minutes).status_code == 422


# ── The start of the total time ──────────────────────────────────────────────


def test_the_first_start_starts_the_total_time(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _pozo(client, auth_headers, time_limit_minutes=60)
    assert _started_at(tid) is None
    clock.now += 100
    _do(client, auth_headers, tid, "reset", 12)
    _do(client, auth_headers, tid, "pause")
    assert _started_at(tid) is None
    _do(client, auth_headers, tid, "start")
    first = clock.now
    assert _started_at(tid) == first
    # Pauses, resets, later starts and switching off leave it.
    for action in ("pause", "start", "reset", "start", "off"):
        clock.now += 60
        _do(client, auth_headers, tid, action)
    assert _started_at(tid) == first
    status = client.get(f"/api/tournaments/{tid}/pozo/status").json()
    assert status["time_left_seconds"] == 3600 - 300


def test_without_a_timer_the_first_draw_starts_it(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _pozo(client, auth_headers, minutes=None)
    drawn = clock.now
    assert _started_at(tid) == drawn
    clock.now += 100
    _do(client, auth_headers, tid, "start", 10)
    assert _started_at(tid) == drawn


def test_switching_the_timer_off_before_the_first_start_starts_it(
    client: TestClient, auth_headers: dict, clock: _Clock
) -> None:
    tid = _pozo(client, auth_headers)
    clock.now += 100
    _do(client, auth_headers, tid, "off")
    assert _started_at(tid) == clock.now
    # Undoing round 1 takes the start back; without a timer the next draw gives it again.
    _post_round(client, auth_headers, tid, "undo-round")
    assert _started_at(tid) is None
    clock.now += 100
    _post_round(client, auth_headers, tid, "next-round")
    assert _started_at(tid) == clock.now


def test_round_two_starts_it_when_nobody_started_the_timer(
    client: TestClient, auth_headers: dict, clock: _Clock
) -> None:
    tid = _pozo(client, auth_headers)
    _play(client, auth_headers, tid)
    assert _started_at(tid) is None
    clock.now += 900
    _post_round(client, auth_headers, tid, "next-round")
    drawn = clock.now
    assert _started_at(tid) == drawn
    clock.now += 100
    _do(client, auth_headers, tid, "start")
    assert _started_at(tid) == drawn


# ── The old round does not go on counting ────────────────────────────────────


def test_a_new_round_shows_the_full_time(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _pozo(client, auth_headers)
    _do(client, auth_headers, tid, "start")
    clock.now += 60
    _play(client, auth_headers, tid)
    _post_round(client, auth_headers, tid, "next-round")
    assert _get(client, tid) == _ready(10)


@pytest.mark.parametrize("action", ["start", "pause"])
def test_an_undone_and_redrawn_round_is_not_timed(
    client: TestClient, auth_headers: dict, clock: _Clock, action: str
) -> None:
    """Undo keeps the round numbers, so the round key alone would bring the old countdown back."""
    tid = _pozo(client, auth_headers)
    _do(client, auth_headers, tid, "start")
    _play(client, auth_headers, tid)
    _post_round(client, auth_headers, tid, "next-round")
    _do(client, auth_headers, tid, "start")
    clock.now += 60
    _do(client, auth_headers, tid, action)
    _post_round(client, auth_headers, tid, "undo-round")
    assert _get(client, tid) == _ready(10)
    _post_round(client, auth_headers, tid, "next-round")
    assert _get(client, tid) == _ready(10)


def test_a_redraw_stops_the_countdown(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _pozo(client, auth_headers)
    _do(client, auth_headers, tid, "start")
    clock.now += 60
    _post_round(client, auth_headers, tid, "redraw-round")
    assert _get(client, tid) == _ready(10)


def test_the_end_of_the_rounds_stops_the_countdown(client: TestClient, auth_headers: dict, clock: _Clock) -> None:
    tid = _pozo(client, auth_headers)
    _do(client, auth_headers, tid, "start")
    _play(client, auth_headers, tid)
    _call(client, auth_headers, tid, "end")
    assert _get(client, tid) == _OFF
    assert _post(client, auth_headers, tid, "start").status_code == 409
    clock.now += 30
    _call(client, auth_headers, tid, "undo-end")
    assert _get(client, tid) == _ready(10)


@pytest.mark.parametrize("path", ["finish", "start-playoffs"])
def test_no_timer_after_the_rounds(client: TestClient, auth_headers: dict, clock: _Clock, path: str) -> None:
    tid = _pozo(client, auth_headers)
    _do(client, auth_headers, tid, "start")
    _play(client, auth_headers, tid)
    body = None
    if path == "start-playoffs":
        _call(client, auth_headers, tid, "end")
        teams = state._tournaments[tid]["tournament"].playoff_teams(1)
        body = {"advancing_player_ids": [p for team in teams for p in team]}
    _call(client, auth_headers, tid, path, body)
    assert _get(client, tid) == _OFF
    r = _post(client, auth_headers, tid, "start")
    assert r.status_code == 409
    assert r.json()["detail"] == "The round timer is not available now"


# ── Other formats ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["group-playoff", "mexicano", "league", "playoff"])
def test_other_formats_have_no_timer(client: TestClient, auth_headers: dict, kind: str) -> None:
    four = _NAMES[:4]
    if kind == "group-playoff":
        tid = _create(client, auth_headers, kind, player_names=_NAMES, num_groups=2, top_per_group=2, num_courts=2)
    elif kind == "playoff":
        tid = _create(client, auth_headers, kind, participant_names=four, court_names=["A"])
    elif kind == "mexicano":
        tid = _create(client, auth_headers, kind, player_names=four, court_names=["A"], num_rounds=2)
        assert client.post(f"/api/tournaments/{tid}/mex/next-round", headers=auth_headers).status_code == 200
    else:
        tid = _create(client, auth_headers, "mexicano", player_names=four, league=True)
        assert client.post(f"/api/tournaments/{tid}/mex/next-round", headers=auth_headers).status_code == 200
        assert client.post(f"/api/tournaments/{tid}/mex/rounds/1/publish", headers=auth_headers).status_code == 200
    assert _get(client, tid) == _OFF
    for action in ("start", "pause", "reset", "off"):
        assert _post(client, auth_headers, tid, action, 10).status_code == 409


# ── Storage, access and updates ──────────────────────────────────────────────


def test_survives_a_save_and_a_restart(
    client: TestClient, auth_headers: dict, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state, "_save_tournament", _REAL_SAVE_TOURNAMENT)
    tid = _pozo(client, auth_headers)
    _do(client, auth_headers, tid, "start")
    started = clock.now
    # Another save leaves the timer column alone.
    _play(client, auth_headers, tid)
    state._tournaments.clear()
    state._load_state()
    clock.now += 30
    assert _get(client, tid)["remaining_seconds"] == 570
    assert _started_at(tid) == started


def test_who_may_change_it(client: TestClient, auth_headers: dict, alice_headers: dict) -> None:
    tid = _pozo(client, auth_headers)
    url = f"/api/tournaments/{tid}/round-timer"
    player = {"Authorization": f"Bearer {create_player_token('someone', tid)}"}
    for action in ("start", "pause", "reset", "off"):
        body = {"action": action, "minutes": 10}
        assert client.post(url, json=body).status_code == 401
        assert client.post(url, json=body, headers=player).status_code == 401
        assert client.post(url, json=body, headers=alice_headers).status_code == 403
    assert _get(client, tid) == _ready(10)
    assert _started_at(tid) is None
    r = client.post(f"/api/tournaments/{tid}/collaborators", json={"username": "alice"}, headers=auth_headers)
    assert r.status_code in (200, 201), r.text
    assert client.post(url, json={"action": "start"}, headers=alice_headers).status_code == 200


def test_a_private_event_with_a_hidden_schedule_shows_only_the_time(client: TestClient, auth_headers: dict) -> None:
    """Like the TV page: whoever has the link reads the countdown, and it names no match or player."""
    tid = _pozo(client, auth_headers, public=False)
    r = client.patch(f"/api/tournaments/{tid}/tv-settings", json={"hide_schedule": True}, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert _get(client, tid) == _ready(10)


def test_version_goes_up_once_per_change(
    client: TestClient, auth_headers: dict, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state, "_save_tournament", _REAL_SAVE_TOURNAMENT)
    tid = _pozo(client, auth_headers)
    version = lambda: client.get(f"/api/tournaments/{tid}/version").json()["version"]  # noqa: E731
    before = version()
    # The first start saves the tournament too; still one step.
    _do(client, auth_headers, tid, "start")
    assert version() == before + 1
    _do(client, auth_headers, tid, "start")
    assert version() == before + 1
    _do(client, auth_headers, tid, "off")
    assert version() == before + 2
    _do(client, auth_headers, tid, "off")
    assert version() == before + 2


def test_unknown_tournament(client: TestClient, auth_headers: dict) -> None:
    assert client.get("/api/tournaments/nope/round-timer").status_code == 404
    assert _post(client, auth_headers, "nope", "off").status_code == 404


def test_each_started_countdown_has_its_own_id_that_pause_and_continue_keep(
    client: TestClient, auth_headers: dict, clock: _Clock
) -> None:
    tid = _pozo(client, auth_headers)
    assert _get(client, tid)["run"] is None

    first = _post(client, auth_headers, tid, "start").json()["run"]
    assert first
    _do(client, auth_headers, tid, "pause")
    assert _post(client, auth_headers, tid, "start").json()["run"] == first
    clock.now += 3600
    assert (_get(client, tid)["state"], _get(client, tid)["run"]) == ("finished", first)

    _do(client, auth_headers, tid, "reset")
    assert _post(client, auth_headers, tid, "start").json()["run"] not in (None, first)
