"""Partner sign-up: the switch, the pair rules, the player routes and the messages."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

import backend.api.db as db_mod
import backend.api.partner_notices as partner_notices
import backend.api.partner_store as ps
from backend.api.schemas import EmailSettings


def _lobby(client: TestClient, auth_headers: dict, **fields) -> str:
    body = {"name": "Pairs night", "partner_signup": True, **fields}
    res = client.post("/api/registrations", json=body, headers=auth_headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


class TestSwitch:
    def test_off_by_default_and_round_trips(self, client: TestClient, auth_headers: dict) -> None:
        rid = _lobby(client, auth_headers, partner_signup=False)
        assert client.get(f"/api/registrations/{rid}/public").json()["partner_signup"] is False
        res = client.patch(f"/api/registrations/{rid}", json={"partner_signup": True}, headers=auth_headers)
        assert res.status_code == 200
        assert client.get(f"/api/registrations/{rid}/public").json()["partner_signup"] is True
        assert client.get(f"/api/registrations/{rid}", headers=auth_headers).json()["partner_signup"] is True
        listed = client.get("/api/registrations", headers=auth_headers).json()
        assert listed[0]["partner_signup"] is True

    def test_repeat_copies_the_switch(self, client: TestClient, auth_headers: dict) -> None:
        rid = _lobby(client, auth_headers)
        res = client.post(f"/api/registrations/{rid}/repeat", json={}, headers=auth_headers)
        assert res.status_code == 200, res.text
        assert client.get(f"/api/registrations/{res.json()['id']}/public").json()["partner_signup"] is True

    def test_migration_adds_the_columns_once(self, tmp_path) -> None:
        old = sqlite3.connect(db_mod.DB_PATH)
        old.execute("ALTER TABLE registrations DROP COLUMN partner_signup")
        for col in ("partner_id", "partner_name", "partner_status"):
            old.execute(f"ALTER TABLE registrants DROP COLUMN {col}")
        old.commit()
        old.close()
        db_mod.close_thread_db()
        db_mod.init_db()
        db_mod.init_db()
        with db_mod.get_db() as conn:
            reg_cols = {r[1] for r in conn.execute("PRAGMA table_info(registrations)")}
            rnt_cols = {r[1] for r in conn.execute("PRAGMA table_info(registrants)")}
        assert "partner_signup" in reg_cols
        assert {"partner_id", "partner_name", "partner_status"} <= rnt_cols


class Store:
    """A lobby in the test database, driven through ``partner_store`` without HTTP."""

    REG = "rg_store"

    def __init__(self, *names: str) -> None:
        with db_mod.get_db() as conn:
            conn.execute(
                "INSERT INTO registrations (id, name, owner, created_at) VALUES (?, 'S', 'admin', 'now')", (self.REG,)
            )
        for name in names:
            self.add(name)

    def add(self, name: str, pid: str | None = None) -> str:
        pid = pid or name.lower()
        with db_mod.get_db() as conn:
            conn.execute(
                """INSERT INTO registrants (registration_id, player_id, player_name, passphrase, token, registered_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (self.REG, pid, name, f"pp-{pid}", f"tok-{pid}", pid),
            )
        return pid

    def __call__(self, func, *args, **kwargs):
        with db_mod.get_db() as conn:
            return func(conn, self.REG, *args, **kwargs)

    def choice(self, pid: str) -> tuple[str, str, bool] | None:
        partner = self(ps.partner_state, pid).partner
        return (partner.name, partner.status, partner.registered) if partner else None

    def requests(self, pid: str) -> list[str]:
        return [r.player_id for r in self(ps.partner_state, pid).requests]


def _sent(notices: list[ps.PartnerNotice]) -> list[tuple[str, str, str]]:
    return [(n.kind, n.player_id, n.other_name) for n in notices]


