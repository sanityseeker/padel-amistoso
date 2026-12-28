"""The ``.ics`` file of a dated lobby or tournament."""

from __future__ import annotations

from datetime import datetime, timezone

from backend.api.calendar_file import build_calendar
from backend.api.event_time import EventDetails

_DETAILS = EventDetails(starts_at="2030-07-10T16:00:00Z", timezone="Europe/Madrid")


def _unfold(body: str) -> list[str]:
    return body.replace("\r\n ", "").split("\r\n")


class TestFormat:
    def test_lines_and_default_length(self) -> None:
        body = build_calendar(
            entity_id="abc",
            name="Cup",
            details=_DETAILS,
            url="https://x.test/tv/abc",
            now=datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        )
        assert body.endswith("END:VCALENDAR\r\n")
        assert "\n" not in body.replace("\r\n", "")
        lines = _unfold(body)
        for line in (
            "UID:abc@amistoso",
            "DTSTAMP:20300102T030405Z",
            "DTSTART:20300710T160000Z",
            "DURATION:PT2H",
            "SUMMARY:Cup",
            "URL:https://x.test/tv/abc",
        ):
            assert line in lines

    def test_end_time(self) -> None:
        details = _DETAILS.model_copy(update={"ends_at": "2030-07-10T19:00:00Z"})
        lines = _unfold(build_calendar(entity_id="a", name="Cup", details=details, url=""))
        assert "DTEND:20300710T190000Z" in lines
        assert not any(line.startswith(("DURATION", "URL")) for line in lines)

    def test_escaping_and_injection(self) -> None:
        details = _DETAILS.model_copy(update={"location": "A; B, C\\D\r\nBEGIN:VEVENT"})
        body = build_calendar(entity_id="a", name="Cup\r\nEND:VCALENDAR\x07", details=details, url="")
        lines = _unfold(body)
        assert lines.count("BEGIN:VEVENT") == 1
        assert lines.count("END:VCALENDAR") == 1
        assert "SUMMARY:Cup\\nEND:VCALENDAR" in lines
        assert "LOCATION:A\\; B\\, C\\\\D\\nBEGIN:VEVENT" in lines

    def test_folding_keeps_cyrillic_characters_whole(self) -> None:
        name = "Турнир по паделу " * 12
        body = build_calendar(entity_id="a", name=name, details=_DETAILS, url="")
        for raw in body.encode().split(b"\r\n"):
            assert len(raw) <= 75
            raw.decode()  # a cut character would fail here
        assert f"SUMMARY:{name}" in _unfold(body)


class TestRoutes:
    def test_lobby_by_id_and_alias(self, client, auth_headers) -> None:
        res = client.post(
            "/api/registrations",
            json={"name": "Friday", "starts_at": "2030-07-10T18:00", "timezone": "Europe/Madrid", "location": "Hall"},
            headers=auth_headers,
        )
        rid = res.json()["id"]
        client.put(f"/api/registrations/{rid}/alias", json={"alias": "fri"}, headers=auth_headers)
        for slug in (rid, "fri"):
            out = client.get(f"/api/registrations/{slug}/calendar.ics")
            assert out.status_code == 200
            assert out.headers["content-type"] == "text/calendar; charset=utf-8"
            assert out.headers["content-disposition"] == 'inline; filename="event.ics"'
            assert out.headers["cache-control"] == "no-cache"
            assert "DTSTART:20300710T160000Z" in out.text
            assert "URL:https://testserver/register/fri" in out.text.replace("http://", "https://")

    def test_private_tournament_by_link_and_no_player_data(self, client, auth_headers) -> None:
        res = client.post(
            "/api/tournaments/group-playoff",
            json={
                "name": "Secret Cup",
                "player_names": ["Zelda", "Yuri", "Xavi", "Wren"],
                "num_groups": 1,
                "public": False,
                "starts_at": "2030-07-10T18:00",
            },
            headers=auth_headers,
        )
        tid = res.json()["id"]
        client.put(f"/api/tournaments/{tid}/alias", json={"alias": "secret-cup"}, headers=auth_headers)
        for slug in (tid, "secret-cup"):
            out = client.get(f"/api/tournaments/{slug}/calendar.ics")
            assert out.status_code == 200
            assert "Secret Cup" in out.text
            assert "Zelda" not in out.text

    def test_without_a_date_or_an_event(self, client, auth_headers) -> None:
        rid = client.post("/api/registrations", json={"name": "x"}, headers=auth_headers).json()["id"]
        assert client.get(f"/api/registrations/{rid}/calendar.ics").status_code == 404
        assert client.get("/api/registrations/nope/calendar.ics").status_code == 404
        assert client.get("/api/tournaments/nope/calendar.ics").status_code == 404
