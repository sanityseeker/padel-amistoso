"""Tests for Web Push notification support: VAPID keys, subscription CRUD, push event helpers."""

from __future__ import annotations

import base64
import json
import os
import re
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import http_ece
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from backend.api import push as push_mod
from backend.api.push import (
    DEFAULT_TTL_SECONDS,
    LEAGUE_TTL_SECONDS,
    _clear_push_state,
    _do_send_push,  # bound at import time, before conftest swaps in its stub
    get_subscriptions_for_players,
    get_subscriptions_for_tournament,
    get_vapid_public_key,
    init_push,
    is_push_available,
    push_ttl,
    remove_subscription,
    save_subscription,
)
from backend.api.push_events import (
    _match_player_ids,
    _opponent_player_ids,
    _tv_url,
    notify_champion,
    notify_matches_ready,
    notify_score_accepted,
    notify_score_disputed,
    notify_score_submitted,
)
from backend.models import Match, Player
from backend.tournaments import MexicanoLeague

# ── Tournament bodies ─────────────────────────────────────────────────────────

_MEX_BODY = {
    "player_names": ["Alice", "Bob", "Charlie", "Diana"],
    "num_courts": 1,
    "num_rounds": 2,
    "score_mode": "points",
}

_GP_BODY = {
    "player_names": ["Alice", "Bob", "Charlie", "Diana", "Eve", "Frank", "Grace", "Hank"],
    "num_groups": 2,
    "top_per_group": 2,
    "num_courts": 2,
    "score_mode": "points",
}


# ── Helpers ───────────────────────────────────────────────────────────────────


def _create_mex(client: TestClient, auth_headers: dict) -> str:
    r = client.post("/api/tournaments/mexicano", json=_MEX_BODY, headers=auth_headers)
    assert r.status_code == 200
    return r.json()["id"]


def _create_gp(client: TestClient, auth_headers: dict) -> str:
    r = client.post("/api/tournaments/group-playoff", json=_GP_BODY, headers=auth_headers)
    assert r.status_code == 200
    return r.json()["id"]


def _get_secrets(client: TestClient, tid: str, auth_headers: dict) -> dict:
    r = client.get(f"/api/tournaments/{tid}/player-secrets", headers=auth_headers)
    assert r.status_code == 200
    return r.json()["players"]


def _player_headers(client: TestClient, tid: str, passphrase: str) -> dict[str, str]:
    r = client.post(f"/api/tournaments/{tid}/player-auth", json={"passphrase": passphrase})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ═══════════════════════════════════════════════════════════════════════════════
# VAPID key management
# ═══════════════════════════════════════════════════════════════════════════════


class TestVapidKeyInit:
    """VAPID key generation and persistence."""

    def test_init_push_generates_keys(self):
        _clear_push_state()
        assert not is_push_available()
        assert get_vapid_public_key() is None

        init_push()

        assert is_push_available()
        key = get_vapid_public_key()
        assert key is not None
        assert len(key) > 40  # URL-safe base64 of 65 bytes

    def test_init_push_is_idempotent(self):
        _clear_push_state()
        init_push()
        key1 = get_vapid_public_key()

        # Second init should reuse the same key from DB.
        _clear_push_state()
        init_push()
        key2 = get_vapid_public_key()

        assert key1 == key2

    def test_init_push_env_override(self, monkeypatch):
        _clear_push_state()
        monkeypatch.setenv("AMISTOSO_VAPID_PRIVATE_KEY", "fake-pem")
        monkeypatch.setenv("AMISTOSO_VAPID_PUBLIC_KEY", "fake-b64")
        init_push()

        assert get_vapid_public_key() == "fake-b64"
        assert is_push_available()

        _clear_push_state()


# ═══════════════════════════════════════════════════════════════════════════════
# Push subscription storage
# ═══════════════════════════════════════════════════════════════════════════════


class TestSubscriptionStorage:
    """Direct push subscription CRUD (bypassing API routes)."""

    def test_save_and_get_subscription(self):
        sub = {"endpoint": "https://push.example/1", "keys": {"p256dh": "aaa", "auth": "bbb"}}
        save_subscription("t1", "p1", sub)

        subs = get_subscriptions_for_tournament("t1")
        assert len(subs) == 1
        assert subs[0][0] == "p1"
        assert subs[0][1]["endpoint"] == "https://push.example/1"

    def test_get_subscriptions_for_players(self):
        save_subscription("t1", "p1", {"endpoint": "e1", "keys": {}})
        save_subscription("t1", "p2", {"endpoint": "e2", "keys": {}})
        save_subscription("t1", "p3", {"endpoint": "e3", "keys": {}})

        result = get_subscriptions_for_players("t1", {"p1", "p3"})
        pids = {r[0] for r in result}
        assert pids == {"p1", "p3"}

    def test_remove_subscription(self):
        save_subscription("t1", "p1", {"endpoint": "e1", "keys": {}})
        assert len(get_subscriptions_for_tournament("t1")) == 1

        remove_subscription("t1", "p1")
        assert len(get_subscriptions_for_tournament("t1")) == 0

    def test_replace_subscription(self):
        save_subscription("t1", "p1", {"endpoint": "e1", "keys": {}})
        save_subscription("t1", "p1", {"endpoint": "e2", "keys": {}})

        subs = get_subscriptions_for_tournament("t1")
        assert len(subs) == 1
        assert subs[0][1]["endpoint"] == "e2"

    def test_empty_player_ids_returns_empty(self):
        assert get_subscriptions_for_players("t1", set()) == []


