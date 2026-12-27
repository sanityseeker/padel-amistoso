"""Partner sign-up: the switch, the pair rules, the player routes and the messages."""

from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

import backend.api.db as db_mod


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
