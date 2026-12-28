"""Repeat an event: a lobby is copied, a tournament prefills the create form."""

from __future__ import annotations

import json

import pytest

from backend.api import payments_store
from backend.api.db import get_db, get_registration_co_editors
from backend.api.schemas import PaymentSettings
from backend.api.state import _tournaments

_PLAYERS = ["Ana", "Ben", "Cleo", "Dan", "Eve", "Finn", "Gia", "Hal"]


def _club(client, auth_headers) -> tuple[str, str]:
    community = client.post("/api/communities", json={"name": "Town"}, headers=auth_headers).json()["id"]
    res = client.post("/api/clubs", json={"community_id": community, "name": "Club"}, headers=auth_headers)
    assert res.status_code == 201, res.text
    return community, res.json()["id"]


def _season(client, auth_headers, club_id: str) -> str:
    res = client.post(f"/api/clubs/{club_id}/seasons", json={"name": "S1"}, headers=auth_headers)
    assert res.status_code in (200, 201), res.text
    return res.json()["id"]


def _lobby(client, headers, **extra) -> str:
    res = client.post("/api/registrations", json={"name": "Friday", **extra}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _row(rid: str) -> dict:
    with get_db() as conn:
        return dict(conn.execute("SELECT * FROM registrations WHERE id = ?", (rid,)).fetchone())


def _repeat(client, headers, rid: str, **body):
    return client.post(f"/api/registrations/{rid}/repeat", json=body, headers=headers)


class TestLobby:
    def test_copied_and_not_copied(self, client, auth_headers, alice_headers) -> None:
        community, club_id = _club(client, auth_headers)
        season_id = _season(client, auth_headers, club_id)
        rid = _lobby(
            client,
            auth_headers,
            join_code="secret",
            questions=[{"key": "level", "label": "Level"}],
            description="About",
            message="Hello",
            listed=True,
            auto_send_email=True,
            email_requirement="required",
            community_id=community,
            club_id=club_id,
            max_players=12,
            starts_at="2030-07-10T18:00",
            timezone="Europe/Madrid",
            location="Hall",
        )
        url = f"/api/registrations/{rid}"
        with get_db() as conn:
            conn.execute("UPDATE registrations SET season_id = ? WHERE id = ?", (season_id, rid))
        client.patch(
            url,
            json={"admin_notes": "private", "participant_filter": [{"key": "level", "op": "answered"}]},
            headers=auth_headers,
        )
        client.patch(f"{url}/email-settings", json={"sender_name": "Me", "event_reminder": False}, headers=auth_headers)
        client.patch(
            f"{url}/payment-settings",
            json={"fee_cents": 500, "due_at": "2030-07-01", "instructions": "IBAN 1"},
            headers=auth_headers,
        )
        client.put(f"{url}/alias", json={"alias": "fri"}, headers=auth_headers)
        client.post(f"{url}/registrant", json={"player_name": "Ana"}, headers=auth_headers)
        client.post(f"{url}/collaborators", json={"username": "alice"}, headers=auth_headers)
        client.patch(url, json={"archived": True, "open": False}, headers=auth_headers)
        source = _row(rid)

        res = _repeat(client, auth_headers, "fri", starts_at="2030-07-17T18:00")
        assert res.status_code == 200, res.text
        new = _row(res.json()["id"])
        assert res.json()["name"] == "Friday"
        for column in (
            "sport",
            "questions",
            "description",
            "message",
            "listed",
            "auto_send_email",
            "email_requirement",
            "participant_filter",
            "email_settings",
            "community_id",
            "club_id",
            "season_id",
            "max_players",
            "timezone",
            "location",
        ):
            assert new[column] == source[column], column
            assert new[column] is not None, column
        assert new["starts_at"] == "2030-07-17T16:00:00Z"
        assert new["ends_at"] is None
        assert new["join_code"] and new["join_code"] != "secret"
        assert (new["open"], new["archived"], new["owner"]) == (1, 0, "admin")
        undated = _row(_repeat(client, auth_headers, rid).json()["id"])
        assert (undated["starts_at"], undated["timezone"]) == (None, "Europe/Madrid")
        assert new["alias"] is None and new["admin_notes"] is None
        assert new["converted_to_tids"] == "[]"
        assert new["created_at"] != source["created_at"]
        payment = json.loads(new["payment_settings"])
        assert (payment["fee_cents"], payment["instructions"], payment["due_at"]) == (500, "IBAN 1", None)
        assert client.get(f"/api/registrations/{new['id']}/public").json()["registrant_count"] == 0
        assert get_registration_co_editors(new["id"]) == ["alice"]

    def test_co_editor_becomes_owner_and_the_old_owner_stays_editor(self, client, auth_headers, alice_headers) -> None:
        rid = _lobby(client, auth_headers, name="Mine")
        client.post(f"/api/registrations/{rid}/collaborators", json={"username": "alice"}, headers=auth_headers)
        res = _repeat(client, alice_headers, rid, name="Next")
        assert res.status_code == 200, res.text
        new = _row(res.json()["id"])
        assert (new["owner"], new["name"], new["join_code"], new["starts_at"]) == ("alice", "Next", None, None)
        assert get_registration_co_editors(new["id"]) == ["admin"]

    def test_stranger_and_lost_club_access_and_archived_season(
        self, client, auth_headers, alice_headers, bob_headers
    ) -> None:
        community, club_id = _club(client, auth_headers)
        season_id = _season(client, auth_headers, club_id)
        client.post(f"/api/clubs/{club_id}/collaborators", json={"username": "alice"}, headers=auth_headers)
        rid = _lobby(client, alice_headers, community_id=community, club_id=club_id)
        with get_db() as conn:
            conn.execute("UPDATE registrations SET season_id = ? WHERE id = ?", (season_id, rid))
        assert _repeat(client, bob_headers, rid).status_code == 403

        client.patch(f"/api/seasons/{season_id}", json={"active": False}, headers=auth_headers)
        kept = _row(_repeat(client, alice_headers, rid).json()["id"])
        assert (kept["club_id"], kept["season_id"]) == (club_id, None)

        client.delete(f"/api/clubs/{club_id}/collaborators/alice", headers=auth_headers)
        before = len(client.get("/api/registrations", headers=alice_headers).json())
        assert _repeat(client, alice_headers, rid).status_code == 403
        assert len(client.get("/api/registrations", headers=alice_headers).json()) == before


def _create(client, headers, path: str, body: dict) -> str:
    res = client.post(f"/api/tournaments/{path}", json=body, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _settings(client, headers, tid: str) -> dict:
    res = client.get(f"/api/tournaments/{tid}/repeat-settings", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _as_request(settings: dict, names: list[str]) -> tuple[str, dict]:
    """What the create form posts back from the settings."""
    body = {k: v for k, v in settings.items() if k not in ("type", "league_config", "league")}
    if settings["type"] == "playoff":
        return "playoff", {**body, "participant_names": names}
    body["player_names"] = names
    if settings["type"] == "pozo":
        return "pozo", body
    if settings["type"] == "mexicano":
        if settings["league"]:
            body.update(league=True, league_config=settings["league_config"])
        return "mexicano", body
    return "group-playoff", body


_CASES = [
    (
        "group-playoff",
        {
            "player_names": _PLAYERS,
            "num_groups": 2,
            "group_names": ["Red", "Blue"],
            "court_names": ["North", "South"],
            "group_courts": {"Red": ["North"]},
            "top_per_group": 1,
            "double_elimination": True,
        },
    ),
    (
        "playoff",
        {
            "participant_names": _PLAYERS,
            "espejo": True,
            "third_place": True,
            "court_names": ["North", "South"],
            "bracket_courts": {"winners": ["North"]},
        },
    ),
    ("playoff", {"participant_names": _PLAYERS, "num_winners": 2}),
    (
        "mexicano",
        {
            "player_names": _PLAYERS,
            "num_rounds": 5,
            "total_points_per_match": 24,
            "win_bonus": 2,
            "skill_gap": 40,
            "strength_weight": 0.5,
            "partner_balance_weight": 1.5,
        },
    ),
    ("mexicano", {"player_names": _PLAYERS, "league": True, "league_config": {"best_of": 1, "win_points": 2}}),
    (
        "pozo",
        {
            "player_names": _PLAYERS,
            "court_names": ["South", "North"],
            "num_rounds": 0,
            "shuffle_every": 3,
            "first_round": "rating",
            "unit": "points",
            "time_limit_minutes": 90,
            "round_timer_minutes": 11,
        },
    ),
]


class TestTournament:
    @pytest.mark.parametrize(("path", "body"), _CASES)
    def test_settings_recreate_the_tournament(self, client, auth_headers, path: str, body: dict) -> None:
        tid = _create(
            client,
            auth_headers,
            path,
            {
                "name": "Cup",
                "location": "Sports centre",
                "starts_at": "2030-07-10T18:00",
                "timezone": "Europe/Madrid",
                **body,
            },
        )
        first = _settings(client, auth_headers, tid)
        for key, value in body.items():
            if key in ("player_names", "participant_names"):
                continue
            if key == "league_config":
                assert {k: first[key][k] for k in value} == value
            else:
                assert first[key] == value, key
        assert (first["location"], first["timezone"]) == ("Sports centre", "Europe/Madrid")
        # The old date goes to the form, which suggests a later one from it.
        assert (first["starts_at"], first["ends_at"]) == ("2030-07-10T16:00:00Z", None)
        assert not any(name in json.dumps(first) for name in _PLAYERS)

        new_path, request = _as_request(first, _PLAYERS)
        request["starts_at"] = "2030-07-17T18:00"
        second = _settings(client, auth_headers, _create(client, auth_headers, new_path, request))
        assert second == {**first, "starts_at": "2030-07-17T16:00:00Z"}

    def test_engine_with_a_missing_attribute(self, client, auth_headers) -> None:
        tid = _create(client, auth_headers, "mexicano", {"name": "Old", "player_names": _PLAYERS})
        del _tournaments[tid]["tournament"].__dict__["win_bonus"]
        del _tournaments[tid]["tournament"].__dict__["repeat_decay"]
        # An engine pickled before the setting existed keeps the behaviour it had.
        settings = _settings(client, auth_headers, tid)
        assert (settings["starts_at"], settings["ends_at"]) == (None, None)
        assert (settings["win_bonus"], settings["repeat_decay"]) == (0, 0.0)

    def test_only_editors(self, client, auth_headers, alice_headers) -> None:
        tid = _create(client, auth_headers, "mexicano", {"name": "Cup", "player_names": _PLAYERS})
        res = client.get(f"/api/tournaments/{tid}/repeat-settings", headers=alice_headers)
        assert res.status_code == 403


class TestCopySettings:
    def _pair(self, client, source_headers, target_headers) -> tuple[str, str]:
        body = {"name": "Cup", "player_names": _PLAYERS, "num_groups": 2, "group_names": ["Red", "Blue"]}
        source = _create(client, source_headers, "group-playoff", body)
        target = _create(client, target_headers, "group-playoff", {**body, "group_names": ["Red", "Green"]})
        return source, target

    def _copy(self, client, headers, source: str, target: str):
        return client.post(f"/api/tournaments/{target}/copy-settings", json={"source_id": source}, headers=headers)

    def test_what_is_copied(self, client, auth_headers, alice_headers, bob_headers) -> None:
        source, target = self._pair(client, auth_headers, auth_headers)
        url = f"/api/tournaments/{source}"
        client.patch(
            f"{url}/tv-settings",
            json={"show_courts": False, "highlight_places_by_group": {"Red": 1, "Blue": 2}},
            headers=auth_headers,
        )
        client.patch(f"{url}/email-settings", json={"sender_name": "Me"}, headers=auth_headers)
        payments_store.set_tournament_payment_settings(
            source, PaymentSettings(fee_cents=700, due_at="2030-07-01", instructions="IBAN 9")
        )
        client.post(f"{url}/collaborators", json={"username": "alice"}, headers=auth_headers)
        client.put(f"{url}/notes", json={"admin_notes": "private"}, headers=auth_headers)
        client.put(f"{url}/alias", json={"alias": "cup"}, headers=auth_headers)
        client.post(f"{url}/announcements", json={"text": "News"}, headers=auth_headers)

        assert self._copy(client, auth_headers, source, target).status_code == 200
        tv = client.get(f"/api/tournaments/{target}/tv-settings").json()
        assert (tv["show_courts"], tv["highlight_places_by_group"], tv["announcements"]) == (False, {"Red": 1}, [])
        email = client.get(f"/api/tournaments/{target}/email-settings", headers=auth_headers).json()
        assert email["sender_name"] == "Me"
        payment = payments_store.get_tournament_payment_settings(target)
        assert (payment.fee_cents, payment.instructions, payment.due_at) == (700, "IBAN 9", None)
        with get_db() as conn:
            row = conn.execute(
                "SELECT registration_id FROM tournament_payment_settings WHERE tournament_id = ?", (target,)
            ).fetchone()
        assert row["registration_id"] is None
        assert client.get(f"/api/tournaments/{target}/notes", headers=auth_headers).json()["admin_notes"] is None
        assert _tournaments[target].get("alias") is None
        assert client.get(f"/api/tournaments/{target}/tv-settings", headers=alice_headers).status_code == 200
        shared = client.get(f"/api/tournaments/{target}/collaborators", headers=auth_headers).json()
        assert "alice" in json.dumps(shared)

    def test_a_co_editor_does_not_spread_access(self, client, auth_headers, alice_headers) -> None:
        source, target = self._pair(client, auth_headers, alice_headers)
        for username in ("alice", "bob"):
            client.post(f"/api/tournaments/{source}/collaborators", json={"username": username}, headers=auth_headers)
        assert self._copy(client, alice_headers, source, target).status_code == 200
        shared = client.get(f"/api/tournaments/{target}/collaborators", headers=alice_headers).json()
        assert "bob" not in json.dumps(shared)

    def test_access_on_both_sides(self, client, auth_headers, alice_headers) -> None:
        source, target = self._pair(client, auth_headers, alice_headers)
        payments_store.set_tournament_payment_settings(source, PaymentSettings(instructions="IBAN 9"))
        # Stranger on the source: the bank details stay where they are.
        assert self._copy(client, alice_headers, source, target).status_code == 403
        assert payments_store.get_tournament_payment_settings(target).instructions is None
        # Stranger on the target.
        assert self._copy(client, alice_headers, target, source).status_code == 403
        assert self._copy(client, alice_headers, target, target).status_code == 400
        assert self._copy(client, auth_headers, "nope", target).status_code == 404