# ═══════════════════════════════════════════════════════════════════════════════
# Push event helpers (unit tests)
# ═══════════════════════════════════════════════════════════════════════════════


class TestPushEventHelpers:
    """Unit tests for push_events helper functions."""

    def test_match_player_ids(self):
        m = Match(
            team1=[Player(name="Alice"), Player(name="Bob")],
            team2=[Player(name="Charlie"), Player(name="Diana")],
        )
        ids = _match_player_ids(m)
        assert len(ids) == 4
        # All players should have non-empty IDs
        assert all(isinstance(pid, str) and len(pid) > 0 for pid in ids)

    def test_opponent_player_ids(self):
        p1, p2, p3, p4 = Player(name="A"), Player(name="B"), Player(name="C"), Player(name="D")
        m = Match(team1=[p1, p2], team2=[p3, p4])

        # If submitter is on team1, opponents should be team2
        opps = _opponent_player_ids(m, p1.id)
        assert opps == {p3.id, p4.id}

        # If submitter is on team2, opponents should be team1
        opps2 = _opponent_player_ids(m, p3.id)
        assert opps2 == {p1.id, p2.id}

    def test_tv_url_with_alias(self):
        assert _tv_url("t123", "my-tourney") == "/tv/my-tourney"

    def test_tv_url_without_alias(self):
        assert _tv_url("t123", None) == "/tv/t123"


# Pictographic emoji + dingbat/symbol ranges + variation selector 16. Push
# notification titles and bodies must be plain text (no emoji).
_EMOJI_RE = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f]")


def _push_match() -> tuple[Match, Player, Player]:
    p1, p2, p3, p4 = Player(name="A"), Player(name="B"), Player(name="C"), Player(name="D")
    match = Match(team1=[p1, p2], team2=[p3, p4])
    match.score = (6, 4)
    return match, p1, p3


@pytest.mark.parametrize(
    ("target", "call"),
    [
        ("send_push_to_players", lambda data, m, a, b: notify_matches_ready("t1", data, [m])),
        ("send_push_to_players", lambda data, m, a, b: notify_score_submitted("t1", data, m, a.id)),
        ("send_push_to_players", lambda data, m, a, b: notify_score_accepted("t1", data, m, b.id)),
        ("send_push_to_players", lambda data, m, a, b: notify_score_disputed("t1", data, m, b.id)),
        ("send_push_to_tournament", lambda data, m, a, b: notify_champion("t1", data, ["A & B"])),
    ],
    ids=["matches_ready", "score_submitted", "score_accepted", "score_disputed", "champion"],
)
def test_push_notification_text_is_plain(target, call):
    """Notification titles are the bare tournament name; no emoji in title or body."""
    match, team1_player, team2_player = _push_match()
    with patch(f"backend.api.push_events.{target}") as mock_send:
        call({"name": "Friday Americano"}, match, team1_player, team2_player)
    mock_send.assert_called_once()
    kwargs = mock_send.call_args.kwargs
    assert kwargs["title"] == "Friday Americano"
    assert not _EMOJI_RE.search(kwargs["title"])
    assert not _EMOJI_RE.search(kwargs["body"])


# ═══════════════════════════════════════════════════════════════════════════════
# API routes
# ═══════════════════════════════════════════════════════════════════════════════


class TestVapidKeyRoute:
    """GET /{tid}/push/vapid-key"""

    def test_vapid_key_unavailable_when_not_initialised(self, client):
        _clear_push_state()
        r = client.get("/api/tournaments/t123/push/vapid-key")
        assert r.status_code == 503

    def test_vapid_key_returned_when_initialised(self, client):
        _clear_push_state()
        init_push()
        r = client.get("/api/tournaments/t123/push/vapid-key")
        assert r.status_code == 200
        data = r.json()
        assert "public_key" in data
        assert len(data["public_key"]) > 40