class TestStore:
    def test_name_somebody_not_signed_up_then_bind(self) -> None:
        store = Store("Ana")
        assert store(ps.name_partner, "ana", "Bea") == []
        assert store.choice("ana") == ("Bea", "pending", False)
        store.add("Bea")
        assert _sent(store(ps.bind_name, "bea", "Bea")) == [("request", "bea", "Ana")]
        assert store.choice("ana") == ("Bea", "pending", True)
        assert store.requests("bea") == ["ana"]

    def test_own_name_is_refused(self) -> None:
        store = Store("José")
        for name in ("José", " josé ", "Jose"):
            with pytest.raises(ps.PartnerError) as err:
                store(ps.name_partner, "josé", name)
            assert err.value.status == 400

    def test_accents_and_case_match(self) -> None:
        store = Store("Ana", "José")
        assert _sent(store(ps.name_partner, "ana", "jose")) == [("request", "josé", "Ana")]
        assert store.choice("ana") == ("José", "pending", True)

    def test_same_name_again_sends_nothing(self) -> None:
        store = Store("Ana", "Bea")
        store(ps.name_partner, "ana", "Bea")
        assert store(ps.name_partner, "ana", "bea") == []
        store(ps.name_partner, "bea", "Cleo")
        assert store(ps.name_partner, "bea", "cleo") == []

    def test_two_players_with_the_name_are_ambiguous(self) -> None:
        store = Store("Ana", "Bea")
        store.add("bea", "bea2")
        with pytest.raises(ps.PartnerError) as err:
            store(ps.name_partner, "ana", "BEA")
        assert err.value.status == 400

    def test_mutual_naming_confirms(self) -> None:
        store = Store("Ana", "Bea")
        store(ps.name_partner, "ana", "Bea")
        assert _sent(store(ps.name_partner, "bea", "Ana")) == [("confirmed", "ana", "Bea")]
        assert store.choice("ana") == ("Bea", "confirmed", True)
        assert store.choice("bea") == ("Ana", "confirmed", True)

    def test_in_a_pair_you_cannot_name_another(self) -> None:
        store = Store("Ana", "Bea", "Cleo")
        store(ps.set_pair, "ana", "bea")
        with pytest.raises(ps.PartnerError) as err:
            store(ps.name_partner, "ana", "Cleo")
        assert err.value.status == 409
        # Naming somebody who is in a pair is not refused: that would reveal the pair.
        assert _sent(store(ps.name_partner, "cleo", "Ana")) == [("request", "ana", "Cleo")]
        with pytest.raises(ps.PartnerError) as err:
            store(ps.answer_request, "ana", "cleo", True)
        assert err.value.status == 409

    def test_confirm_declines_the_other_requests(self) -> None:
        store = Store("Ana", "Bea", "Cleo", "Dina")
        store(ps.name_partner, "ana", "Bea")
        store(ps.name_partner, "cleo", "Bea")
        store(ps.name_partner, "dina", "Ana")
        store(ps.name_partner, "bea", "Cleo")  # mutual with Cleo
        assert store.choice("bea") == ("Cleo", "confirmed", True)
        assert store.choice("ana") == ("Bea", "declined", False)
        assert store.choice("dina") == ("Ana", "pending", True)

    def test_answer_needs_a_pending_request(self) -> None:
        store = Store("Ana", "Bea")
        with pytest.raises(ps.PartnerError) as err:
            store(ps.answer_request, "bea", "ana", True)
        assert err.value.status == 404

    def test_decline(self) -> None:
        store = Store("Ana", "Bea")
        store(ps.name_partner, "ana", "Bea")
        assert _sent(store(ps.answer_request, "bea", "ana", False)) == [("declined", "ana", "Bea")]
        assert store.choice("ana") == ("Bea", "declined", False)
        assert store.choice("bea") is None

    def test_remove_ends_the_pair(self) -> None:
        store = Store("Ana", "Bea")
        store(ps.set_pair, "ana", "bea")
        assert _sent(store(ps.remove_partner, "ana")) == [("left", "bea", "Ana")]
        assert store.choice("ana") is None
        assert store.choice("bea") == ("Ana", "left", False)
        assert store(ps.remove_partner, "bea") == []
        assert store.choice("bea") is None

    def test_release_tells_only_a_confirmed_partner(self) -> None:
        store = Store("Ana", "Bea", "Cleo")
        store(ps.set_pair, "ana", "bea")
        store(ps.name_partner, "cleo", "Ana")
        assert _sent(store(ps.release_player, "ana", "Ana")) == [("left", "bea", "Ana")]
        assert store.choice("bea") == ("Ana", "left", False)
        assert store.choice("cleo") == ("Ana", "left", False)
        assert store.choice("ana") is None

    def test_release_can_erase_the_name(self) -> None:
        store = Store("Ana", "Bea", "Cleo", "Dina")
        store(ps.set_pair, "ana", "bea")
        store(ps.name_partner, "cleo", "Ana")
        store(ps.answer_request, "ana", "cleo", False)  # declined: name kept without a link
        store(ps.release_player, "ana", "Ana", erase_as="Anon")
        with db_mod.get_db() as conn:
            names = [r[0] for r in conn.execute("SELECT partner_name FROM registrants WHERE partner_name IS NOT NULL")]
        assert names == ["Anon", "Anon"]

    def test_organizer_pairing_replaces_partners_and_requests(self) -> None:
        store = Store("Ana", "Bea", "Cleo", "Dina", "Eva")
        store(ps.set_pair, "ana", "bea")
        store(ps.set_pair, "cleo", "dina")
        store(ps.name_partner, "eva", "Ana")
        store(ps.set_pair, "ana", "cleo")
        assert store.choice("ana") == ("Cleo", "confirmed", True)
        assert store.choice("bea") == ("Ana", "left", False)
        assert store.choice("dina") == ("Cleo", "left", False)
        assert store.choice("eva") == ("Ana", "declined", False)
        store(ps.set_pair, "ana", None)
        assert store.choice("ana") is None and store.choice("cleo") is None

    def test_rename_keeps_the_pair(self) -> None:
        store = Store("Ana", "Bea")
        store(ps.set_pair, "ana", "bea")
        with db_mod.get_db() as conn:
            conn.execute("UPDATE registrants SET player_name = 'Beatriz' WHERE player_id = 'bea'")
        assert store.choice("ana") == ("Beatriz", "confirmed", True)

    def test_broken_links_read_as_left(self) -> None:
        store = Store("Ana", "Bea", "Cleo")
        store(ps.set_pair, "ana", "bea")
        store(ps.name_partner, "cleo", "Bea")
        with db_mod.get_db() as conn:
            conn.execute("DELETE FROM registrants WHERE player_id = 'bea'")  # without release_player
        assert store.choice("ana") == ("Bea", "left", False)
        assert store.choice("cleo") == ("Bea", "left", False)
        with db_mod.get_db() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM registrants")]
        assert {pid: c.status for pid, c in ps.admin_partners(rows).items()} == {"ana": "left", "cleo": "left"}

    def test_two_people_name_the_same_unknown_name(self) -> None:
        store = Store("Ana", "Cleo")
        store(ps.name_partner, "ana", "Bea")
        store(ps.name_partner, "cleo", "Bea")
        store.add("Bea")
        assert [n.other_name for n in store(ps.bind_name, "bea", "Bea")] == ["Ana", "Cleo"]
        assert store.requests("bea") == ["ana", "cleo"]


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> dict[str, list]:
    """Catch partner messages: emails, and pushes to the profiles in ``subscribed``."""
    box: dict[str, list] = {"email": [], "push": [], "subscribed": []}

    def email(to: str, subject: str, body: str, **_: object) -> None:
        box["email"].append((to, subject, body))

    def push(profile_id: str, title: str, body: str, url: str, tag: str) -> bool:
        if profile_id not in box["subscribed"]:
            return False
        box["push"].append((profile_id, body, url, tag))
        return True

    monkeypatch.setattr(partner_notices, "send_email_background", email)
    monkeypatch.setattr(partner_notices, "send_push_to_profile", push)
    return box


