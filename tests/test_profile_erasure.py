"""A player deletes their own Player Hub profile (``backend/api/profile_erasure.py``).

The events are played through the API with the real persistence (tournaments and player secrets),
so that the "no trace" scan sees what a live server would keep.
"""

from __future__ import annotations

import json
import pickle
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import backend.api.db as db_mod
import backend.api.player_secret_store as ps_mod
import backend.api.routes_crud as crud_mod
import backend.api.routes_gp as gp_mod
import backend.api.routes_mex as mex_mod
import backend.api.routes_player_auth as rpa_mod
import backend.api.state as state_mod
from backend.api import club_elo, community_elo
from backend.auth.security import create_profile_token
from tests.test_club_elo import _make_club, _play_rounds, _tier

# conftest replaces these with stubs for each test; keep the real ones.
_REAL_SECRETS = {
    name: getattr(ps_mod, name)
    for name in (
        "create_secrets_for_tournament",
        "delete_secrets_for_tournament",
        "get_secrets_for_tournament",
        "lookup_by_passphrase",
        "lookup_by_token",
        "regenerate_secret",
        "update_contact",
        "update_email",
        "get_contacts_for_tournament",
    )
}
_REAL_SAVE = state_mod._save_tournament
_REAL_DELETE = state_mod._delete_tournament

NAME = "Zyxwv Qortleby"
EMAIL = "zyxwv.qortleby@secret-mail.example.org"
CONTACT = "+34 600 918 273"
PASSPHRASE = "quartz-ferret-lantern-77"
PAY_REFERENCE = "ref-qortleby-4471"
NOTE = "zyxwv-private-note"
OTHERS = ["Bruno", "Carla", "Diego"]


@pytest.fixture(autouse=True)
def _real_persistence(monkeypatch):
    for name, func in _REAL_SECRETS.items():
        monkeypatch.setattr(ps_mod, name, func)
        for module in (crud_mod, gp_mod, mex_mod, rpa_mod):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, func)
    import backend.api.routes_playoff as po_mod

    monkeypatch.setattr(po_mod, "create_secrets_for_tournament", _REAL_SECRETS["create_secrets_for_tournament"])
    monkeypatch.setattr(state_mod, "_save_tournament", _REAL_SAVE)
    monkeypatch.setattr(state_mod, "_delete_tournament", _REAL_DELETE)


@pytest.fixture
def emails(monkeypatch) -> list[tuple[str, str]]:
    from backend.api import profile_erasure

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(profile_erasure, "send_email_background", lambda to, subject, body: sent.append((to, subject)))
    return sent


# ── Helpers ───────────────────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _profile(name: str, *, email: str = "", contact: str = "", passphrase: str | None = None) -> str:
    profile_id = str(uuid.uuid4())
    with db_mod.get_db() as conn:
        conn.execute(
            "INSERT INTO player_profiles (id, passphrase, name, email, contact, created_at, is_ghost,"
            " email_verified_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
            (
                profile_id,
                passphrase or f"pp-{uuid.uuid4().hex[:12]}",
                name,
                email,
                contact,
                _now(),
                _now() if email else None,
            ),
        )
    return profile_id


def _me(**extra) -> str:
    return _profile(NAME, email=EMAIL, contact=CONTACT, passphrase=PASSPHRASE, **extra)


def _auth(profile_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_profile_token(profile_id)}"}


def _delete(client, profile_id: str, passphrase: str = PASSPHRASE, accept: bool = False):
    return client.post(
        "/api/player-profile/delete",
        json={"passphrase": passphrase, "accept_open_payments": accept},
        headers=_auth(profile_id),
    )


def _preview(client, profile_id: str) -> dict:
    res = client.get("/api/player-profile/deletion-preview", headers=_auth(profile_id))
    assert res.status_code == 200, res.text
    return res.json()


def _ok(res):
    assert res.status_code in (200, 201), res.text
    return res.json()


def _lobby(client, auth_headers, club_id: str | None = None, fee: int = 0) -> str:
    body = {
        "name": "Friday lobby",
        "club_id": club_id,
        "questions": [{"key": "contact", "label": "Phone", "type": "text"}],
    }
    rid = _ok(client.post("/api/registrations", json=body, headers=auth_headers))["id"]
    if fee:
        _ok(client.patch(f"/api/registrations/{rid}/payment-settings", json={"fee_cents": fee}, headers=auth_headers))
    return rid


