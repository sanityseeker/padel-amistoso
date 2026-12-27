"""The play-off result in ``player_history`` outlives its tournament."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

import backend.api.db as db_mod
import backend.api.player_secret_store as ps_mod
import backend.api.routes_crud as crud_mod
import backend.api.state as state_mod
from backend.api.player_secret_store import delete_secrets_for_tournament as _real_delete_secrets
from backend.api.routes_player_space import _backfill_finished_secrets
from backend.api.state import _save_tournament as _real_save_tournament
from backend.auth.security import create_profile_token

PLAYERS = ["Alice", "Bob", "Carol", "Dave"]


def _insert_profile(profile_id: str, name: str) -> None:
    with db_mod.get_db() as conn:
        conn.execute(
            "INSERT INTO player_profiles (id, passphrase, name, created_at) VALUES (?, ?, ?, datetime('now'))",
            (profile_id, f"pp-{profile_id}", name),
        )


def _history(tid: str) -> dict[str, sqlite3.Row]:
    with db_mod.get_db() as conn:
        rows = conn.execute("SELECT * FROM player_history WHERE entity_id = ?", (tid,)).fetchall()
    return {row["player_name"]: row for row in rows}


def _hub_entry(client: TestClient, profile_id: str, tid: str) -> dict:
    headers = {"Authorization": f"Bearer {create_profile_token(profile_id)}"}
    res = client.get("/api/player-profile/space", headers=headers)
    assert res.status_code == 200, res.text
    return next(e for e in res.json()["entries"] if e["entity_id"] == tid and e["status"] == "finished")


def _finished_playoff(client: TestClient, auth_headers: dict, monkeypatch: pytest.MonkeyPatch) -> str:
    """A played-out four-player play-off; every player has a Hub profile named after them."""
    # conftest stubs persistence and secrets; the finish and delete paths need the real ones.
    monkeypatch.setattr(state_mod, "_save_tournament", _real_save_tournament)
    monkeypatch.setattr(crud_mod, "delete_secrets_for_tournament", _real_delete_secrets)
    res = client.post(
        "/api/tournaments/playoff",
        json={"name": "Stage Cup", "participant_names": PLAYERS, "court_names": ["Court 1"]},
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    tid = res.json()["id"]
    players = client.get(f"/api/tournaments/{tid}/player-secrets", headers=auth_headers).json()["players"]
    for info in players.values():
        _insert_profile(info["name"].lower(), info["name"])
    with db_mod.get_db() as conn:
        conn.executemany(
            "INSERT INTO player_secrets (tournament_id, player_id, player_name, passphrase, token, profile_id)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (tid, pid, info["name"], info["passphrase"], info["token"], info["name"].lower())
                for pid, info in players.items()
            ],
        )
    while pending := client.get(f"/api/tournaments/{tid}/po/playoffs").json()["pending"]:
        res = client.post(
            f"/api/tournaments/{tid}/po/record",
            json={"match_id": pending[0]["id"], "score1": 6, "score2": 3},
            headers=auth_headers,
        )
        assert res.status_code == 200, res.text
    return tid


def _delete(client: TestClient, auth_headers: dict, tid: str) -> None:
    res = client.delete(f"/api/tournaments/{tid}", headers=auth_headers)
    assert res.status_code == 200, res.text
    assert tid not in state_mod._tournaments


class TestStoredStage:
    def test_stored_at_finish_and_kept_after_delete(self, client, auth_headers, monkeypatch):
        tid = _finished_playoff(client, auth_headers, monkeypatch)

        stored = {name: (row["playoff_stage"], row["playoff_stage_rank"]) for name, row in _history(tid).items()}
        assert sorted(stored.values()) == [("Champion", 0), ("Final", 2), ("Semi-Final", 3), ("Semi-Final", 3)]

        _delete(client, auth_headers, tid)

        for name, (stage, rank) in stored.items():
            entry = _hub_entry(client, name.lower(), tid)
            assert entry["entity_deleted"] is True
            assert (entry["playoff_stage"], entry["playoff_stage_rank"]) == (stage, rank)

    def test_delete_fills_rows_stored_without_it(self, client, auth_headers, monkeypatch):
        tid = _finished_playoff(client, auth_headers, monkeypatch)
        stored = {name: row["playoff_stage"] for name, row in _history(tid).items()}
        claimed = next(name for name, stage in stored.items() if stage == "Champion")
        # As written before the columns existed. A claimed participation has no secret left either.
        with db_mod.get_db() as conn:
            conn.execute("UPDATE player_history SET playoff_stage = NULL, playoff_stage_rank = NULL")
            conn.execute("DELETE FROM player_secrets WHERE profile_id = ?", (claimed.lower(),))
        finished_at = _history(tid)[claimed]["finished_at"]

        _delete(client, auth_headers, tid)

        for name, stage in stored.items():
            assert _hub_entry(client, name.lower(), tid)["playoff_stage"] == stage
        # Only the two result columns were written on the claimed row.
        assert _history(tid)[claimed]["finished_at"] == finished_at

    def test_finish_without_a_snapshot_keeps_the_stored_result(self, client, auth_headers, monkeypatch):
        tid = _finished_playoff(client, auth_headers, monkeypatch)
        before = {name: row["playoff_stage"] for name, row in _history(tid).items()}

        _real_delete_secrets(tid, entity_name="Stage Cup", player_stats={})

        assert {name: row["playoff_stage"] for name, row in _history(tid).items()} == before

    def test_claiming_a_finished_secret_carries_the_result(self, client, auth_headers, monkeypatch):
        tid = _finished_playoff(client, auth_headers, monkeypatch)
        before = _history(tid)["Alice"]["playoff_stage"]
        # An unlinked row from before the columns existed, then one that is missing altogether.
        for statement in (
            "UPDATE player_history SET profile_id = NULL, playoff_stage = NULL WHERE player_name = 'Alice'",
            "DELETE FROM player_history WHERE player_name = 'Alice'",
        ):
            with db_mod.get_db() as conn:
                secret = conn.execute("SELECT * FROM player_secrets WHERE profile_id = 'alice'").fetchone()
                conn.execute(statement)
            _backfill_finished_secrets("alice")
            assert _history(tid)["Alice"]["playoff_stage"] == before
            with db_mod.get_db() as conn:
                columns = ", ".join(secret.keys())
                marks = ", ".join("?" * len(secret.keys()))
                conn.execute(f"INSERT INTO player_secrets ({columns}) VALUES ({marks})", tuple(secret))

    def test_a_failed_fill_does_not_raise(self, monkeypatch):
        def _broken():
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(ps_mod, "get_db", _broken)

        ps_mod.store_playoff_results("t1", {"p1": {"playoff_stage": "Final", "playoff_stage_rank": 2}})


_OLD_COLUMNS = """
    entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, entity_name TEXT NOT NULL DEFAULT '',
    player_id TEXT NOT NULL, player_name TEXT NOT NULL DEFAULT '', finished_at TEXT NOT NULL,
    rank INTEGER, wins INTEGER NOT NULL DEFAULT 0