class TestMessages:
    REG = {"id": "rg_store", "name": "Pairs <b>", "alias": "pairs"}

    def _send(self, *notices: ps.PartnerNotice) -> None:
        partner_notices.send_partner_notices(self.REG, EmailSettings(), list(notices))

    def _player(self, **fields: str) -> None:
        Store("Bea")
        with db_mod.get_db() as conn:
            for column, value in fields.items():
                conn.execute(f"UPDATE registrants SET {column} = ?", (value,))

    def test_email_in_the_players_language_with_names_escaped(self, outbox: dict[str, list]) -> None:
        self._player(email="bea@example.com", lang="es")
        self._send(ps.PartnerNotice("request", "bea", "<script>Ana"))
        ((to, subject, body),) = outbox["email"]
        assert to == "bea@example.com"
        assert subject.startswith("Tu compañero")
        assert "&lt;script&gt;Ana quiere jugar contigo." in body
        assert "<script>" not in body and "<b>" not in body

    def test_push_stops_the_email(self, outbox: dict[str, list]) -> None:
        self._player(email="bea@example.com", profile_id="prof")
        outbox["subscribed"].append("prof")
        self._send(ps.PartnerNotice("confirmed", "bea", "Ana"))
        assert outbox["push"] == [
            ("prof", "Ana confirmed. You are partners now.", "/register/pairs", "rg_store-partner")
        ]
        assert outbox["email"] == []

    def test_profile_without_push_gets_the_email(self, outbox: dict[str, list]) -> None:
        self._player(email="bea@example.com", profile_id="prof")
        self._send(ps.PartnerNotice("left", "bea", "Ana"))
        assert len(outbox["email"]) == 1

    def test_no_address_no_message_and_unknown_player_is_skipped(self, outbox: dict[str, list]) -> None:
        self._player()
        self._send(ps.PartnerNotice("left", "bea", "Ana"), ps.PartnerNotice("left", "gone", "Ana"))
        assert outbox["email"] == []

    def test_the_sixth_message_in_an_hour_is_skipped(self, outbox: dict[str, list]) -> None:
        self._player(email="bea@example.com")
        for _ in range(6):
            self._send(ps.PartnerNotice("request", "bea", "Ana"))
        assert len(outbox["email"]) == 5
