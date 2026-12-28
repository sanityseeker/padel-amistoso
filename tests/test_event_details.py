"""Date, time and place of lobbies and tournaments: conversion, storage, API, lists."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

import backend.api.db as db_mod
import backend.api.state as state_mod
from backend.api.event_time import (
    EventDetails,
    apply_event_patch,
    format_when,
    format_when_short,
    is_upcoming,
    normalize_time,
    starts_datetime,
)
from backend.api.schemas import EventDetailsIn

# conftest replaces the persistence function for each test; keep the real one.
from backend.api.state import _save_tournament as real_save_tournament

_EMPTY = {"starts_at": None, "ends_at": None, "timezone": None, "location": None}


def _future(days: int, hour: int = 18) -> str:
    """A wall-clock value *days* from today, as the browser sends it."""
    day = datetime.now(timezone.utc) + timedelta(days=days)
    return f"{day:%Y-%m-%d}T{hour:02d}:00"


def _details_of(payload: dict) -> dict:
    return {key: payload[key] for key in _EMPTY}


def _lobby(client, headers, **extra) -> str:
    res = client.post("/api/registrations", json={"name": "Friday Padel", **extra}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _join(client, rid: str, *names: str) -> None:
    for name in names:
        res = client.post(f"/api/registrations/{rid}/register", json={"player_name": name})
        assert res.status_code == 200, res.text


def _playoff(client, headers, **extra) -> str:
    body = {"name": "Cup", "participant_names": ["A", "B", "C", "D"], "team_mode": True, **extra}
    res = client.post("/api/tournaments/playoff", json=body, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


class TestTimeValues:
    def test_naive_time_is_wall_clock_in_the_zone_in_summer_and_winter(self) -> None:
        assert normalize_time(datetime(2026, 7, 10, 18, 0), "Europe/Madrid") == "2026-07-10T16:00:00Z"
        assert normalize_time(datetime(2026, 1, 10, 18, 0), "Europe/Madrid") == "2026-01-10T17:00:00Z"

    def test_value_with_offset_is_an_instant(self) -> None:
        aware = datetime.fromisoformat("2026-07-10T18:00:00+03:00")
        assert normalize_time(aware, "Europe/Madrid") == "2026-07-10T15:00:00Z"

    def test_skipped_and_repeated_hours_are_accepted(self) -> None:
        assert normalize_time(datetime(2026, 3, 29, 2, 30), "Europe/Madrid") == "2026-03-29T01:30:00Z"
        assert normalize_time(datetime(2026, 10, 25, 2, 30), "Europe/Madrid") == "2026-10-25T00:30:00Z"

    @pytest.mark.parametrize("name", ["Europe", "../x", "", "Mars/Base"])
    def test_bad_zone_is_a_400(self, name: str) -> None:
        with pytest.raises(HTTPException) as err:
            normalize_time(datetime(2026, 7, 10, 18, 0), name)
        assert err.value.status_code == 400
        assert err.value.detail == "Unknown time zone"

    @pytest.mark.parametrize("year", [1, 1999, 2101, 9999])
    def test_year_outside_the_range_is_a_400(self, year: int) -> None:
        with pytest.raises(HTTPException):
            normalize_time(datetime(year, 1, 1, 12, 0), "UTC")

    @pytest.mark.parametrize(
        "body",
        [
            {"starts_at": "2026-07-10T18:00", "ends_at": "2026-07-10T18:00"},
            {"starts_at": "2026-07-10T18:00", "ends_at": "2026-07-10T17:00"},
            {"ends_at": "2026-07-10T17:00"},
        ],
    )
    def test_bad_combinations(self, body: dict) -> None:
        with pytest.raises(HTTPException) as err:
            apply_event_patch(EventDetails(), EventDetailsIn(**body))
        assert err.value.status_code == 400

    def test_patch_absent_null_and_value(self) -> None:
        current = apply_event_patch(
            EventDetails(),
            EventDetailsIn(
                starts_at="2026-07-10T18:00",
                ends_at="2026-07-10T20:00",
                timezone="Europe/Madrid",
                location="Court 3",
            ),
        )
        assert apply_event_patch(current, EventDetailsIn()) == current
        assert apply_event_patch(current, EventDetailsIn(location=None)).location is None
        assert apply_event_patch(current, EventDetailsIn(ends_at=None)).ends_at is None
        cleared = apply_event_patch(current, EventDetailsIn(starts_at=None))
        assert cleared == EventDetails(location="Court 3")
        # A zone alone changes only the display zone.
        moved = apply_event_patch(current, EventDetailsIn(timezone="America/New_York"))
        assert (moved.starts_at, moved.timezone) == (current.starts_at, "America/New_York")

    def test_location_is_one_clean_line(self) -> None:
        assert EventDetailsIn(location="  Club\n\tNorte\x00 ").location == "Club Norte"
        assert EventDetailsIn(location=" \n ").location is None

    def test_upcoming_and_bad_stored_value(self) -> None:
        now = datetime(2026, 7, 1, tzinfo=timezone.utc)
        assert is_upcoming(EventDetails(starts_at="2026-07-02T00:00:00Z"), now)
        assert not is_upcoming(EventDetails(starts_at="2026-06-30T00:00:00Z"), now)
        assert starts_datetime(EventDetails(starts_at="nonsense")) is None
        assert format_when(EventDetails(starts_at="nonsense"), "en") == ""

    def test_formatting_in_the_event_zone(self) -> None:
        details = EventDetails(
            starts_at="2026-10-10T16:00:00Z", ends_at="2026-10-10T19:00:00Z", timezone="Europe/Madrid"
        )
        assert format_when(details, "en") == "Saturday 10 October 2026, 18:00–21:00"
        assert format_when(details, "es") == "sábado 10 de octubre de 2026, 18:00–21:00"
        assert format_when(details, "ru") == "суббота, 10 октября 2026, 18:00–21:00"
        assert format_when_short(details, "en") == "Sat 10 Oct 2026, 18:00"
        overnight = details.model_copy(update={"ends_at": "2026-10-11T10:00:00Z"})
        assert format_when(overnight, "en") == ("Saturday 10 October 2026, 18:00 – Sunday 11 October 2026, 12:00")


class TestLobbyApi:
    def test_create_patch_and_read(self, client, auth_headers) -> None:
        rid = _lobby(
            client,
            auth_headers,
            starts_at="2030-07-10T18:00",
            ends_at="2030-07-10T20:00",
            timezone="Europe/Madrid",
            location="Club Norte",
        )
        expected = {
            "starts_at": "2030-07-10T16:00:00Z",
            "ends_at": "2030-07-10T18:00:00Z",
            "timezone": "Europe/Madrid",
            "location": "Club Norte",
        }
        assert _details_of(client.get(f"/api/registrations/{rid}", headers=auth_headers).json()) == expected
        assert _details_of(client.get(f"/api/registrations/{rid}/public").json()) == expected
        [row] = client.get("/api/registrations", headers=auth_headers).json()
        assert _details_of(row) == expected

        url = f"/api/registrations/{rid}"
        assert client.patch(url, json={"name": "New"}, headers=auth_headers).status_code == 200
        assert _details_of(client.get(f"{url}/public").json()) == expected
        client.patch(url, json={"location": None}, headers=auth_headers)
        assert client.get(f"{url}/public").json()["location"] is None
        client.patch(url, json={"starts_at": None}, headers=auth_headers)
        assert _details_of(client.get(f"{url}/public").json()) == _EMPTY

    def test_bad_date_is_refused_and_nothing_is_stored(self, client, auth_headers) -> None:
        res = client.post(
            "/api/registrations",
            json={"name": "x", "starts_at": "2030-07-10T18:00", "timezone": "Europe"},
            headers=auth_headers,
        )
        assert res.status_code == 400
        assert client.get("/api/registrations", headers=auth_headers).json() == []

    def test_default_zone_for_a_caller_that_sends_none(self, client, auth_headers, monkeypatch) -> None:
        monkeypatch.setattr("backend.config.DEFAULT_TIMEZONE", "Europe/Madrid")
        rid = _lobby(client, auth_headers, starts_at="2030-07-10T18:00")
        data = client.get(f"/api/registrations/{rid}/public").json()
        assert (data["starts_at"], data["timezone"]) == ("2030-07-10T16:00:00Z", "Europe/Madrid")


class TestConversion:
    def test_copy_override_and_two_tournaments(self, client, auth_headers) -> None:
        rid = _lobby(
            client, auth_headers, starts_at="2030-07-10T18:00", timezone="Europe/Madrid", location="Club Norte"
        )
        _join(client, rid, "Ana", "Ben", "Cleo", "Dan")
        url = f"/api/registrations/{rid}/convert"
        body = {"tournament_type": "playoff", "player_names": ["Ana", "Ben", "Cleo", "Dan"], "team_mode": True}
        first = client.post(url, json=body, headers=auth_headers).json()["tournament_id"]
        second = client.post(
            url,
            json={**body, "tournament_type": "mexicano", "team_mode": False, "starts_at": "2030-07-11T09:00"},
            headers=auth_headers,
        ).json()["tournament_id"]
        third = client.post(
            url,
            json={**body, "tournament_type": "group_playoff", "team_mode": False, "num_groups": 1},
            headers=auth_headers,
        ).json()["tournament_id"]

        client.patch(
            f"/api/registrations/{rid}",
            json={"starts_at": "2031-01-01T10:00", "location": "Elsewhere"},
            headers=auth_headers,
        )
        meta = {tid: client.get(f"/api/tournaments/{tid}/meta").json() for tid in (first, second, third)}
        for tid in (first, third):
            assert meta[tid]["starts_at"] == "2030-07-10T16:00:00Z"
        assert meta[second]["starts_at"] == "2030-07-11T07:00:00Z"
        assert all(m["location"] == "Club Norte" for m in meta.values())

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("group-playoff", {"player_names": ["A", "B", "C", "D"], "num_groups": 1}),
            ("mexicano", {"player_names": ["A", "B", "C", "D"]}),
            ("playoff", {"participant_names": ["A", "B", "C", "D"], "team_mode": True}),
        ],
    )
    def test_direct_creation_stores_the_details(self, client, auth_headers, path: str, body: dict) -> None:
        res = client.post(
            f"/api/tournaments/{path}",
            json={**body, "name": "Cup", "starts_at": "2030-01-10T18:00", "timezone": "Europe/Madrid"},
            headers=auth_headers,
        )
        assert res.status_code == 200, res.text
        [row] = client.get("/api/tournaments", headers=auth_headers).json()
        assert (row["starts_at"], row["timezone"]) == ("2030-01-10T17:00:00Z", "Europe/Madrid")


class TestTournamentEdit:
    def test_patch_reaches_meta_list_and_workspace(self, client, auth_headers) -> None:
        tid = _playoff(client, auth_headers)
        res = client.patch(
            f"/api/tournaments/{tid}/event-details",
            json={"starts_at": "2030-07-10T18:00", "timezone": "Europe/Madrid", "location": "Hall"},
            headers=auth_headers,
        )
        assert res.status_code == 200
        expected = {**_EMPTY, "starts_at": "2030-07-10T16:00:00Z", "timezone": "Europe/Madrid", "location": "Hall"}
        assert res.json() == expected
        assert _details_of(client.get(f"/api/tournaments/{tid}/meta").json()) == expected
        workspace = client.get(f"/api/tournaments/{tid}/workspace", headers=auth_headers).json()
        assert _details_of(workspace["tournament"]) == expected

    def test_only_an_editor_may_change_it(self, client, auth_headers, bob_headers) -> None:
        tid = _playoff(client, auth_headers)
        url = f"/api/tournaments/{tid}/event-details"
        assert client.patch(url, json={"location": "x"}, headers=bob_headers).status_code == 403
        assert client.patch(url, json={"location": "x"}).status_code == 401
        missing = client.patch("/api/tournaments/nope/event-details", json={}, headers=auth_headers)
        assert missing.status_code == 404


class TestStorage:
    def test_migration_of_a_database_without_the_columns(self, tmp_path, monkeypatch) -> None:
        path = tmp_path / "old.db"
        monkeypatch.setattr(db_mod, "DB_PATH", path)
        db_mod.close_thread_db()
        db_mod.init_db()
        added = ("starts_at", "ends_at", "timezone", "location")
        with sqlite3.connect(path) as conn:
            for table in ("tournaments", "registrations"):
                for column in added + (("max_players",) if table == "registrations" else ()):
                    conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        db_mod.init_db()
        db_mod.init_db()
        with sqlite3.connect(path) as conn:
            tournaments = {r[1] for r in conn.execute("PRAGMA table_info(tournaments)")}
            registrations = {r[1] for r in conn.execute("PRAGMA table_info(registrations)")}
        assert set(added) <= tournaments
        assert set(added) | {"max_players"} <= registrations
        db_mod.close_thread_db()

    def test_save_and_load_round_trip_and_an_old_row(self, client, auth_headers, monkeypatch) -> None:
        monkeypatch.setattr(state_mod, "_save_tournament", real_save_tournament)
        monkeypatch.setattr("backend.api.helpers._save_tournament", real_save_tournament)
        dated = _playoff(client, auth_headers, starts_at="2030-07-10T18:00", timezone="Europe/Madrid")
        plain = _playoff(client, auth_headers)
        state_mod._tournaments.clear()

        assert state_mod.get_tournament_data(dated)["starts_at"] == "2030-07-10T16:00:00Z"
        state_mod._load_state()
        assert state_mod._tournaments[dated]["timezone"] == "Europe/Madrid"
        assert _details_of(state_mod._tournaments[plain]) == _EMPTY
        real_save_tournament(dated)
        state_mod._tournaments.clear()
        state_mod._load_state()
        assert state_mod._tournaments[dated]["starts_at"] == "2030-07-10T16:00:00Z"


class TestPublicOrder:
    def test_status_and_order(self, client, auth_headers) -> None:
        later = _playoff(client, auth_headers, name="Later", starts_at=_future(20))
        running = _playoff(client, auth_headers, name="Running", starts_at=_future(-1))
        undated = _lobby(client, auth_headers, name="Undated", listed=True)
        soon = _lobby(client, auth_headers, name="Soon", listed=True, starts_at=_future(5), max_players=8)
        passed = _lobby(client, auth_headers, name="Passed", listed=True, starts_at=_future(-5))

        items = client.get("/api/public-events").json()
        assert [i["id"] for i in items] == [running, soon, later, passed, undated]
        by_id = {i["id"]: i for i in items}
        assert by_id[later]["status"] == "upcoming"
        assert by_id[running]["status"] == "in_progress"
        assert (by_id[soon]["max_players"], by_id[soon]["full"]) == (8, False)
        assert by_id[later]["starts_at"].endswith("Z")
