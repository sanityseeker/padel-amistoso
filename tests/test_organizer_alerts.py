"""
Organizer push alerts: who gets them, the per-account switches, which player actions raise them,
the bundling of sign-ups and payments, and the subscription of an organizer's browser.
"""

from __future__ import annotations

import json
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import backend.api.db as db_mod
from backend.api import league_alerts, organizer_alerts, push
from backend.api.db import add_co_editor, add_registration_co_editor
from backend.api.organizer_alerts import BUNDLE_SECONDS, flush_due
from backend.api.state import _tournaments
from backend.auth.security import create_profile_token
from backend.auth.store import UserStore, user_store

from tests.test_mex_league_api import _create as _create_league
from tests.test_mex_league_api import _player_headers as _league_player_headers
from tests.test_mex_league_api import _published_round
from tests.test_score_actions import (
    _find_match_with_two_players,
    _player_headers,
    _setup_gp,
    _submit_gp_score,
)

_KEYS = {"p256dh": "a", "auth": "b"}


def _sub(name: str) -> dict:
    return {"endpoint": f"https://push.example/{name}", "keys": _KEYS}


@pytest.fixture(autouse=True)
def _push_on():
    push._clear_push_state()
    push.init_push()
    yield
    push._clear_push_state()


@pytest.fixture
def pushed():
    """``(device, payload)`` of every message handed to the push sender."""
    out: list[tuple[str, dict]] = []
    with patch("backend.api.push._push_executor") as pool:
        pool.submit.side_effect = lambda _fn, sub, payload, _ttl: out.append(
            (sub["endpoint"].rsplit("/", 1)[1], json.loads(payload))
        )
        yield out


def _device(client: TestClient, headers: dict, name: str, lang: str = "en") -> None:
    r = client.post("/api/organizer/alerts/subscribe", json={**_sub(name), "lang": lang}, headers=headers)
    assert r.status_code == 200, r.text