"""


@pytest.mark.parametrize(
    "schema",
    [
        # Keyed on profile_id: rebuilt by the migration.
        f"profile_id TEXT NOT NULL, {_OLD_COLUMNS}, PRIMARY KEY (profile_id, entity_type, entity_id)",
        # The same with a stored result, which the rebuild must carry over.
        f"profile_id TEXT NOT NULL, {_OLD_COLUMNS}, playoff_stage TEXT, playoff_stage_rank INTEGER,"
        " PRIMARY KEY (profile_id, entity_type, entity_id)",
        # Already rebuilt: only the columns are added.
        f"profile_id TEXT, {_OLD_COLUMNS}, PRIMARY KEY (player_id, entity_type, entity_id)",
    ],
    ids=["rebuild", "rebuild-with-result", "add-columns"],
)
def test_migration_adds_the_result_columns_and_keeps_rows(tmp_path, monkeypatch, schema):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute(f"CREATE TABLE player_history ({schema})")
        conn.execute(
            "INSERT INTO player_history (profile_id, entity_type, entity_id, entity_name, player_id,"
            " player_name, finished_at, rank, wins)"
            " VALUES ('pr', 'tournament', 't1', 'Old Cup', 'p1', 'Ana', '2025-01-01', 2, 5)"
        )
        has_result = "playoff_stage" in schema
        if has_result:
            conn.execute("UPDATE player_history SET playoff_stage = 'Final', playoff_stage_rank = 2")
    db_mod.close_thread_db()
    monkeypatch.setattr(db_mod, "DB_PATH", path)

    db_mod.init_db()
    db_mod.init_db()

    with db_mod.get_db() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM player_history").fetchall()]
    db_mod.close_thread_db()
    assert len(rows) == 1
    row = rows[0]
    assert (row["profile_id"], row["entity_name"], row["rank"], row["wins"]) == ("pr", "Old Cup", 2, 5)
    expected = ("Final", 2) if has_result else (None, None)
    assert (row["playoff_stage"], row["playoff_stage_rank"]) == expected
