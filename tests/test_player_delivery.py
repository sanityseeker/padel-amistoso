"""
Tests for the notification methods: each type goes by push, email, both or not at all.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.api.player_delivery import PUSH_BODY_MAX, clip_push, email_settings_of, push_next_round, push_results
from backend.api.push import save_subscription
from backend.api.push_events import (
    notify_announcement,
    notify_champion,
    notify_matches_ready,
    notify_score_accepted,
    notify_score_disputed,
    notify_score_submitted,
)
from backend.api.state import _tournaments
from backend.email import render_score_email
from backend.models import Match, Player

_SUB = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "k", "auth": "a"}}


def _create(client: TestClient, headers: dict) -> str:
    """GP tournament: Alice and Bob have an email, Charlie and Dave do not."""
    r = client.post(
        "/api/tournaments/group-playoff",
        json={
            "name": "Delivery GP",
            "player_names": ["Alice", "Bob", "Charlie", "Dave"],
            "num_groups": 1,
            "player_emails": {"Alice": "alice@test.com", "Bob": "bob@test.com"},
        },
        headers=headers,
    )
    assert r.status_code == 200
    return r.json()["id"]


def _ids(client: TestClient, tid: str, headers: dict) -> dict[str, str]:
    players = client.get(f"/api/tournaments/{tid}/player-secrets", headers=headers).json()["players"]
    return {info["name"]: pid for pid, info in players.items()}


_SENDS = ("started", "next_round", "results", "message", "payment_reminder")
_ACTIONS = ("match_ready", "score_review", "score_disputed")


def _set_methods(client: TestClient, tid: str, headers: dict, **methods: str) -> dict:
    r = client.patch(f"/api/tournaments/{tid}/email-settings", json={"methods": methods}, headers=headers)
    assert r.status_code == 200
    return r.json()


@contextmanager
def _channels(*, email: bool = True, push: bool = True) -> Iterator[tuple[AsyncMock, MagicMock]]:
    with (
        patch("backend.api.player_delivery.email_is_configured", return_value=email),
        patch("backend.api.player_delivery.is_push_available", return_value=push),
        patch("backend.api.routes_crud.is_push_available", return_value=push),
        patch("backend.api.player_delivery.send_email", new_callable=AsyncMock, return_value=True) as mail,
        patch("backend.api.player_delivery.send_push_to_players") as push_send,
    ):
        yield mail, push_send


def _message(client: TestClient, tid: str, headers: dict, text: str = "Courts moved to the north side") -> dict:
    r = client.post(f"/api/tournaments/{tid}/send-message-emails", json={"message": text}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


class TestDeliverySettings:
    def test_defaults(self, client: TestClient, auth_headers: dict) -> None:
        tid = _create(client, auth_headers)
        r = client.get(f"/api/tournaments/{tid}/email-settings", headers=auth_headers)
        assert r.status_code == 200
        body = r.json()
        assert body["methods"] == {
            **dict.fromkeys((*_SENDS, *_ACTIONS, "event_reminder"), "both"),
            **dict.fromkeys(("score_confirmed", "finished", "announcement", "payment_confirmed"), "push"),
        }
        assert body["push_subscribers"] == 0

    def test_patch_changes_one_type_only(self, client: TestClient, auth_headers: dict) -> None:
        tid = _create(client, auth_headers)
        client.patch(f"/api/tournaments/{tid}/email-settings", json={"sender_name": "Club"}, headers=auth_headers)
        save_subscription(tid, _ids(client, tid, auth_headers)["Alice"], _SUB)
        _set_methods(client, tid, auth_headers, match_ready="off")
        with _channels():
            body = _set_methods(client, tid, auth_headers, finished="email")
        assert body["methods"]["match_ready"] == "off"
        assert body["methods"]["finished"] == "email"
        assert body["methods"]["score_review"] == "both"
        assert body["sender_name"] == "Club"
        assert body["push_available"] is True
        assert body["push_subscribers"] == 1

    @pytest.mark.parametrize("methods", [{"match_ready": "sms"}, {"unknown": "push"}, {"started": "off"}])
    def test_rejects_bad_methods(self, client: TestClient, auth_headers: dict, methods: dict) -> None:
        tid = _create(client, auth_headers)
        r = client.patch(f"/api/tournaments/{tid}/email-settings", json={"methods": methods}, headers=auth_headers)
        assert r.status_code == 422

    def test_old_delivery_applies_to_organizer_messages_only(self) -> None:
        es = email_settings_of({"email_settings": {"sender_name": "Club", "reply_to": "", "delivery": "email"}})
        assert {getattr(es.methods, k) for k in _SENDS} == {"email"}
        assert {getattr(es.methods, k) for k in _ACTIONS} == {"both"}
        assert es.methods.announcement == "push"
        assert es.sender_name == "Club"


class TestDeliveryModes:
    def _setup(self, client: TestClient, headers: dict, mode: str) -> tuple[str, dict[str, str]]:
        """Alice (email) and Charlie (no email) have notifications on."""
        tid = _create(client, headers)
        ids = _ids(client, tid, headers)
        save_subscription(tid, ids["Alice"], _SUB)
        save_subscription(tid, ids["Charlie"], {**_SUB, "endpoint": "https://push.example/c"})
        _set_methods(client, tid, headers, **dict.fromkeys(_SENDS, mode))
        return tid, ids

    def test_email_mode_ignores_push(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "email")
        with _channels() as (mail, push_send):
            data = _message(client, tid, auth_headers)
        assert (data["sent"], data["pushed"], data["skipped"]) == (2, 0, 2)
        push_send.assert_not_called()
        assert mail.await_count == 2

    def test_push_first_pushes_subscribers_and_emails_the_rest(self, client: TestClient, auth_headers: dict) -> None:
        tid, ids = self._setup(client, auth_headers, "push_first")
        with _channels() as (mail, push_send):
            data = _message(client, tid, auth_headers)
        # Alice and Charlie by push, Bob by email, Dave unreachable.
        assert (data["sent"], data["pushed"], data["skipped"]) == (1, 2, 1)
        pushed_to = {next(iter(c.kwargs["player_ids"])) for c in push_send.call_args_list}
        assert pushed_to == {ids["Alice"], ids["Charlie"]}
        assert [c.args[0] for c in mail.await_args_list] == ["bob@test.com"]
        assert push_send.call_args.kwargs["body"] == "Courts moved to the north side"

    def test_both_sends_push_and_email(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "both")
        with _channels() as (mail, _push_send):
            data = _message(client, tid, auth_headers)
        assert (data["sent"], data["pushed"], data["skipped"]) == (2, 2, 1)
        assert sorted(c.args[0] for c in mail.await_args_list) == ["alice@test.com", "bob@test.com"]

    def test_push_mode_never_emails(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "push")
        with _channels() as (mail, _push_send):
            data = _message(client, tid, auth_headers)
        assert (data["sent"], data["pushed"], data["skipped"]) == (0, 2, 2)
        mail.assert_not_called()

    def test_push_mode_without_push_is_rejected(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "push")
        with _channels(push=False):
            r = client.post(f"/api/tournaments/{tid}/send-message-emails", json={"message": "x"}, headers=auth_headers)
        assert r.status_code == 400

    def test_each_message_has_its_own_method(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "email")
        _set_methods(client, tid, auth_headers, started="push")
        with _channels() as (mail, push_send):
            started = client.post(f"/api/tournaments/{tid}/notify-players", headers=auth_headers).json()
            message = _message(client, tid, auth_headers)
        assert (started["sent"], started["pushed"]) == (0, 2)
        assert (message["sent"], message["pushed"]) == (2, 0)

    def test_push_works_without_email_configured(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "push_first")
        with _channels(email=False) as (mail, _push_send):
            data = _message(client, tid, auth_headers)
        assert (data["sent"], data["pushed"], data["skipped"]) == (0, 2, 2)
        mail.assert_not_called()

    def test_email_mode_without_email_is_rejected(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "email")
        with _channels(email=False):
            r = client.post(f"/api/tournaments/{tid}/send-message-emails", json={"message": "x"}, headers=auth_headers)
        assert r.status_code == 400

    def test_tournament_started_by_push(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "push_first")
        with _channels() as (_mail, push_send):
            r = client.post(f"/api/tournaments/{tid}/notify-players", headers=auth_headers)
        assert r.status_code == 200
        assert r.json()["pushed"] == 2
        assert push_send.call_args.kwargs["url"] == f"/tv/{tid}"

    def test_next_round_by_push(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "push_first")
        with _channels() as (_mail, push_send):
            r = client.post(f"/api/tournaments/{tid}/send-next-round-emails", headers=auth_headers)
        assert r.status_code == 200
        assert r.json()["pushed"] == 2
        assert "vs" in push_send.call_args.kwargs["body"]

    def test_login_codes_stay_email_only(self, client: TestClient, auth_headers: dict) -> None:
        tid, _ = self._setup(client, auth_headers, "push_first")
        with (
            patch("backend.api.routes_crud.email_is_configured", return_value=True),
            patch("backend.api.routes_crud.send_email", new_callable=AsyncMock, return_value=True),
            patch("backend.api.player_delivery.send_push_to_players") as push_send,
        ):
            r = client.post(f"/api/tournaments/{tid}/send-all-emails", headers=auth_headers)
        assert r.status_code == 200
        assert r.json()["sent"] == 2
        push_send.assert_not_called()


class TestPushTexts:
    def test_long_message_is_clipped(self) -> None:
        clipped = clip_push("ж" * 3000)
        assert len(clipped) == PUSH_BODY_MAX
        assert clipped.endswith("…")

    def test_short_message_whitespace_is_collapsed(self) -> None:
        assert clip_push("Hello\n\n  players") == "Hello players"

    @pytest.mark.parametrize(
        ("lang", "expected"),
        [
            ("en", "Round 2: With Bob vs Carla & Dan, court 1"),
            ("es", "Ronda 2: Con Bob vs Carla & Dan, cancha 1"),
            ("ru", "Раунд 2: Партнёр: Bob, соперники: Carla & Dan, корт 1"),
        ],
    )
    def test_next_round_text(self, lang: str, expected: str) -> None:
        info = [{"teammates": "Bob", "opponents": "Carla & Dan", "court": "1", "round_number": 2}]
        assert push_next_round(lang, 2, info) == expected

    def test_next_round_uses_the_match_round_label(self) -> None:
        info = [{"opponents": "Carla", "round_label": "Final", "bye": False}]
        assert push_next_round("en", 3, info) == "Final: vs Carla"

    def test_results_text(self) -> None:
        assert push_results("en", 2, 8) == "Final results are in: you finished 2 of 8."


@contextmanager
def _alerts(*, email: bool = True) -> Iterator[tuple[MagicMock, MagicMock]]:
    """Capture what the automatic alerts send: one email batch and one push call per alert."""
    with (
        patch("backend.api.player_delivery.email_is_configured", return_value=email),
        patch("backend.api.player_delivery.is_push_available", return_value=True),
        patch("backend.api.push_events.send_emails_background") as mail,
        patch("backend.api.push_events.send_push_to_players") as push_send,
    ):
        yield mail, push_send


class TestActionAlerts:
    """Each automatic alert goes out by its own method."""

    def _setup(self, client: TestClient, headers: dict, mode: str | None) -> tuple[str, dict[str, str], list[Match]]:
        """Alice has notifications on and an email, Bob only an email; they play Charlie and Dave."""
        tid = _create(client, headers)
        ids = _ids(client, tid, headers)
        save_subscription(tid, ids["Alice"], _SUB)
        if mode:
            kinds = (*_ACTIONS, "score_confirmed", "finished", "announcement")
            _set_methods(client, tid, headers, **dict.fromkeys(kinds, mode))
        p = {name: Player(id=pid, name=name) for name, pid in ids.items()}
        match = Match(team1=[p["Alice"], p["Bob"]], team2=[p["Charlie"], p["Dave"]], round_number=2)
        match.score = (6, 4)
        return tid, ids, [match]

    @pytest.mark.parametrize(
        ("mode", "emailed", "pushes"),
        [
            (None, ["alice@test.com", "bob@test.com"], 1),
            ("both", ["alice@test.com", "bob@test.com"], 1),
            ("push_first", ["bob@test.com"], 1),
            ("email", ["alice@test.com", "bob@test.com"], 0),
            ("push", [], 1),
            ("off", [], 0),
        ],
    )
    def test_match_ready_by_mode(
        self, client: TestClient, auth_headers: dict, mode: str | None, emailed: list[str], pushes: int
    ) -> None:
        tid, _, matches = self._setup(client, auth_headers, mode)
        with _alerts() as (mail, push_send):
            notify_matches_ready(tid, _tournaments[tid], matches)
        assert push_send.call_count == pushes
        if not emailed:
            mail.assert_not_called()
            return
        batch = mail.call_args.args[0]
        assert sorted(e.to for e in batch) == emailed
        assert "Round 2" in batch[0].subject
        assert "Charlie &amp; Dave" in batch[0].html_body or "Charlie, Dave" in batch[0].html_body
        # An address nobody chose to share must not reach the other players.
        assert all("@test.com" not in e.html_body for e in batch)

    @pytest.mark.parametrize(("mode", "pushes"), [("email", 1), ("off", 0)])
    def test_without_email_an_alert_goes_by_push_unless_off(
        self, client: TestClient, auth_headers: dict, mode: str, pushes: int
    ) -> None:
        tid, _, matches = self._setup(client, auth_headers, mode)
        with _alerts(email=False) as (mail, push_send):
            notify_matches_ready(tid, _tournaments[tid], matches)
        mail.assert_not_called()
        assert push_send.call_count == pushes

    def test_hidden_schedule_sends_no_email(self, client: TestClient, auth_headers: dict) -> None:
        tid, _, matches = self._setup(client, auth_headers, "both")
        with _alerts() as (mail, push_send):
            notify_matches_ready(tid, {**_tournaments[tid], "tv_settings": {"hide_schedule": True}}, matches)
        mail.assert_not_called()
        push_send.assert_not_called()

    def test_score_emails_go_to_the_team_that_must_answer(self, client: TestClient, auth_headers: dict) -> None:
        tid, ids, [match] = self._setup(client, auth_headers, "both")
        data = _tournaments[tid]
        with _alerts() as (mail, _push):
            notify_score_submitted(tid, data, match, ids["Charlie"])
            match.dispute_score, match.dispute_sets = (12, 9), [(6, 4), (6, 5)]
            notify_score_disputed(tid, data, match, ids["Dave"])
        submitted, disputed = (c.args[0] for c in mail.call_args_list)
        for batch in (submitted, disputed):
            assert sorted(e.to for e in batch) == ["alice@test.com", "bob@test.com"]
        assert "6–4" in submitted[0].html_body
        assert "6–4, 6–5" in disputed[0].html_body
        assert submitted[0].subject != disputed[0].subject

    @pytest.mark.parametrize(
        ("mode", "emails", "pushes"), [(None, 0, 3), ("both", 3, 3), ("email", 3, 0), ("off", 0, 0)]
    )
    def test_confirmed_finished_and_announcement(
        self, client: TestClient, auth_headers: dict, mode: str | None, emails: int, pushes: int
    ) -> None:
        tid, ids, [match] = self._setup(client, auth_headers, mode)
        data = _tournaments[tid]
        with _alerts() as (mail, push_send), patch("backend.api.push_events.send_push_to_tournament") as everyone:
            notify_score_accepted(tid, data, match, ids["Charlie"])
            notify_champion(tid, data, ["Alice", "Bob"])
            notify_announcement(tid, data, "a1", "**Lunch** at 2\n\nSee [the menu](https://x.test/a_b_c)")
        assert mail.call_count == emails
        assert push_send.call_count + everyone.call_count == pushes
        if not emails:
            return
        confirmed, finished, announcement = (c.args[0] for c in mail.call_args_list)
        for batch in (confirmed, finished, announcement):
            assert sorted(e.to for e in batch) == ["alice@test.com", "bob@test.com"]
        assert "Score confirmed" in confirmed[0].subject
        assert "Alice &amp; Bob" in finished[0].html_body
        assert "Lunch at 2\n\nSee the menu (https://x.test/a_b_c)" in announcement[0].html_body

    def test_new_round_emails_through_the_route(self, client: TestClient, auth_headers: dict) -> None:
        """The whole path, up to the email batch handed to the transport."""
        body = {
            "player_names": ["Alice", "Bob", "Charlie", "Dave"],
            "num_rounds": 2,
            "player_emails": {"Alice": "alice@test.com"},
        }
        tid = client.post("/api/tournaments/mexicano", json=body, headers=auth_headers).json()["id"]
        for m in client.get(f"/api/tournaments/{tid}/mex/matches", headers=auth_headers).json()["current_matches"]:
            score = {"match_id": m["id"], "score1": 16, "score2": 16}
            assert client.post(f"/api/tournaments/{tid}/mex/record", json=score, headers=auth_headers).is_success
        with (
            patch("backend.api.player_delivery.email_is_configured", return_value=True),
            patch("backend.email.is_configured", return_value=True),
            patch("backend.email.send_emails", new_callable=AsyncMock) as batch,
        ):
            r = client.post(f"/api/tournaments/{tid}/mex/next-round", json={}, headers=auth_headers)
        assert r.status_code == 200, r.text
        assert [e.to for e in batch.call_args.args[0]] == ["alice@test.com"]

    @pytest.mark.parametrize("reason", ["review", "disputed", "confirmed"])
    @pytest.mark.parametrize("lang", ["en", "es", "ru"])
    def test_score_email_escapes_names(self, lang: str, reason: str) -> None:
        _, html = render_score_email(
            tournament_name="Cup", player_name="<b>", team1="A", team2="B", score_text="6–4", reason=reason, lang=lang
        )
        assert "&lt;b&gt;" in html