def _register(client, rid: str, name: str, **extra) -> dict:
    return _ok(client.post(f"/api/registrations/{rid}/register", json={"player_name": name, **extra}))


def _register_me(client, rid: str) -> dict:
    return _register(client, rid, NAME, email=EMAIL, answers={"contact": CONTACT}, profile_passphrase=PASSPHRASE)


def _mex(
    client, auth_headers, profile_id: str, club_id: str | None = None, extra: dict[str, str] | None = None
) -> tuple[str, dict[str, str]]:
    body = {
        "name": "Evening Mexicano",
        "player_names": [NAME, *OTHERS, *(["Elena"] if extra is None else [])],
        "court_names": ["Court 1"],
        "num_rounds": 3,
        "club_id": club_id,
        "player_profile_ids": {NAME: profile_id, **(extra or {})},
        "player_emails": {NAME: EMAIL},
        "player_contacts": {NAME: CONTACT},
    }
    tid = _ok(client.post("/api/tournaments/mexicano", json=body, headers=auth_headers))["id"]
    players = _ok(client.get(f"/api/tournaments/{tid}/player-secrets", headers=auth_headers))["players"]
    return tid, {info["name"]: pid for pid, info in players.items()}


def _end_mex(client, auth_headers, tid: str) -> None:
    _ok(client.post(f"/api/tournaments/{tid}/mex/end", headers=auth_headers))
    _ok(client.post(f"/api/tournaments/{tid}/mex/finish", headers=auth_headers))


def _play_gp(client, auth_headers, tid: str) -> None:
    for match in _ok(client.get(f"/api/tournaments/{tid}/gp/groups"))["matches"].values():
        for m in match:
            _ok(
                client.post(
                    f"/api/tournaments/{tid}/gp/record-group",
                    json={"match_id": m["id"], "score1": 6, "score2": 3},
                    headers=auth_headers,
                )
            )
    _ok(client.post(f"/api/tournaments/{tid}/gp/start-playoffs", json={}, headers=auth_headers))
    for _ in range(5):
        pending = _ok(client.get(f"/api/tournaments/{tid}/gp/playoffs"))["pending"]
        for m in pending:
            _ok(
                client.post(
                    f"/api/tournaments/{tid}/gp/record-playoff",
                    json={"match_id": m["id"], "score1": 6, "score2": 2},
                    headers=auth_headers,
                )
            )


def _convert_team_gp(client, auth_headers, rid: str, names: list[str]) -> str:
    body = {
        "tournament_type": "group_playoff",
        "name": "Pairs cup",
        "player_names": names,
        "team_mode": True,
        "teams": [names[i : i + 2] for i in range(0, len(names), 2)],
        "num_groups": 1,
    }
    return _ok(client.post(f"/api/registrations/{rid}/convert", json=body, headers=auth_headers))["tournament_id"]