def _switch(client: TestClient, headers: dict, **switches: bool) -> dict:
    r = client.patch("/api/organizer/alerts", json=switches, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["alerts"]


def _lobby(client: TestClient, headers: dict, name: str = "Cup", fee: int = 0) -> str:
    rid = client.post("/api/registrations", json={"name": name}, headers=headers).json()["id"]
    if fee:
        r = client.patch(f"/api/registrations/{rid}/payment-settings", json={"fee_cents": fee}, headers=headers)
        assert r.status_code == 200, r.text
    return rid


def _register(client: TestClient, rid: str, name: str, email: str = "") -> dict:
    r = client.post(f"/api/registrations/{rid}/register", json={"player_name": name, "email": email})
    assert r.status_code == 200, r.text
    return r.json()


def _later() -> float:
    return time.monotonic() + BUNDLE_SECONDS + 1


def _bodies(pushed: list, device: str) -> list[str]:
    return [payload["body"] for name, payload in pushed if name == device]


class TestRecipients:
    def test_owner_and_co_editors_only(self, client, auth_headers, alice_headers, bob_headers, pushed):
        rid = _lobby(client, alice_headers)
        add_registration_co_editor(rid, "bob")
        for headers, name in ((alice_headers, "alice"), (bob_headers, "bob"), (auth_headers, "admin")):
            _device(client, headers, name)
        _register(client, rid, "Ana")
        # The site admin neither owns nor co-edits the lobby.
        assert sorted(name for name, _ in pushed) == ["alice", "bob"]
        payload = pushed[0][1]
        assert payload["title"] == "Cup" and payload["body"] == "Ana signed up."
        assert payload["url"] == f"/admin/lobby/{rid}" and payload["tag"] == f"org-{rid}-signup"

    def test_disabled_user_gets_nothing(self, client, alice_headers, pushed):
        rid = _lobby(client, alice_headers)
        _device(client, alice_headers, "alice")
        user_store.get("alice").disabled = True
        _register(client, rid, "Ana")
        assert pushed == []

    def test_access_lost_before_the_summary_is_sent(self, client, alice_headers, bob_headers, pushed):
        rid = _lobby(client, alice_headers)
        add_registration_co_editor(rid, "bob")
        _device(client, alice_headers, "alice")
        _device(client, bob_headers, "bob")
        _register(client, rid, "Ana")
        _register(client, rid, "Ben")
        assert client.delete(f"/api/registrations/{rid}/collaborators/bob", headers=alice_headers).status_code == 200
        pushed.clear()
        flush_due(_later())
        assert [name for name, _ in pushed] == ["alice"]

    def test_deleted_lobby_is_dropped(self, client, alice_headers, pushed):
        rid = _lobby(client, alice_headers)
        _device(client, alice_headers, "alice")
        _register(client, rid, "Ana")
        _register(client, rid, "Ben")
        assert client.delete(f"/api/registrations/{rid}", headers=alice_headers).status_code == 200
        pushed.clear()
        flush_due(_later())
        assert pushed == []

    def test_language_of_each_device(self, client, alice_headers, pushed):
        rid = _lobby(client, alice_headers)
        _device(client, alice_headers, "en")
        _device(client, alice_headers, "es", "es")
        _device(client, alice_headers, "ru", "ru")
        _register(client, rid, "Ana")
        assert _bodies(pushed, "en") == ["Ana signed up."]
        assert _bodies(pushed, "es") == ["Ana se ha apuntado."]
        assert _bodies(pushed, "ru") == ["Новая регистрация: Ana."]


class TestSwitches:
    def test_default_on_and_each_switch_stops_its_kind_only(self, client, alice_headers, pushed):
        state = client.get("/api/organizer/alerts", headers=alice_headers).json()
        assert state["push_available"] is True and set(state["alerts"].values()) == {True}
        assert set(state["alerts"]) == {str(k) for k in organizer_alerts.OrganizerAlertKind}

        rid = _lobby(client, alice_headers)
        _device(client, alice_headers, "alice")
        assert _switch(client, alice_headers, signup=False)["signup_cancelled"] is True
        ana = _register(client, rid, "Ana")
        assert pushed == []
        client.post(f"/api/registrations/{rid}/player-cancel", json={"passphrase": ana["passphrase"]})
        assert _bodies(pushed, "alice") == ["Ana cancelled the sign-up."]
        assert _switch(client, alice_headers, signup=True)["signup"] is True

    def test_switches_survive_a_user_save(self, client, alice_headers):
        _switch(client, alice_headers, payment_reported=False)
        UserStore._save_user(user_store, user_store.get("alice"))
        alerts = client.get("/api/organizer/alerts", headers=alice_headers).json()["alerts"]
        assert alerts["payment_reported"] is False and alerts["signup"] is True

    def test_league_flag_email_is_sent_with_the_switch_off(self, client, auth_headers, pushed, monkeypatch):
        sent: list[str] = []
        monkeypatch.setattr(league_alerts, "send_email_background", lambda to, *_a, **_k: sent.append(to))
        user_store.set_email("admin", "owner@example.com")
        tid = _create_league(client, auth_headers)
        _device(client, auth_headers, "admin")
        match = _published_round(client, tid, auth_headers)[0]
        first, second = match["team1_ids"][0], match["team2_ids"][0]
        url = f"/api/tournaments/{tid}/mex/rounds/1/unavailable"

        headers = _league_player_headers(client, tid, auth_headers, first)
        assert client.post(url, json={}, headers=headers).status_code == 200
        name = _tournaments[tid]["tournament"]._player_map[first].name
        assert pushed[-1][1]["body"] == f"{name} cannot play round 1."
        assert pushed[-1][1]["tag"] == f"org-{tid}-unavailable-1" and pushed[-1][1]["url"] == f"/admin/t/{tid}"

        _switch(client, auth_headers, league_unavailable=False)
        pushed.clear()
        sent.clear()
        headers = _league_player_headers(client, tid, auth_headers, second)
        assert client.post(url, json={}, headers=headers).status_code == 200
        assert pushed == [] and sent == ["owner@example.com"]

    def test_a_failing_push_does_not_fail_the_request(self, client, alice_headers):
        rid = _lobby(client, alice_headers)
        _device(client, alice_headers, "alice")
        with patch("backend.api.organizer_alerts.send_push_to_organizers", side_effect=RuntimeError("down")):
            _register(client, rid, "Ana")


class TestScoreDisputes:
    @pytest.mark.parametrize("sets", [False, True])
    def test_correction_and_escalation(self, client, auth_headers, pushed, sets):
        tid, secrets, groups = _setup_gp(client, auth_headers, required=True)
        add_co_editor(tid, "alice")
        _device(client, auth_headers, "admin")
        mid, pid1, pid2 = _find_match_with_two_players(groups["matches"], secrets)
        submitter = _submit_gp_score(client, tid, secrets[pid1]["passphrase"], mid)
        opponent = _player_headers(client, tid, secrets[pid2]["passphrase"])
        assert pushed == []
        if sets:
            url, body = f"/api/tournaments/{tid}/matches/{mid}/correct-tennis", {"sets": [[3, 6], [4, 6]]}
        else:
            url, body = f"/api/tournaments/{tid}/matches/{mid}/correct", {"score1": 3, "score2": 6}
        r = client.post(url, json={"match_id": mid, **body}, headers=opponent)
        assert r.status_code == 200, r.text
        assert (
            client.post(f"/api/tournaments/{tid}/matches/{mid}/escalate-dispute", headers=submitter).status_code == 200
        )

        first, second = (payload for _, payload in pushed)
        assert first["body"].startswith("Score disputed: ") and " - " in first["body"]
        assert second["body"].startswith("Players ask you to decide: ")
        assert first["tag"] == second["tag"] == f"org-{tid}-score-{mid}"
        assert first["url"] == f"/admin/t/{tid}?view=review"


class TestSignUps:
    def test_organizer_add_and_remove_are_silent(self, client, alice_headers, pushed):
        rid = _lobby(client, alice_headers)
        _device(client, alice_headers, "alice")
        r = client.post(f"/api/registrations/{rid}/registrant", json={"player_name": "Ana"}, headers=alice_headers)
        assert r.status_code == 200, r.text
        r = client.delete(f"/api/registrations/{rid}/registrant/{r.json()['player_id']}", headers=alice_headers)
        assert r.status_code == 200, r.text
        flush_due(_later(), force=True)
        assert pushed == []

    def test_bundling(self, client, alice_headers, pushed):
        rid = _lobby(client, alice_headers)
        other = _lobby(client, alice_headers, name="Other")
        _device(client, alice_headers, "alice")
        for name in ("Ana", "Ben", "Cris", "Dani", "Eva"):
            _register(client, rid, name)
        _register(client, other, "Zoe")
        assert _bodies(pushed, "alice") == ["Ana signed up.", "Zoe signed up."]
        pushed.clear()

        flush_due(time.monotonic())
        assert pushed == []
        flush_due(_later())
        assert _bodies(pushed, "alice") == ["4 new sign-ups: Ben, Cris, Dani…"]
        pushed.clear()

        # A window with nothing new closes, so the next sign-up goes at once again.
        flush_due(_later() + BUNDLE_SECONDS)
        assert pushed == []
        _register(client, rid, "Fede")
        assert _bodies(pushed, "alice") == ["Fede signed up."]

    def test_stop_sends_the_pending_summary(self, client, alice_headers, pushed):
        rid = _lobby(client, alice_headers)
        _device(client, alice_headers, "alice")
        _register(client, rid, "Ana")
        _register(client, rid, "Ben")
        pushed.clear()
        organizer_alerts.shutdown_organizer_alert_scheduler()
        assert _bodies(pushed, "alice") == ["Ben signed up."]


class TestPayments:
    def test_lobby_page_with_teammates_and_no_second_alert(self, client, alice_headers, pushed):
        rid = _lobby(client, alice_headers, fee=1200)
        _device(client, alice_headers, "alice")
        ana = _register(client, rid, "Ana", "ana@example.com")
        ben = _register(client, rid, "Ben")
        organizer_alerts._bundles.clear()
        pushed.clear()
        url = f"/api/registrations/{rid}/player-payment-report"
        body = {"token": ana["token"], "also_for": [ben["player_id"]], "reference": "REF-9"}
        assert client.post(url, json=body).status_code == 200
        payload = pushed[0][1]
        assert payload["body"] == "2 payments reported: Ana, Ben"
        assert payload["url"] == f"/admin/lobby/{rid}?tab=payments" and payload["tag"] == f"org-{rid}-payment"
        assert "REF-9" not in json.dumps(payload) and "@" not in json.dumps(payload)

        pushed.clear()
        assert client.post(url, json={"token": ana["token"]}).status_code == 200
        flush_due(_later())
        assert pushed == []

    def test_tournament_page_and_hub(self, client, auth_headers, pushed):
        rid = _lobby(client, auth_headers, fee=500)
        players = {n: _register(client, rid, n, f"{n.lower()}@example.com") for n in ("Ana", "Bob", "Cid", "Dan")}
        hub = client.post(
            "/api/player-profile",
            json={"name": "Ana", "email": "ana@example.com", "participant_passphrase": players["Ana"]["passphrase"]},
        ).json()
        tid = client.post(
            f"/api/registrations/{rid}/convert", json={"tournament_type": "mexicano"}, headers=auth_headers
        ).json()["tournament_id"]
        _device(client, auth_headers, "admin")
        organizer_alerts._bundles.clear()
        pushed.clear()

        bob = _player_headers(client, tid, players["Bob"]["passphrase"])
        assert client.post(f"/api/tournaments/{tid}/player/payment/report", headers=bob).status_code == 200
        assert pushed[-1][1]["body"] == "Bob reported a payment."
        assert pushed[-1][1]["url"] == f"/admin/t/{tid}?view=payments"

        organizer_alerts._bundles.clear()
        pushed.clear()
        key = f"t:{tid}:{players['Ana']['player_id']}"
        headers = {"Authorization": f"Bearer {hub['access_token']}"}
        assert client.post(f"/api/player-profile/payments/{key}/report", headers=headers).status_code == 200
        assert pushed[-1][1]["body"] == "Ana reported a payment."


class TestDevices:
    def test_device_in_both_tables_gets_both_and_410_removes_both(self, client, alice_headers, pushed):
        rid = _lobby(client, alice_headers)
        ana = _register(client, rid, "Ana", "ana@example.com")
        hub = client.post(
            "/api/player-profile",
            json={"name": "Ana", "email": "ana@example.com", "participant_passphrase": ana["passphrase"]},
        ).json()
        client.post(
            "/api/player-profile/push/subscribe",
            json=_sub("phone"),
            headers={"Authorization": f"Bearer {hub['access_token']}"},
        )
        _device(client, alice_headers, "phone")
        organizer_alerts._bundles.clear()
        _register(client, rid, "Ben")
        push.send_push_to_profile(hub["profile"]["id"], "t", "b", "/player", f"{rid}-note")
        assert len({payload["tag"] for name, payload in pushed if name == "phone"}) == 2

        push._remove_subscription_by_endpoint(_sub("phone")["endpoint"])
        assert push.get_organizer_subscriptions(["alice"]) == []
        assert push.get_profile_subscriptions(hub["profile"]["id"]) == []

    def test_takeover_unsubscribe_and_status(self, client, alice_headers, bob_headers):
        _device(client, alice_headers, "tablet")

        def status(headers: dict) -> bool:
            body = {"endpoint": _sub("tablet")["endpoint"]}
            return client.post("/api/organizer/alerts/device", json=body, headers=headers).json()["on"]

        assert status(alice_headers) is True and status(bob_headers) is False
        _device(client, bob_headers, "tablet")
        assert status(alice_headers) is False and status(bob_headers) is True

        body = {"endpoint": _sub("tablet")["endpoint"]}
        client.post("/api/organizer/alerts/unsubscribe", json=body, headers=alice_headers)
        assert status(bob_headers) is True
        client.post("/api/organizer/alerts/unsubscribe", json=body, headers=bob_headers)
        assert status(bob_headers) is False

    def test_only_the_newest_devices_are_kept(self):
        for n in range(push.MAX_ORGANIZER_DEVICES + 2):
            push.save_organizer_subscription("alice", _sub(f"d{n}"), "en")
        kept = {sub["endpoint"].rsplit("/", 1)[1] for _, sub, _ in push.get_organizer_subscriptions(["alice"])}
        assert kept == {f"d{n}" for n in range(2, push.MAX_ORGANIZER_DEVICES + 2)}

    def test_deleted_account_leaves_nothing_for_the_same_name(self, client, alice_headers, bob_headers):
        rid = _lobby(client, bob_headers)
        add_registration_co_editor(rid, "alice")
        assert db_mod.get_registration_co_editors(rid) == ["alice"]
        _device(client, alice_headers, "alice")
        _switch(client, alice_headers, signup=False)

        UserStore._remove_user(user_store, "alice")

        assert db_mod.get_registration_co_editors(rid) == []
        assert push.get_organizer_subscriptions(["alice"]) == []
        assert organizer_alerts.get_settings("alice").signup is True


class TestApi:
    def test_needs_an_organizer_token(self, client):
        player = {"Authorization": f"Bearer {create_profile_token('nobody')}"}
        for headers in ({}, player):
            assert client.get("/api/organizer/alerts", headers=headers).status_code == 401
            r = client.post("/api/organizer/alerts/subscribe", json=_sub("x"), headers=headers)
            assert r.status_code == 401

    def test_validation(self, client, alice_headers):
        assert client.patch("/api/organizer/alerts", json={"spam": True}, headers=alice_headers).status_code == 422
        for endpoint in ("http://127.0.0.1/send", "https://push.example/" + "x" * 3000):
            r = client.post(
                "/api/organizer/alerts/subscribe", json={"endpoint": endpoint, "keys": _KEYS}, headers=alice_headers
            )
            assert r.status_code == 422

    def test_push_not_configured(self, client, alice_headers):
        push._clear_push_state()
        assert client.get("/api/organizer/alerts", headers=alice_headers).json()["push_available"] is False
        assert client.get("/api/organizer/alerts/vapid-key", headers=alice_headers).status_code == 503
        r = client.post("/api/organizer/alerts/subscribe", json=_sub("x"), headers=alice_headers)
        assert r.status_code == 503
