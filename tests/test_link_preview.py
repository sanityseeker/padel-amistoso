"""Open Graph tags in the shell of the sign-up, tournament and club pages."""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

import backend.api as api_module
import backend.api.link_preview as preview_module
from backend.api import app

SHELL = '<!doctype html><html><head><title>Torneos</title></head><body><div id="react-test"></div></body></html>'


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture(autouse=True)
def react_build(tmp_path, monkeypatch):
    build = tmp_path / "react-dist"
    build.mkdir()
    (build / "index.html").write_text(SHELL)
    monkeypatch.setattr(api_module, "ADMIN_BUILD_DIR", build)
    monkeypatch.setattr(api_module.config, "DEMO_INSTANCE", False)


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, str] = {}
        self.scripts = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "script":
            self.scripts += 1
        if tag == "meta":
            self.meta[values.get("property") or values.get("name") or ""] = values.get("content") or ""


def _tags(response) -> dict[str, str]:
    parser = _Tags()
    parser.feed(response.text)
    return parser.meta


def _lobby(client, headers, **extra) -> str:
    body = {"name": "Friday Padel", "listed": True, **extra}
    res = client.post("/api/registrations", json=body, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _club(client, headers, slug: str, **patch) -> tuple[str, str]:
    community = client.post("/api/communities", json={"name": "Town"}, headers=headers).json()["id"]
    club_id = client.post("/api/clubs", json={"community_id": community, "name": "Club Norte"}, headers=headers).json()[
        "id"
    ]
    assert client.patch(f"/api/clubs/{club_id}/slug", json={"slug": slug}, headers=headers).status_code == 200
    return community, club_id


class TestLobbyPreview:
    def test_tags_and_language(self, client, auth_headers) -> None:
        community, club_id = _club(client, auth_headers, "norte")
        rid = _lobby(
            client,
            auth_headers,
            community_id=community,
            club_id=club_id,
            starts_at="2030-07-10T18:00",
            timezone="Europe/Madrid",
            location="Court 3",
        )
        response = client.get(f"/register/{rid}")
        tags = _tags(response)
        assert tags["og:title"] == "Friday Padel"
        assert tags["og:description"] == "Wed 10 Jul 2030, 18:00 · Court 3 · Club Norte"
        assert tags["og:type"] == "website"
        assert tags["og:site_name"] == "Torneos Amistosos"
        assert tags["og:url"] == f"https://testserver/register/{rid}" or tags["og:url"].endswith(f"/register/{rid}")
        assert tags["og:image"].endswith("/icon-512.png")
        assert tags["twitter:card"] == "summary"
        assert "robots" not in tags
        assert "Accept-Language" in response.headers["vary"]
        assert "<title>Torneos</title>" in response.text

        spanish = _tags(client.get(f"/register/{rid}", headers={"accept-language": "es-ES,es;q=0.9,en;q=0.8"}))
        assert spanish["og:description"].startswith("mié 10 jul 2030, 18:00")
        russian = _tags(client.get(f"/register/{rid}", headers={"accept-language": "de, ru;q=0.5"}))
        assert russian["og:description"].startswith("ср, 10 июл. 2030, 18:00")

    def test_alias_first_segment_and_sport(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers, listed=False, sport="tennis")
        client.put(f"/api/registrations/{rid}/alias", json={"alias": "fri"}, headers=auth_headers)
        for path in ("/register/fri", f"/register/{rid}/extra"):
            tags = _tags(client.get(path))
            assert (tags["og:title"], tags["og:description"], tags["robots"]) == ("Friday Padel", "Tennis", "noindex")

    def test_hostile_name_is_escaped(self, client, auth_headers) -> None:
        name = '"><script>alert(1)</script></head>\r\n\x00x'
        rid = _lobby(client, auth_headers, name=name, location="<b>")
        response = client.get(f"/register/{rid}")
        parser = _Tags()
        parser.feed(response.text)
        assert parser.scripts == 0
        assert response.text.count("</head>") == 1
        assert "<script>" not in response.text and "<b>" not in response.text
        assert parser.meta["og:title"] == '"><script>alert(1)</script></head> x'

    def test_token_in_the_query_stays_out(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers)
        response = client.get(f"/register/{rid}?token=SECRET-TOKEN")
        assert "SECRET-TOKEN" not in response.text
        assert "og:title" in response.text

    def test_etag_follows_the_event(self, client, auth_headers) -> None:
        rid = _lobby(client, auth_headers, starts_at="2030-07-10T18:00")
        first = client.get(f"/register/{rid}")
        again = client.get(f"/register/{rid}", headers={"if-none-match": first.headers["etag"]})
        assert again.status_code == 304
        client.patch(f"/api/registrations/{rid}", json={"starts_at": "2030-07-11T18:00"}, headers=auth_headers)
        changed = client.get(f"/register/{rid}", headers={"if-none-match": first.headers["etag"]})
        assert changed.status_code == 200
        assert changed.headers["etag"] != first.headers["etag"]

    def test_unknown_address_and_lookup_error_give_the_plain_shell(self, client, auth_headers, monkeypatch) -> None:
        rid = _lobby(client, auth_headers)
        unknown = client.get("/register/nothing")
        assert (unknown.status_code, unknown.text) == (200, SHELL)

        def _boom(_slug: str) -> None:
            raise RuntimeError("database gone")

        monkeypatch.setattr(preview_module, "_register_preview", _boom)
        broken = client.get(f"/register/{rid}")
        assert (broken.status_code, broken.text) == (200, SHELL)


class TestTournamentAndClubPreview:
    def test_tournament_by_alias_and_id(self, client, auth_headers) -> None:
        tid = client.post(
            "/api/tournaments/mexicano",
            json={"name": "Cup", "player_names": ["A", "B", "C", "D"], "location": "Hall"},
            headers=auth_headers,
        ).json()["id"]
        client.put(f"/api/tournaments/{tid}/alias", json={"alias": "cup"}, headers=auth_headers)
        for path in (f"/tv/{tid}", "/tv/cup?player_token=abc"):
            tags = _tags(client.get(path))
            assert (tags["og:title"], tags["og:description"]) == ("Cup", "Hall")
            assert "robots" not in tags
            assert "abc" not in tags["og:url"]

    def test_club_by_path_and_subdomain(self, client, auth_headers) -> None:
        _community, club_id = _club(client, auth_headers, "norte")
        res = client.patch(
            f"/api/clubs/{club_id}/landing", json={"description": "We play. " * 50}, headers=auth_headers
        )
        assert res.status_code == 200, res.text
        by_path = _tags(client.get("/club/norte"))
        host = client.get("/", headers={"host": "norte.example.com"})
        by_host = _tags(host)
        for tags in (by_path, by_host):
            assert tags["og:title"] == "Club Norte"
            assert tags["og:description"].startswith("We play.")
            assert len(tags["og:description"]) <= 200
            assert "robots" not in tags
        assert re.search(r'<meta name="amistoso-club" content="norte">', host.text)
        assert by_host["og:url"].endswith("norte.example.com/")