def _everything(client, auth_headers) -> dict[str, str]:
    """One person in every kind of place. Returns ids and every secret of theirs."""
    _make_club("kz")
    me = _me()
    rid = _lobby(client, auth_headers, "kz", fee=1000)
    mine = _register_me(client, rid)
    names = [NAME, *OTHERS, "Elena", "Fabio", "Gina", "Hugo"]
    others = {n: _register(client, rid, n) for n in names[1:]}
    _ok(
        client.post(
            f"/api/registrations/{rid}/player-payment-report",
            json={"passphrase": PASSPHRASE, "reference": PAY_REFERENCE, "also_for": [others["Bruno"]["player_id"]]},
        )
    )
    gp = _convert_team_gp(client, auth_headers, rid, names)
    _play_gp(client, auth_headers, gp)

    bruno = _profile("Bruno Profile")
    mex, mex_ids = _mex(client, auth_headers, me, "kz", {"Bruno": bruno})
    mex_token = _ok(client.get(f"/api/tournaments/{mex}/player-secrets", headers=auth_headers))["players"][
        mex_ids[NAME]
    ]
    _play_rounds(client, auth_headers, mex, NAME, rounds=2)
    _end_mex(client, auth_headers, mex)

    gone, _ = _mex(client, auth_headers, me, "kz")
    _play_rounds(client, auth_headers, gone, "Bruno")
    _end_mex(client, auth_headers, gone)
    _ok(client.delete(f"/api/tournaments/{gone}", headers=auth_headers))

    _tier(client, auth_headers, "kz", me, 1200)
    season = _ok(client.post("/api/clubs/kz/seasons", json={"name": "Winter"}, headers=auth_headers))
    for tid in (gp, mex):
        _ok(client.patch(f"/api/tournaments/{tid}/season", json={"season_id": season["id"]}, headers=auth_headers))
    _ok(client.patch(f"/api/seasons/{season['id']}", json={"active": False}, headers=auth_headers))

    with db_mod.get_db() as conn:
        conn.execute(
            "INSERT INTO participation_claims (id, profile_id, entity_type, entity_id, player_id, player_name,"
            " created_at) VALUES ('claim-1', ?, 'registration', ?, ?, ?, ?)",
            (me, rid, mine["player_id"], NAME, _now()),
        )
        conn.execute(
            "INSERT INTO profile_push_subscriptions (endpoint, profile_id, subscription_json)"
            " VALUES ('https://push.example/zz', ?, '{}')",
            (me,),
        )
        conn.execute(
            "UPDATE player_elo_log SET adjustment_reason = ? WHERE is_manual = 1 AND profile_id = ?", (NOTE, me)
        )
        rows = conn.execute("SELECT passphrase, token FROM player_secrets WHERE profile_id = ?", (me,)).fetchall()

    secrets_of_mine = [me, NAME, EMAIL, CONTACT, PASSPHRASE, PAY_REFERENCE, NOTE]
    secrets_of_mine += [mine["token"], mine["passphrase"], mex_token["passphrase"], mex_token["token"]]
    secrets_of_mine += [value for row in rows for value in (row["passphrase"], row["token"])]
    return {
        "me": me,
        "gp": gp,
        "mine_in_mex": mex_ids[NAME],
        "mex": mex,
        "rid": rid,
        "secrets": json.dumps(sorted(set(secrets_of_mine))),
    }


def _traces(secrets_of_mine: list[str]) -> list[str]:
    """Every place (table column, pickle, object in memory) that still holds one of the strings."""
    needles = [s.lower() for s in secrets_of_mine]

    def _hits(where: str, blob: bytes) -> list[str]:
        low = blob.lower()
        return [f"{where}: {n}" for n in needles if n.encode() in low]

    found: list[str] = []
    with db_mod.get_db() as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for table in tables:
            for row in conn.execute(f"SELECT * FROM {table}"):  # noqa: S608
                for column in row.keys():
                    value = row[column]
                    if value is None:
                        continue
                    found += _hits(f"{table}.{column}", value if isinstance(value, bytes) else str(value).encode())
    for tid, data in state_mod._tournaments.items():
        found += _hits(f"memory {tid}", pickle.dumps(data["tournament"]))
    return found


def _snapshot(client, event: dict[str, str], me: str) -> dict:
    """What others see of the events and ratings, with ids of the deleted profile left out."""
    with db_mod.get_db() as conn:

        def _ratings(table: str) -> list[tuple]:
            return sorted(
                tuple(r)
                for r in conn.execute(
                    f"SELECT p.name, e.sport, e.elo, e.matches FROM {table} e"  # noqa: S608
                    " JOIN player_profiles p ON p.id = e.profile_id WHERE p.id != ? AND p.deleted_at IS NULL",
                    (me,),
                )
            )

        history = sorted(
            tuple(r)
            for r in conn.execute(
                "SELECT entity_id, player_id, rank, wins, losses, draws, points_for, points_against"
                " FROM player_history WHERE entity_type = 'tournament'"
            )
        )
        community = _ratings("profile_community_elo")
        # Per match, for everybody but the deleted player: both rating chains.
        club = sorted(
            (r["tournament_id"], r["match_id"], r["player_id"], round(r["elo_after"], 6), round(r["club_elo_after"], 6))
            for r in conn.execute(
                "SELECT * FROM player_elo_log WHERE is_manual = 0 AND player_id != ? AND club_elo_after IS NOT NULL",
                (event["mine_in_mex"],),
            )
        )
    mex = _ok(client.get(f"/api/tournaments/{event['mex']}/mex/status"))
    return {
        "history": history,
        "community": community,
        "club": club,
        "mex": [{k: v for k, v in row.items() if k != "player"} for row in mex["leaderboard"]],
    }


