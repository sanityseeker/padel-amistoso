"""
What players are told without the organizer pressing a button: the Player Hub push switch (one per
browser, for every event of the profile), where a notification leads, payment confirmations and the
automatic payment reminder.
"""

from __future__ import annotations

import asyncio
from datetime import date
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import backend.api.db as db_mod
from backend.api import payment_reminders
from backend.api import routes_payments as rp
from backend.api.payments_store import signup_note
from backend.api.player_delivery import push_next_round
from backend.api.push import (
    _clear_push_state,
    get_profile_subscriptions,
    get_subscriptions_for_tournament,
    init_push,
    save_subscription,
)
from backend.api.schemas import PaymentSettings

_SUB = {"endpoint": "https://push.example/hub", "keys": {"p256dh": "a", "auth": "b"}}


@pytest.fixture(autouse=True)
def _push_on():
    _clear_push_state()
    init_push()
    yield
    _clear_push_state()


@pytest.fixture
def pushed():
    """Payloads handed to the push sender, decoded."""
    import json

    out: list[dict] = []
    with patch("backend.api.push._push_executor") as pool:
        pool.submit.side_effect = lambda _fn, _sub, payload, _ttl: out.append(json.loads(payload))
        yield out


def _tournament(client: TestClient, headers: dict) -> str:
    body = {"player_names": ["Ana", "Bob", "Cid", "Dan"], "num_courts": 1, "num_rounds": 2}
    r = client.post("/api/tournaments/mexicano", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _link(tid: str, player: str, profile_id: str) -> str:
    """Store the player's login row (conftest keeps those in memory) linked to a profile; return the id."""
    from backend.api import player_secret_store

    secrets = player_secret_store.get_secrets_for_tournament(tid)
    pid, info = next((p, i) for p, i in secrets.items() if i["name"] == player)
    with db_mod.get_db() as conn:
        conn.execute(
            """INSERT INTO player_secrets (tournament_id, player_id, player_name, passphrase, token, profile_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (tid, pid, player, info["passphrase"], info["token"], profile_id),
        )
    return pid


def _lobby_profile(client: TestClient, headers: dict, **fee) -> tuple[str, dict, dict]:
    """A lobby with a fee, one registrant and their Hub session."""
    rid = client.post("/api/registrations", json={"name": "Cup"}, headers=headers).json()["id"]
    client.patch(f"/api/registrations/{rid}/payment-settings", json={"fee_cents": 1200, **fee}, headers=headers)
    ana = client.post(
        f"/api/registrations/{rid}/register", json={"player_name": "Ana", "email": "ana@example.com"}
    ).json()
    session = client.post(
        "/api/player-profile",
        json={"participant_passphrase": ana["passphrase"], "email": "ana@example.com", "name": "Ana"},
    )
    assert session.status_code == 200, session.text
    return rid, ana, session.json()


def _auth(session: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {session['access_token']}"}


class TestHubSwitch:
    def test_one_switch_covers_every_event_and_goes_off_everywhere(self, client, auth_headers):
        _rid, _ana, session = _lobby_profile(client, auth_headers)
        me = session["profile"]["id"]
        assert client.post("/api/player-profile/push/subscribe", json=_SUB).status_code == 401
        assert client.post("/api/player-profile/push/subscribe", json=_SUB, headers=_auth(session)).status_code == 200
        # A tournament the player joins afterwards is covered too.
        tid = _tournament(client, auth_headers)
        pid = _link(tid, "Ana", me)
        assert [p for p, _ in get_subscriptions_for_tournament(tid)] == [pid]
        # The same browser subscribed on the tournament page as well: still one message.
        save_subscription(tid, pid, _SUB)
        assert len(get_subscriptions_for_tournament(tid)) == 1

        off = {"endpoint": _SUB["endpoint"]}
        assert client.post("/api/player-profile/push/unsubscribe", json=off, headers=_auth(session)).status_code == 200
        assert get_subscriptions_for_tournament(tid) == []
        assert get_profile_subscriptions(me) == []

    def test_match_ready_names_the_match_and_opens_the_hub(self, client, auth_headers, pushed):
        _rid, _ana, session = _lobby_profile(client, auth_headers)
        tid = _tournament(client, auth_headers)
        _link(tid, "Ana", session["profile"]["id"])
        bob = _link(tid, "Bob", "no-such-profile")
        client.post("/api/player-profile/push/subscribe", json=_SUB, headers=_auth(session))
        save_subscription(tid, bob, {**_SUB, "endpoint": "https://push.example/tv"})
        assert client.post(f"/api/tournaments/{tid}/mex/next-round", headers=auth_headers).status_code == 200
        by_url = {p["url"]: p["body"] for p in pushed}
        # Ana has a Hub account; Bob only knows the tournament page.
        assert set(by_url) == {f"/player/matches/tournament/{tid}", f"/tv/{tid}"}
        assert all(" vs " in body for body in by_url.values())

    @pytest.mark.parametrize(("court", "text"), [("2", "court 2"), ("Court 2", "Court 2"), ("Pista 1", "Pista 1")])
    def test_court_name_is_not_doubled(self, court, text):
        info = [{"opponents": "Bob", "court": court, "round_label": "Final"}]
        assert push_next_round("en", 1, info) == f"Final: vs Bob, {text}"


class TestPaymentNotices:
    def test_confirmation_is_sent_once(self, client, auth_headers, pushed):
        rid, ana, session = _lobby_profile(client, auth_headers)
        client.post("/api/player-profile/push/subscribe", json=_SUB, headers=_auth(session))
        url = f"/api/registrations/{rid}/payments/{ana['player_id']}"
        client.patch(url, json={"status": "paid"}, headers=auth_headers)
        client.patch(url, json={"status": "paid", "note": "cash"}, headers=auth_headers)
        assert [p["url"] for p in pushed] == [f"/player/matches/registration/{rid}"]

    def test_tournament_confirmation_follows_its_method(self, client, auth_headers, pushed):
        tid = _tournament(client, auth_headers)
        client.patch(f"/api/tournaments/{tid}/payment-settings", json={"fee_cents": 500}, headers=auth_headers)
        pid = _link(tid, "Ana", "p1")
        save_subscription(tid, pid, _SUB)
        url = f"/api/tournaments/{tid}/payments/{pid}"
        client.patch(url, json={"status": "paid"}, headers=auth_headers)
        assert len(pushed) == 1
        client.patch(
            f"/api/tournaments/{tid}/email-settings",
            json={"methods": {"payment_confirmed": "off"}},
            headers=auth_headers,
        )
        client.patch(url, json={"status": "unpaid"}, headers=auth_headers)
        client.patch(url, json={"status": "paid"}, headers=auth_headers)
        assert len(pushed) == 1

    def test_a_reported_payment_gets_no_reminder(self, client, auth_headers, pushed):
        rid, ana, session = _lobby_profile(client, auth_headers)
        client.post("/api/player-profile/push/subscribe", json=_SUB, headers=_auth(session))
        remind = f"/api/registrations/{rid}/payments/remind-unpaid"
        # Push alone reaches a Hub player: no email is set up here.
        assert client.post(remind, headers=auth_headers).json()["pushed"] == 1
        client.post(f"/api/registrations/{rid}/player-payment-report", json={"token": ana["token"], "method": "cash"})
        assert client.post(remind, headers=auth_headers).json()["pushed"] == 0
        assert len(pushed) == 1

    def test_signup_note_names_amount_and_date(self, client, auth_headers):
        rid, ana, _ = _lobby_profile(client, auth_headers, due_at="2026-12-20")
        note = signup_note(rid, "Cup", ana["player_id"], "Ana")
        assert "12.00 EUR" in note and "2026-12-20" in note
        client.patch(
            f"/api/registrations/{rid}/payments/{ana['player_id']}", json={"status": "waived"}, headers=auth_headers
        )
        assert signup_note(rid, "Cup", ana["player_id"], "Ana") == ""


class TestAutomaticReminder:
    @pytest.mark.parametrize(
        ("change", "today", "due"),
        [
            ({}, date(2026, 12, 18), False),
            ({}, date(2026, 12, 19), True),
            ({}, date(2026, 12, 20), True),
            ({}, date(2026, 12, 21), False),
            ({"auto_remind": False}, date(2026, 12, 19), False),
            ({"fee_cents": 0}, date(2026, 12, 19), False),
            ({"due_at": None}, date(2026, 12, 19), False),
            ({"due_at": "soon"}, date(2026, 12, 19), False),
        ],
    )
    def test_is_due(self, change, today, due):
        settings = PaymentSettings(**{"fee_cents": 100, "due_at": "2026-12-20", **change})
        assert payment_reminders.is_due(settings, today) is due

    def test_each_player_is_reminded_once_per_date(self, client, auth_headers, monkeypatch):
        sent: list[str] = []

        async def _fake_send(jobs, _es):
            sent.extend(j[0] for j in jobs)
            return len(jobs), 0

        monkeypatch.setattr(rp, "email_is_configured", lambda: True)
        monkeypatch.setattr(rp, "_send_emails_bounded", _fake_send)
        rid, _ana, _ = _lobby_profile(client, auth_headers, due_at="2026-12-20")
        for day in (18, 19, 19, 20):
            asyncio.run(payment_reminders.run_due_reminders(date(2026, 12, day)))
        assert sent == ["ana@example.com"]
        # A new due date is a new deadline.
        client.patch(f"/api/registrations/{rid}/payment-settings", json={"due_at": "2026-12-28"}, headers=auth_headers)
        asyncio.run(payment_reminders.run_due_reminders(date(2026, 12, 27)))
        assert len(sent) == 2


def test_live_group_place_is_the_place_in_the_group(client, auth_headers):
    from backend.api.player_secret_store import extract_history_stats
    from backend.api.state import _tournaments

    body = {"player_names": [f"P{i}" for i in range(8)], "num_groups": 2, "num_courts": 2, "team_mode": True}
    r = client.post("/api/tournaments/group-playoff", json=body, headers=auth_headers)
    assert r.status_code == 200, r.text
    stats = extract_history_stats(_tournaments[r.json()["id"]])
    assert sorted(s["rank"] for s in stats.values()) == [1, 1, 2, 2, 3, 3, 4, 4]
    assert {s["total_players"] for s in stats.values()} == {4}
