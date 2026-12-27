"""The automatic reminder of the day before an event."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

import backend.api.player_secret_store as ps_mod
from backend.api.db import get_db
from backend.api.event_reminders import is_due, run_due_reminders
from backend.api.event_time import EventDetails

# conftest replaces the reader with an in-memory one; a conversion writes to the database.
from backend.api.player_secret_store import get_secrets_for_tournament as real_get_secrets
from backend.api.push import save_subscription
from backend.api.state import _tournaments

_START = "2030-07-10T18:00"
_PLAYERS = ["Ana", "Ben", "Cleo", "Dan"]
_SUB = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "k", "auth": "a"}}


def _at(day: int, hour: int, minute: int = 0, zone: str = "Europe/Madrid") -> datetime:
    return datetime(2030, 7, day, hour, minute, tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)


_DUE = _at(9, 10)


class _Sent:
    def __init__(self) -> None:
        self.tournament_mail = MagicMock()
        self.lobby_mail = AsyncMock(return_value=(0, 0))

    def mails(self) -> list[tuple[str, str]]:
        """(recipient, subject) of everything sent so far."""
        out = [(e.to, e.subject) for call in self.tournament_mail.call_args_list for e in call.args[0]]
        out += [(to, subject) for call in self.lobby_mail.await_args_list for to, subject, _body in call.args[0]]
        return out


@pytest.fixture
def sent() -> Iterator[_Sent]:
    record = _Sent()
    with (
        patch("backend.api.player_delivery.email_is_configured", return_value=True),
        patch("backend.api.event_reminders.email_is_configured", return_value=True),
        patch("backend.api.push_events.send_emails_background", record.tournament_mail),
        patch("backend.api.event_reminders._send_emails_bounded", record.lobby_mail),
    ):
        yield record


def _run(now: datetime) -> int:
    return asyncio.run(run_due_reminders(now))


def _tournament(client, headers, **extra) -> str:
    body = {
        "name": "Cup",
        "player_names": _PLAYERS,
        "num_groups": 1,
        "player_emails": {"Ana": "ana@test.com", "Ben": "ben@test.com"},
        "starts_at": _START,
        "timezone": "Europe/Madrid",
        **extra,
    }
    res = client.post("/api/tournaments/group-playoff", json=body, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _lobby(client, headers, **extra) -> str:
    body = {"name": "Friday", "starts_at": _START, "timezone": "Europe/Madrid", **extra}
    res = client.post("/api/registrations", json=body, headers=headers)
    assert res.status_code == 200, res.text
    rid = res.json()["id"]
    for name in _PLAYERS:
        email = f"{name.lower()}@test.com" if name in ("Ana", "Ben") else ""
        client.post(f"/api/registrations/{rid}/register", json={"player_name": name, "email": email})
    return rid


def _convert(client, headers, rid: str, **extra) -> str:
    res = client.post(
        f"/api/registrations/{rid}/convert",
        json={"tournament_type": "group_playoff", "num_groups": 1, **extra},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    return res.json()["tournament_id"]


class TestWindow:
    @pytest.mark.parametrize(
        ("now", "due"),
        [
            (_at(9, 8, 59), False),
            (_at(9, 9), True),
            (_at(9, 19, 59), True),
            (_at(9, 20), False),
            (_at(8, 10), False),
            (_at(10, 10), False),
        ],
    )
    def test_day_before_in_madrid(self, now: datetime, due: bool) -> None:
        details = EventDetails(starts_at="2030-07-10T16:00:00Z", timezone="Europe/Madrid")
        assert is_due(details, now) is due

    def test_zone_far_from_utc(self) -> None:
        # 18:00 on the 10th in Auckland is 06:00 UTC on the 10th.
        details = EventDetails(starts_at="2030-07-10T06:00:00Z", timezone="Pacific/Auckland")
        assert is_due(details, datetime(2030, 7, 8, 22, 0, tzinfo=timezone.utc))
        assert not is_due(details, datetime(2030, 7, 9, 10, 0, tzinfo=timezone.utc))

    def test_no_date(self) -> None:
        assert not is_due(EventDetails(), _DUE)


class TestTournament:
    def test_once_per_player_over_many_runs(self, client, auth_headers, sent: _Sent) -> None:
        _tournament(client, auth_headers)
        assert _run(_DUE) == 2
        assert _run(_at(9, 11)) == 0
        assert sorted(sent.mails()) == [("ana@test.com", "Tomorrow: Cup"), ("ben@test.com", "Tomorrow: Cup")]

    def test_moved_event_reminds_again_as_new_time(self, client, auth_headers, sent: _Sent) -> None:
        tid = _tournament(client, auth_headers)
        _run(_DUE)
        url = f"/api/tournaments/{tid}/event-details"
        client.patch(url, json={"location": "Other hall"}, headers=auth_headers)
        assert _run(_at(9, 11)) == 0
        client.patch(url, json={"starts_at": "2030-07-10T20:00"}, headers=auth_headers)
        assert _run(_at(9, 12)) == 2
        assert [s for _to, s in sent.mails()].count("New time: Cup") == 2

    def test_off_claims_nothing(self, client, auth_headers, sent: _Sent) -> None:
        tid = _tournament(client, auth_headers)
        url = f"/api/tournaments/{tid}/email-settings"
        client.patch(url, json={"methods": {"event_reminder": "off"}}, headers=auth_headers)
        assert _run(_DUE) == 0
        client.patch(url, json={"methods": {"event_reminder": "email"}}, headers=auth_headers)
        assert _run(_at(9, 11)) == 2

    def test_push_only_reaches_subscribers(self, client, auth_headers, sent: _Sent) -> None:
        tid = _tournament(client, auth_headers)
        secrets = client.get(f"/api/tournaments/{tid}/player-secrets", headers=auth_headers).json()["players"]
        cleo = next(pid for pid, info in secrets.items() if info["name"] == "Cleo")
        save_subscription(tid, cleo, _SUB)
        url = f"/api/tournaments/{tid}/email-settings"
        client.patch(url, json={"methods": {"event_reminder": "push"}}, headers=auth_headers)
        with (
            patch("backend.api.event_reminders.is_push_available", return_value=True),
            patch("backend.api.push_events.send_push_to_players") as push_send,
        ):
            assert _run(_DUE) == 1
        assert push_send.call_args.kwargs["player_ids"] == {cleo}
        assert push_send.call_args.kwargs["body"].startswith("Tomorrow: Wednesday 10 July 2030, 18:00")
        assert sent.mails() == []

    def test_finished_is_skipped(self, client, auth_headers, sent: _Sent, monkeypatch) -> None:
        tid = _tournament(client, auth_headers)
        monkeypatch.setattr(type(_tournaments[tid]["tournament"]), "phase", property(lambda _self: "finished"))
        assert _run(_DUE) == 0

    def test_one_failing_event_does_not_stop_the_others(self, client, auth_headers, sent: _Sent) -> None:
        broken = _tournament(client, auth_headers)
        _tournament(client, auth_headers)
        _tournaments[broken]["email_settings"] = {"methods": {"event_reminder": "nonsense"}}
        assert _run(_DUE) == 2


class TestLobby:
    def test_eligible_players_once(self, client, auth_headers, sent: _Sent) -> None:
        rid = _lobby(client, auth_headers)
        assert _run(_DUE) == 2
        assert _run(_at(9, 11)) == 0
        assert sorted(sent.mails()) == [("ana@test.com", "Tomorrow: Friday"), ("ben@test.com", "Tomorrow: Friday")]
        _to, _subject, body = sent.lobby_mail.await_args.args[0][0]
        assert "Wednesday 10 July 2030, 18:00" in body
        assert client.get(f"/api/registrations/{rid}", headers=auth_headers).status_code == 200

    def test_switch_off_and_archived(self, client, auth_headers, sent: _Sent) -> None:
        off = _lobby(client, auth_headers)
        client.patch(f"/api/registrations/{off}/email-settings", json={"event_reminder": False}, headers=auth_headers)
        archived = _lobby(client, auth_headers, name="Old")
        client.patch(f"/api/registrations/{archived}", json={"archived": True}, headers=auth_headers)
        assert _run(_DUE) == 0
        settings = client.get(f"/api/registrations/{off}/email-settings", headers=auth_headers).json()
        assert settings["event_reminder"] is False

    def test_profile_push(self, client, auth_headers, sent: _Sent) -> None:
        rid = _lobby(client, auth_headers)
        with get_db() as conn:
            conn.execute("UPDATE registrants SET profile_id = 'p1' WHERE player_name = 'Cleo'")
        with (
            patch("backend.api.event_reminders.is_push_available", return_value=True),
            patch("backend.api.event_reminders.get_profile_subscriptions", return_value=[_SUB]),
            patch("backend.api.event_reminders.send_push_to_profile") as push_send,
        ):
            assert _run(_DUE) == 3
        assert push_send.call_args.args == ("p1",)
        assert push_send.call_args.kwargs["url"] == f"/player/matches/registration/{rid}"


class TestConversion:
    @pytest.fixture(autouse=True)
    def _database_secrets(self, monkeypatch) -> None:
        monkeypatch.setattr(ps_mod, "get_secrets_for_tournament", real_get_secrets)

    def test_mexicano_teams_remind_both_members(self, client, auth_headers, sent: _Sent) -> None:
        rid = _lobby(client, auth_headers)
        _convert(
            client,
            auth_headers,
            rid,
            tournament_type="mexicano",
            team_mode=True,
            teams=[["Ana", "Ben"], ["Cleo", "Dan"]],
            num_rounds=3,
        )
        _run(_DUE)
        assert sorted(to for to, _ in sent.mails()) == ["ana@test.com", "ben@test.com"]

    def test_converted_lobby_reminds_only_through_tournaments(self, client, auth_headers, sent: _Sent) -> None:
        rid = _lobby(client, auth_headers)
        _convert(client, auth_headers, rid, tournament_type="playoff", team_mode=True, player_names=["Ben", "Cleo"])
        assert _run(_DUE) == 1
        assert [to for to, _subject in sent.mails()] == ["ben@test.com"]

    def test_reminder_sent_before_conversion_is_not_repeated(self, client, auth_headers, sent: _Sent) -> None:
        rid = _lobby(client, auth_headers)
        assert _run(_DUE) == 2
        _convert(client, auth_headers, rid)
        _convert(client, auth_headers, rid)
        assert _run(_at(9, 11)) == 0

    def test_two_tournaments_at_different_times(self, client, auth_headers, sent: _Sent) -> None:
        rid = _lobby(client, auth_headers)
        _convert(client, auth_headers, rid)
        _convert(client, auth_headers, rid, starts_at="2030-07-10T20:00")
        assert _run(_DUE) == 4
        assert {subject for _to, subject in sent.mails()} == {"Tomorrow: Friday"}

    def test_new_time_after_a_lobby_reminder(self, client, auth_headers, sent: _Sent) -> None:
        rid = _lobby(client, auth_headers)
        _run(_DUE)
        _convert(client, auth_headers, rid, starts_at="2030-07-10T09:00")
        assert _run(_at(9, 11)) == 2
        assert [subject for _to, subject in sent.mails()].count("New time: Friday") == 2

    def test_lobby_switch_off_follows_into_the_tournament(self, client, auth_headers, sent: _Sent) -> None:
        rid = _lobby(client, auth_headers)
        client.patch(f"/api/registrations/{rid}/email-settings", json={"event_reminder": False}, headers=auth_headers)
        tid = _convert(client, auth_headers, rid)
        settings = client.get(f"/api/tournaments/{tid}/email-settings", headers=auth_headers).json()
        assert settings["methods"]["event_reminder"] == "off"
        assert _run(_DUE) == 0


class TestConfirmationEmail:
    def test_shows_date_place_and_calendar_link(self, client, auth_headers) -> None:
        with (
            patch("backend.email.SITE_URL", "https://x.test"),
            patch("backend.api.routes_registration.send_email_background") as mail,
        ):
            res = client.post(
                "/api/registrations",
                json={"name": "F", "starts_at": _START, "location": "<Hall>", "auto_send_email": True},
                headers=auth_headers,
            )
            rid = res.json()["id"]
            client.post(f"/api/registrations/{rid}/register", json={"player_name": "Ana", "email": "a@test.com"})
            client.post(
                f"/api/registrations/{rid}/registrant",
                json={"player_name": "Ben", "email": "b@test.com"},
                headers=auth_headers,
            )
        assert mail.call_count == 2
        for call in mail.call_args_list:
            body = call.args[2]
            assert "Wednesday 10 July 2030, 18:00" in body
            assert "&lt;Hall&gt;" in body
            assert f"https://x.test/api/registrations/{rid}/calendar.ics" in body