# ── Tests ─────────────────────────────────────────────────────────────────────


class TestNoTrace:
    def test_nothing_of_the_person_is_left(self, client, auth_headers, emails):
        event = _everything(client, auth_headers)
        mine = json.loads(event["secrets"])
        before = _traces(mine)
        assert any("memory" in line for line in before), "the scan must see the tournament objects"
        assert any("tournaments.tournament_blob" in line for line in before)

        res = _delete(client, event["me"], accept=True)
        assert res.status_code == 200, res.text

        assert _traces(mine) == []
        assert emails == [(EMAIL, "Your Player Hub profile is deleted")]
        with db_mod.get_db() as conn:
            tombstone = conn.execute("SELECT * FROM player_profiles WHERE deleted_at IS NOT NULL").fetchone()
            assert tombstone["name"].startswith("Anon ")
            assert tombstone["is_ghost"] == 1
            assert conn.execute("SELECT COUNT(*) FROM participation_claims").fetchone()[0] == 0
            payment = conn.execute(
                "SELECT status, player_name, email, reference FROM registrant_payments WHERE player_name = ?",
                (tombstone["name"],),
            ).fetchone()
            assert payment["status"] == "reported"
            assert payment["email"] is None
        groups = _ok(client.get(f"/api/tournaments/{event['gp']}/gp/groups"))
        assert tombstone["name"] in json.dumps(groups)

    def test_others_keep_their_results_and_ratings(self, client, auth_headers):
        event = _everything(client, auth_headers)
        with db_mod.get_db() as conn:
            conn.execute("UPDATE player_profiles SET k_factor_override = 48 WHERE id = ?", (event["me"],))
        community_elo.replay_community("open")
        club_elo.recompute_club_elo("kz")
        before = _snapshot(client, event, event["me"])
        assert before["community"] and before["club"]

        assert _delete(client, event["me"], accept=True).status_code == 200
        assert _snapshot(client, event, event["me"]) == before

        community_elo.replay_community("open")
        club_elo.recompute_club_elo("kz")
        assert _snapshot(client, event, event["me"]) == before