class TestSubscribeRoute:
    """POST /{tid}/push/subscribe"""

    def test_subscribe_requires_player_auth(self, client, auth_headers):
        _clear_push_state()
        init_push()
        tid = _create_mex(client, auth_headers)

        # No auth → 401 or 403
        r = client.post(
            f"/api/tournaments/{tid}/push/subscribe",
            json={
                "endpoint": "https://push.example/1",
                "keys": {"p256dh": "aaa", "auth": "bbb"},
            },
        )
        assert r.status_code in (401, 403, 422)

    def test_subscribe_and_unsubscribe(self, client, auth_headers):
        _clear_push_state()
        init_push()
        tid = _create_mex(client, auth_headers)
        secrets = _get_secrets(client, tid, auth_headers)
        pid, sec = next(iter(secrets.items()))
        ph = _player_headers(client, tid, sec["passphrase"])

        # Subscribe
        r = client.post(
            f"/api/tournaments/{tid}/push/subscribe",
            json={
                "endpoint": "https://push.example/1",
                "keys": {"p256dh": "test-p256dh", "auth": "test-auth"},
            },
            headers=ph,
        )
        assert r.status_code == 200
        assert r.json()["ok"]

        # Verify stored
        subs = get_subscriptions_for_tournament(tid)
        assert len(subs) == 1
        assert subs[0][0] == pid

        # Unsubscribe
        r = client.post(f"/api/tournaments/{tid}/push/unsubscribe", headers=ph)
        assert r.status_code == 200

        # Verify removed
        subs = get_subscriptions_for_tournament(tid)
        assert len(subs) == 0

    def test_subscribe_wrong_tournament(self, client, auth_headers):
        _clear_push_state()
        init_push()
        tid = _create_mex(client, auth_headers)
        secrets = _get_secrets(client, tid, auth_headers)
        _pid, sec = next(iter(secrets.items()))
        ph = _player_headers(client, tid, sec["passphrase"])

        # Try subscribing to a different tournament
        r = client.post(
            "/api/tournaments/wrong-tid/push/subscribe",
            json={
                "endpoint": "https://push.example/1",
                "keys": {"p256dh": "aaa", "auth": "bbb"},
            },
            headers=ph,
        )
        assert r.status_code == 403


class TestPushNotificationsOnMutations:
    """Verify that push notification events fire during tournament mutations.

    These tests mock the ``send_push_to_players`` and ``send_push_to_tournament``
    functions to verify they are called with the correct arguments at the right
    mutation points, without actually sending any pushes.
    """

    def test_mex_next_round_triggers_matches_ready(self, client, auth_headers):
        _clear_push_state()
        init_push()
        tid = _create_mex(client, auth_headers)

        # Record scores for the first round
        r = client.get(f"/api/tournaments/{tid}/mex/matches")
        assert r.status_code == 200
        for m in r.json()["pending"]:
            client.post(
                f"/api/tournaments/{tid}/mex/record",
                json={
                    "match_id": m["id"],
                    "score1": 10,
                    "score2": 5,
                },
                headers=auth_headers,
            )

        # Generate next round — should trigger matches_ready
        with patch("backend.api.push_events.send_push_to_players") as mock_push:
            r = client.post(f"/api/tournaments/{tid}/mex/next-round", headers=auth_headers)
            assert r.status_code == 200
            mock_push.assert_called_once()
            call_kwargs = mock_push.call_args
            assert call_kwargs[1]["tournament_id"] == tid or call_kwargs[0][0] == tid

    def test_gp_start_playoffs_triggers_matches_ready(self, client, auth_headers):
        _clear_push_state()
        init_push()
        tid = _create_gp(client, auth_headers)

        # Record all group-stage scores
        r = client.get(f"/api/tournaments/{tid}/gp/groups")
        assert r.status_code == 200
        data = r.json()
        for group_name, matches in data["matches"].items():
            for m in matches:
                client.post(
                    f"/api/tournaments/{tid}/gp/record-group",
                    json={
                        "match_id": m["id"],
                        "score1": 10,
                        "score2": 5,
                    },
                    headers=auth_headers,
                )

        with patch("backend.api.push_events.send_push_to_players") as mock_push:
            r = client.post(f"/api/tournaments/{tid}/gp/start-playoffs", headers=auth_headers)
            assert r.status_code == 200
            mock_push.assert_called_once()

    def test_champion_notification_on_final_score(self, client, auth_headers):
        """Recording the final playoff match should trigger champion notification."""
        _clear_push_state()
        init_push()

        # Create a small 2-player playoff
        r = client.post(
            "/api/tournaments/playoff",
            json={
                "participant_names": ["Alice", "Bob"],
                "assign_courts": False,
                "score_mode": "points",
            },
            headers=auth_headers,
        )
        assert r.status_code == 200
        tid = r.json()["id"]

        # Get the single match
        r = client.get(f"/api/tournaments/{tid}/po/playoffs")
        assert r.status_code == 200
        pending = r.json()["pending"]
        assert len(pending) == 1

        # Record the final score
        with patch("backend.api.push_events.send_push_to_tournament") as mock_push:
            r = client.post(
                f"/api/tournaments/{tid}/po/record",
                json={
                    "match_id": pending[0]["id"],
                    "score1": 10,
                    "score2": 5,
                },
                headers=auth_headers,
            )
            assert r.status_code == 200
            mock_push.assert_called_once()
            # Verify champion notification content
            call_kwargs = mock_push.call_args
            args = call_kwargs[1] if call_kwargs[1] else {}
            if "title" in args:
                assert not _EMOJI_RE.search(args["title"])


