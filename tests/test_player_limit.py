"""The lobby player limit: self sign-ups stop at it, organizers may go over."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from backend.api import app

FULL = "This sign-up is full."


def _lobby(client, headers, **extra) -> str:
    res = client.post("/api/registrations", json={"name": "Friday", **extra}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _register(client, rid: str, name: str):
    return client.post(f"/api/registrations/{rid}/register", json={"player_name": name})


def _public(client, rid: str) -> dict:
    return client.get(f"/api/registrations/{rid}/public").json()


class TestLimit:
    def test_fill_to_the_last_spot(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers, max_players=2, listed=True)
        assert _register(client, rid, "Ana").status_code == 200
        assert _public(client, rid)["full"] is False
        assert _register(client, rid, "Ben").status_code == 200
        res = _register(client, rid, "Cleo")
        assert (res.status_code, res.json()["detail"]) == (400, FULL)

        data = _public(client, rid)
        assert (data["max_players"], data["registrant_count"], data["full"]) == (2, 2, True)
        assert client.get(f"/api/registrations/{rid}", headers=auth_headers).json()["full"] is True
        assert client.get("/api/registrations", headers=auth_headers).json()[0]["full"] is True
        assert client.get("/api/registrations/public").json()[0]["full"] is True

    def test_duplicate_name_in_a_full_lobby_stays_a_duplicate(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers, max_players=2)
        _register(client, rid, "Ana")
        _register(client, rid, "Ben")
        assert _register(client, rid, "ana").status_code == 409

    def test_two_requests_for_the_last_spot(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers, max_players=2)
        _register(client, rid, "Ana")

        async def _both() -> list[int]:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                url = f"/api/registrations/{rid}/register"
                results = await asyncio.gather(
                    http.post(url, json={"player_name": "Ben"}), http.post(url, json={"player_name": "Cleo"})
                )
            return sorted(r.status_code for r in results)

        assert asyncio.run(_both()) == [200, 400]
        assert _public(client, rid)["registrant_count"] == 2

    def test_cancel_and_removal_free_a_spot(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers, max_players=2)
        ana = _register(client, rid, "Ana").json()
        ben = _register(client, rid, "Ben").json()
        cancel = client.post(f"/api/registrations/{rid}/player-cancel", json={"passphrase": ana["passphrase"]})
        assert cancel.status_code == 200, cancel.text
        assert _register(client, rid, "Cleo").status_code == 200
        client.delete(f"/api/registrations/{rid}/registrant/{ben['player_id']}", headers=auth_headers)
        assert _register(client, rid, "Dan").status_code == 200

    def test_changing_the_limit(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers, max_players=4)
        for name in ("Ana", "Ben", "Cleo"):
            _register(client, rid, name)
        url = f"/api/registrations/{rid}"
        client.patch(url, json={"max_players": 2}, headers=auth_headers)
        data = _public(client, rid)
        assert (data["registrant_count"], data["full"]) == (3, True)
        assert _register(client, rid, "Dan").status_code == 400
        client.patch(url, json={"name": "Still limited"}, headers=auth_headers)
        assert _public(client, rid)["max_players"] == 2
        client.patch(url, json={"max_players": 4}, headers=auth_headers)
        assert _register(client, rid, "Dan").status_code == 200
        client.patch(url, json={"max_players": None}, headers=auth_headers)
        assert _register(client, rid, "Eve").status_code == 200

    def test_organizer_may_add_over_the_limit(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers, max_players=2)
        _register(client, rid, "Ana")
        _register(client, rid, "Ben")
        res = client.post(f"/api/registrations/{rid}/registrant", json={"player_name": "Cleo"}, headers=auth_headers)
        assert res.status_code == 200
        assert _public(client, rid)["registrant_count"] == 3

    def test_the_limit_does_not_stop_a_conversion(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers, max_players=2)
        _register(client, rid, "Ana")
        _register(client, rid, "Ben")
        res = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "playoff", "player_names": ["Ana", "Ben", "Cleo", "Dan"], "team_mode": True},
            headers=auth_headers,
        )
        assert res.status_code == 200, res.text

    @pytest.mark.parametrize("limit", [0, 1, 1001])
    def test_limit_out_of_range(self, client, auth_headers, limit: int) -> None:
        res = client.post("/api/registrations", json={"name": "x", "max_players": limit}, headers=auth_headers)
        assert res.status_code == 422