class TestBlocking:
    def test_running_event_blocks_until_removed(self, client, auth_headers):
        me = _me()
        tid, ids = _mex(client, auth_headers, me)
        preview = _preview(client, me)
        assert [e["entity_id"] for e in preview["blocking"]] == [tid]
        res = _delete(client, me)
        assert res.status_code == 409 and res.json()["detail"] == "You are in a running event"

        _ok(client.delete(f"/api/tournaments/{tid}/players/{ids[NAME]}", headers=auth_headers))
        assert _preview(client, me)["blocking"] == []
        _ok(_delete(client, me))

    def test_abandoned_event_does_not_block(self, client, auth_headers):
        me = _me()
        tid, _ = _mex(client, auth_headers, me)
        state_mod._tournaments[tid]["created_at"] = (datetime.now(timezone.utc) - timedelta(days=61)).isoformat()
        assert _preview(client, me)["blocking"] == []
        _ok(_delete(client, me))
        assert _traces([NAME, PASSPHRASE]) == []

    def test_event_created_long_ago_but_still_to_come_blocks(self, client, auth_headers):
        me = _me()
        tid, _ = _mex(client, auth_headers, me)
        data = state_mod._tournaments[tid]
        data["created_at"] = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
        data["starts_at"] = (datetime.now(timezone.utc) + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert [e["entity_id"] for e in _preview(client, me)["blocking"]] == [tid]
        assert _delete(client, me).status_code == 409

    def test_old_event_scored_lately_is_not_abandoned(self, client, auth_headers):
        me = _me()
        tid, _ = _mex(client, auth_headers, me)
        _play_rounds(client, auth_headers, tid, "Bruno")
        state_mod._tournaments[tid]["created_at"] = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
        assert _delete(client, me).status_code == 409

    def test_league_with_a_current_round_window_blocks(self, client, auth_headers):
        me = _me()
        body = {
            "name": "League",
            "player_names": [NAME, *OTHERS],
            "league": True,
            "num_rounds": 0,
            "player_profile_ids": {NAME: me},
        }
        tid = _ok(client.post("/api/tournaments/mexicano", json=body, headers=auth_headers))["id"]
        deadline = (datetime.now(timezone.utc) + timedelta(days=5)).timestamp()
        draft = _ok(
            client.post(f"/api/tournaments/{tid}/mex/rounds/draft", json={"deadline": deadline}, headers=auth_headers)
        )
        _ok(client.post(f"/api/tournaments/{tid}/mex/rounds/{draft['current_round']}/publish", headers=auth_headers))
        state_mod._tournaments[tid]["created_at"] = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
        assert _delete(client, me).status_code == 409


class TestSignUps:
    def test_open_and_closed_lobbies_are_cancelled_and_organizers_alerted(self, client, auth_headers, monkeypatch):
        from backend.api import profile_erasure

        alerts: list[tuple[str, str]] = []
        monkeypatch.setattr(
            profile_erasure, "notify_signup_cancelled", lambda reg, name: alerts.append((reg["id"], name))
        )
        me = _me()
        open_rid, closed_rid = _lobby(client, auth_headers, fee=500), _lobby(client, auth_headers)
        _register_me(client, open_rid)
        _register_me(client, closed_rid)
        _ok(client.patch(f"/api/registrations/{closed_rid}", json={"open": False}, headers=auth_headers))
        assert {e["entity_id"] for e in _preview(client, me)["sign_ups"]} == {open_rid, closed_rid}

        _ok(_delete(client, me))

        with db_mod.get_db() as conn:
            assert conn.execute("SELECT COUNT(*) FROM registrants").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM registrant_payments WHERE status = 'unpaid'").fetchone()[0] == 0
        assert sorted(alerts) == sorted([(open_rid, NAME), (closed_rid, NAME)])

    def test_partners_lose_the_name_and_the_pair(self, client, auth_headers, monkeypatch):
        """Confirmed, waiting and declined partner choices of others all name the deleted player."""
        from backend.api import routes_registration

        sent = []
        monkeypatch.setattr(routes_registration, "_send_notices", lambda reg, notices: sent.extend(notices))
        me = _me()
        rid = _lobby(client, auth_headers)
        _ok(client.patch(f"/api/registrations/{rid}", json={"partner_signup": True}, headers=auth_headers))
        mine = _register_me(client, rid)
        path = f"/api/registrations/{rid}/player-partner"
        declined = _register(client, rid, "Bruno", partner_name=NAME)
        answer = {"token": mine["token"], "player_id": declined["player_id"], "accept": False}
        _ok(client.post(f"{path}/answer", json=answer))
        # A declined choice keeps the name as text; a later rename must not hide it.
        _ok(
            client.patch(
                f"/api/registrations/{rid}/registrant/{mine['player_id']}",
                json={"player_name": "Zyx Renamed"},
                headers=auth_headers,
            )
        )
        partner = _register(client, rid, "Carla", partner_name="Zyx Renamed")
        _ok(client.put(path, json={"token": mine["token"], "partner_name": "Carla"}))
        assert _ok(client.post(f"{path}/status", json={"token": partner["token"]}))["partner"]["status"] == "confirmed"

        sent.clear()
        _ok(_delete(client, me))

        assert _traces([NAME, "Zyx Renamed", mine["player_id"], mine["token"]]) == []
        state = _ok(client.post(f"{path}/status", json={"token": partner["token"]}))["partner"]
        assert state["status"] == "left" and state["name"].startswith("Anon ")
        assert [(n.kind, n.player_id) for n in sent] == [("left", partner["player_id"])]

    def test_paid_sign_up_needs_consent_and_becomes_a_refund(self, client, auth_headers):
        me = _me()
        rid = _lobby(client, auth_headers, fee=500)
        player = _register_me(client, rid)
        _ok(
            client.patch(
                f"/api/registrations/{rid}/payments/{player['player_id']}",
                json={"status": "paid"},
                headers=auth_headers,
            )
        )
        assert _preview(client, me)["open_payments"] == [
            {"name": "Friday lobby", "amount_cents": 500, "currency": "EUR", "status": "paid"}
        ]
        assert _delete(client, me).status_code == 409

        _ok(_delete(client, me, accept=True))
        with db_mod.get_db() as conn:
            row = conn.execute("SELECT * FROM registrant_payments").fetchone()
        assert row["status"] == "refund_due"
        assert row["player_name"].startswith("Anon ")
        assert row["email"] is None


class TestAccess:
    def test_wrong_passphrase_is_403_and_limited(self, client):
        me = _me()
        for _ in range(5):
            res = _delete(client, me, passphrase="nope")
            assert res.status_code == 403
        assert _delete(client, me).status_code == 429
        assert client.get("/api/player-profile/space", headers=_auth(me)).status_code == 200

    def test_the_code_of_one_event_is_not_enough(self, client, auth_headers):
        me = _me()
        tid, ids = _mex(client, auth_headers, me)
        code = _ok(client.get(f"/api/tournaments/{tid}/player-secrets", headers=auth_headers))["players"][ids[NAME]]
        assert _delete(client, me, passphrase=code["passphrase"]).status_code == 403

    def test_without_a_profile_token(self, client):
        assert client.get("/api/player-profile/deletion-preview").status_code == 401
        assert client.post("/api/player-profile/delete", json={"passphrase": "x"}).status_code == 401

    def test_old_credentials_stop_working(self, client, auth_headers):
        me = _me()
        tid, ids = _mex(client, auth_headers, me)
        code = _ok(client.get(f"/api/tournaments/{tid}/player-secrets", headers=auth_headers))["players"][ids[NAME]]
        _play_rounds(client, auth_headers, tid, NAME)
        _end_mex(client, auth_headers, tid)
        old = _auth(me)
        _ok(_delete(client, me))

        assert client.get("/api/player-profile/space", headers=old).status_code == 401
        sub = {"endpoint": "https://push.example/a", "keys": {"p256dh": "a", "auth": "b"}}
        assert client.post("/api/player-profile/push/subscribe", json=sub, headers=old).status_code == 401
        link = {"entity_type": "tournament", "entity_id": tid, "passphrase": code["passphrase"]}
        res = client.post("/api/player-profile/link", json=link, headers=old)
        assert res.status_code == 401
        assert client.post("/api/player-profile/login", json={"passphrase": PASSPHRASE}).status_code in (401, 404)
        for body in ({"passphrase": code["passphrase"]}, {"token": code["token"]}):
            assert client.post(f"/api/tournaments/{tid}/player-auth", json=body).status_code in (401, 403, 404)
        with db_mod.get_db() as conn:
            assert conn.execute("SELECT COUNT(*) FROM player_profiles WHERE email = ?", (EMAIL,)).fetchone()[0] == 0

    def test_new_sign_up_with_the_same_email_starts_empty(self, client):
        me = _me()
        _ok(_delete(client, me))
        res = client.post("/api/player-profile", json={"name": "Someone", "email": EMAIL})
        assert res.status_code in (200, 201, 400, 422), res.text
        with db_mod.get_db() as conn:
            rows = conn.execute("SELECT id FROM player_profiles WHERE LOWER(email) = ?", (EMAIL,)).fetchall()
        assert me not in [r["id"] for r in rows]


class TestTombstoneIsHidden:
    def test_not_listed_and_not_claimable(self, client, auth_headers):
        event = _everything(client, auth_headers)
        _ok(_delete(client, event["me"], accept=True))
        with db_mod.get_db() as conn:
            anon = conn.execute("SELECT id, name FROM player_profiles WHERE deleted_at IS NOT NULL").fetchone()

        for url in (
            "/api/player-profile/leaderboard?community_id=open",
            "/api/clubs/kz/leaderboard",
            "/api/clubs/kz/players/ghosts",
            "/api/admin/player-profiles",
            f"/api/admin/player-profiles/merge-candidates?q={anon['name'][:4]}",
        ):
            res = client.get(url, headers=auth_headers)
            if res.status_code == 200:
                assert anon["name"] not in res.text, url

        assert client.get(f"/api/admin/player-profiles/{anon['id']}", headers=auth_headers).status_code == 404

        claimer = _profile("Claimer", passphrase="claimer-phrase-11")
        rid = _lobby(client, auth_headers, "kz")
        res = client.post(
            f"/api/registrations/{rid}/find-by-name", json={"name": "Anon", "profile_passphrase": "claimer-phrase-11"}
        )
        if res.status_code == 200:
            assert anon["name"] not in res.text
        res = client.post(
            f"/api/registrations/{rid}/claim-participation",
            json={"profile_passphrase": "claimer-phrase-11", "profile_id": anon["id"]},
        )
        assert res.status_code in (404, 422), res.text
        assert claimer
        assert client.get(f"/api/players/{anon['id']}/card", headers=auth_headers).status_code == 404


class TestFailures:
    def test_failed_database_phase_rolls_back(self, client, auth_headers, monkeypatch):
        from backend.api import profile_erasure

        me = _me()
        rid = _lobby(client, auth_headers)
        _register_me(client, rid)

        def _boom(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(profile_erasure, "_rename_in_seasons", _boom)
        with pytest.raises(RuntimeError):
            _delete(client, me)
        with db_mod.get_db() as conn:
            assert conn.execute("SELECT name FROM player_profiles").fetchall()[0]["name"] == NAME
            assert conn.execute("SELECT COUNT(*) FROM player_profiles").fetchone()[0] == 1
            assert conn.execute("SELECT player_name FROM registrants").fetchone()["player_name"] == NAME

        monkeypatch.undo()
        _ok(_delete(client, me))

    def test_tournament_that_cannot_be_saved_keeps_the_profile(self, client, auth_headers, monkeypatch):
        me = _me()
        tid, _ = _mex(client, auth_headers, me)
        _play_rounds(client, auth_headers, tid, "Bruno")
        _end_mex(client, auth_headers, tid)
        monkeypatch.setattr(state_mod, "persist_tournament_blob", lambda tid: False)
        assert _delete(client, me).status_code == 500
        assert client.get("/api/player-profile/space", headers=_auth(me)).status_code == 200


class TestOldData:
    def test_team_tournament_without_member_names(self, client, auth_headers):
        me = _me()
        rid = _lobby(client, auth_headers)
        _register_me(client, rid)
        for name in OTHERS:
            _register(client, rid, name)
        tid = _convert_team_gp(client, auth_headers, rid, [NAME, *OTHERS])
        _play_gp(client, auth_headers, tid)
        del state_mod._tournaments[tid]["tournament"].team_member_names

        _ok(_delete(client, me))
        assert _traces([NAME]) == []

    def test_database_without_deleted_at_is_migrated(self):
        with db_mod.get_db() as conn:
            conn.execute("ALTER TABLE player_profiles DROP COLUMN deleted_at")
        db_mod.init_db()
        with db_mod.get_db() as conn:
            columns = [r["name"] for r in conn.execute("PRAGMA table_info(player_profiles)")]
        assert "deleted_at" in columns


class TestAdminDelete:
    def test_admin_delete_leaves_no_link_to_the_removed_id(self, client, auth_headers):
        me = _me()
        rid = _lobby(client, auth_headers)
        player = _register_me(client, rid)
        with db_mod.get_db() as conn:
            conn.execute(
                "INSERT INTO participation_claims (id, profile_id, entity_type, entity_id, player_id, created_at)"
                " VALUES ('claim-2', ?, 'registration', ?, ?, ?)",
                (me, rid, player["player_id"], _now()),
            )

        res = client.delete(f"/api/admin/player-profiles/{me}", headers=auth_headers)
        assert res.status_code in (200, 204), res.text

        with db_mod.get_db() as conn:
            row = conn.execute("SELECT profile_id, player_name FROM registrants").fetchone()
            assert (row["profile_id"], row["player_name"]) == (None, NAME)
            assert conn.execute("SELECT COUNT(*) FROM participation_claims").fetchone()[0] == 0