# ═══════════════════════════════════════════════════════════════════════════════
# The real sender, against a local stand-in for the browser's push service
# ═══════════════════════════════════════════════════════════════════════════════


class FakePushService:
    """Records the requests it gets and answers with ``status``."""

    def __init__(self) -> None:
        self.requests: list[tuple[dict[str, str], bytes]] = []
        self.status = 201
        service = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - name set by http.server
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                service.requests.append(({k.lower(): v for k, v in self.headers.items()}, body))
                self.send_response(service.status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.browser_key = ec.generate_private_key(ec.SECP256R1())
        self.auth = os.urandom(16)

    def subscription(self) -> dict:
        public = self.browser_key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return {
            "endpoint": f"http://127.0.0.1:{self.server.server_port}/send",
            "keys": {
                "p256dh": base64.urlsafe_b64encode(public).rstrip(b"=").decode(),
                "auth": base64.urlsafe_b64encode(self.auth).rstrip(b"=").decode(),
            },
        }

    def decrypt(self, body: bytes) -> dict:
        return json.loads(http_ece.decrypt(body, private_key=self.browser_key, auth_secret=self.auth))


@pytest.fixture()
def push_service() -> Iterator[FakePushService]:
    service = FakePushService()
    yield service
    service.server.shutdown()
    service.server.server_close()


class TestRealSender:
    """Nothing in the send path is mocked here, so a rejected key or payload fails the test."""

    def test_generated_key_delivers_decryptable_message(self, push_service, monkeypatch):
        init_push()
        executor = ThreadPoolExecutor(max_workers=1)
        monkeypatch.setattr(push_mod, "_push_executor", executor)
        monkeypatch.setattr(push_mod, "_do_send_push", _do_send_push)
        save_subscription("t-real", "p1", push_service.subscription())

        push_mod.send_push_to_players("t-real", {"p1"}, title="Cup", body="Ready", url="/tv/cup", tag="x")
        executor.shutdown(wait=True)

        assert len(push_service.requests) == 1
        headers, body = push_service.requests[0]
        assert headers["authorization"].startswith("vapid t=")
        assert get_vapid_public_key() in headers["authorization"]
        assert headers["ttl"] == str(DEFAULT_TTL_SECONDS)
        assert headers["urgency"] == "high"
        assert push_service.decrypt(body) == {"title": "Cup", "body": "Ready", "url": "/tv/cup", "tag": "x"}

    @pytest.mark.parametrize("form", ["escaped_pem", "raw"])
    def test_env_key_formats(self, push_service, monkeypatch, form):
        pem, public = push_mod._generate_vapid_keys()
        if form == "escaped_pem":
            private = pem.replace("\n", "\\n")
        else:
            key = serialization.load_pem_private_key(pem.encode(), password=None)
            number = key.private_numbers().private_value.to_bytes(32, "big")
            private = base64.urlsafe_b64encode(number).rstrip(b"=").decode()
        monkeypatch.setenv("AMISTOSO_VAPID_PRIVATE_KEY", private)
        monkeypatch.setenv("AMISTOSO_VAPID_PUBLIC_KEY", public)
        init_push()

        _do_send_push(push_service.subscription(), "{}", 60)

        assert len(push_service.requests) == 1
        assert public in push_service.requests[0][0]["authorization"]

    def test_gone_subscription_is_removed(self, push_service):
        init_push()
        push_service.status = 410
        save_subscription("t-gone", "p1", push_service.subscription())

        _do_send_push(push_service.subscription(), "{}", 60)

        assert len(push_service.requests) == 1
        assert get_subscriptions_for_tournament("t-gone") == []

    def test_league_messages_wait_longer(self):
        league = MexicanoLeague.__new__(MexicanoLeague)
        assert push_ttl({"tournament": league}) == LEAGUE_TTL_SECONDS
        assert push_ttl({"tournament": object()}) == DEFAULT_TTL_SECONDS
