"""API tests for the Mexicano League mode (phase 2).

Covers creation and lobby conversion, the round lifecycle routes (draft, window,
publish, close, postpone, regenerate), draft visibility, set scoring for
organizers and players (confirmation, review, dispute), the player
"can't play" flag route and its security rules, organizer emails, ELO rules
and the score-action league branches.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from backend.api import league_alerts
from backend.api import routes_mex
from backend.api.db import add_co_editor, get_db
from backend.api.elo_integration import elo_match_weight
from backend.api.elo_store import has_match_elo_log
from backend.api.routes_player_space import _build_mex_path_rows
from backend.api.state import _tournaments
from backend.auth.security import create_player_token
from backend.auth.store import user_store
from backend.tournaments.elo import SCORE_FORMAT_WEIGHTS, EloScoreFormat

NAMES = ["Ana", "Ben", "Cris", "Dani", "Eva", "Fede", "Gabi", "Hugo"]
WIN_2_0 = [[6, 2], [6, 3]]
WIN_2_1 = [[6, 4], [3, 6], [6, 4]]
LOSS_1_2 = [[4, 6], [6, 3], [4, 6]]


# ── Helpers ───────────────────────────────────────────────────────────────────


def _create(client: TestClient, headers: dict, **extra) -> str:
    body = {"name": "League", "player_names": NAMES, "league": True, "num_rounds": 0, **extra}
    r = client.post("/api/tournaments/mexicano", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _player_headers(client: TestClient, tid: str, admin: dict, player_id: str) -> dict[str, str]:
    secrets = client.get(f"/api/tournaments/{tid}/player-secrets", headers=admin).json()["players"]
    r = client.post(f"/api/tournaments/{tid}/player-auth", json={"passphrase": secrets[player_id]["passphrase"]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _status(client: TestClient, tid: str, headers: dict | None = None) -> dict:
    r = client.get(f"/api/tournaments/{tid}/mex/status", headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


def _matches(client: TestClient, tid: str, headers: dict | None = None) -> dict:
    r = client.get(f"/api/tournaments/{tid}/mex/matches", headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


def _draft(client: TestClient, tid: str, headers: dict, **window) -> dict:
    r = client.post(f"/api/tournaments/{tid}/mex/rounds/draft", json=window, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _publish(client: TestClient, tid: str, headers: dict, n: int) -> dict:
    r = client.post(f"/api/tournaments/{tid}/mex/rounds/{n}/publish", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _record(client: TestClient, tid: str, headers: dict, mid: str, sets=WIN_2_0, **extra):
    return client.post(
        f"/api/tournaments/{tid}/mex/record-tennis", json={"match_id": mid, "sets": sets, **extra}, headers=headers
    )


def _published_round(client: TestClient, tid: str, headers: dict) -> list[dict]:
    """Draft and publish the next round; return its matches."""
    draft = _draft(client, tid, headers)
    _publish(client, tid, headers, draft["current_round"])
    return draft["matches"]


def _set_confirmation(client: TestClient, tid: str, headers: dict, mode: str) -> None:
    r = client.patch(f"/api/tournaments/{tid}/tv-settings", json={"score_confirmation": mode}, headers=headers)
    assert r.status_code == 200, r.text


def _engine(tid: str):
    return _tournaments[tid]["tournament"]


@pytest.fixture
def pushes(monkeypatch) -> list[list[str]]:
    """Capture ``notify_matches_ready`` calls from the Mexicano routes (match ids per call)."""
    calls: list[list[str]] = []
    monkeypatch.setattr(routes_mex, "notify_matches_ready", lambda tid, data, ms: calls.append([m.id for m in ms]))
    return calls


@pytest.fixture
def sent_emails(monkeypatch) -> list[dict]:
    """Capture organizer alert emails (delivery is mocked)."""
    sent: list[dict] = []

    def _fake_send(to, subject, html_body, **kw):
        sent.append({"to": to, "subject": subject, "body": html_body})

    monkeypatch.setattr(league_alerts, "send_email_background", _fake_send)
    return sent


# ── Creation and conversion ───────────────────────────────────────────────────


class TestCreate:
    def test_create_league_defaults(self, client, auth_headers):
        tid = _create(client, auth_headers, court_names=["Court 1"], assign_courts=True)
        st = _status(client, tid, auth_headers)
        assert st["mode"] == "league"
        assert st["assign_courts"] is False and st["courts"] == []
        assert st["current_round"] == 0
        cfg = st["league_config"]
        assert (cfg["win_points"], cfg["third_set_loss_points"], cfg["loss_points"]) == (3, 1, 0)
        assert (cfg["best_of"], cfg["games_per_set"], cfg["decider"]) == (3, 6, "full_set")
        assert st["round_info"] == [] and st["deadline_passed"] is False

    def test_session_mexicano_reports_session_mode(self, client, auth_headers):
        r = client.post(
            "/api/tournaments/mexicano", json={"name": "S", "player_names": NAMES[:4]}, headers=auth_headers
        )
        st = _status(client, r.json()["id"], auth_headers)
        assert st["mode"] == "session" and st["league_config"] is None and st["round_info"] == []

    def test_custom_config(self, client, auth_headers):
        tid = _create(client, auth_headers, league_config={"win_points": 2, "third_set_loss_points": 0})
        ms = _published_round(client, tid, auth_headers)
        assert _record(client, tid, auth_headers, ms[0]["id"], WIN_2_1).status_code == 200
        board = {e["player_id"]: e for e in _status(client, tid)["leaderboard"]}
        assert {board[pid]["league_points"] for pid in ms[0]["team1_ids"]} == {2}
        assert {board[pid]["league_points"] for pid in ms[0]["team2_ids"]} == {0}

    @pytest.mark.parametrize("best_of", [2, 5])
    def test_invalid_config_rejected(self, client, auth_headers, best_of):
        r = client.post(
            "/api/tournaments/mexicano",
            json={"name": "L", "player_names": NAMES, "league": True, "league_config": {"best_of": best_of}},
            headers=auth_headers,
        )
        assert r.status_code == 422

    def test_convert_rejects_best_of_5(self, client, auth_headers):
        rid = client.post("/api/registrations", json={"name": "Lobby"}, headers=auth_headers).json()["id"]
        for name in NAMES:
            assert client.post(f"/api/registrations/{rid}/register", json={"player_name": name}).status_code == 200
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "mexicano",
                "player_names": NAMES,
                "league": True,
                "league_config": {"best_of": 5},
            },
            headers=auth_headers,
        )
        assert r.status_code == 422

    def test_convert_from_lobby(self, client, auth_headers):
        rid = client.post("/api/registrations", json={"name": "Lobby"}, headers=auth_headers).json()["id"]
        for name in NAMES:
            assert client.post(f"/api/registrations/{rid}/register", json={"player_name": name}).status_code == 200
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "mexicano",
                "player_names": NAMES,
                "league": True,
                "league_config": {"decider": "match_tiebreak"},
                "court_names": ["Court 1"],
            },
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        tid = r.json()["tournament_id"]
        st = _status(client, tid, auth_headers)
        assert st["mode"] == "league" and st["assign_courts"] is False
        assert st["league_config"]["decider"] == "match_tiebreak"
        ms = _published_round(client, tid, auth_headers)
        assert all(m["court"] is None for m in ms)
        # The match tie-break decider applies to the third set.
        assert _record(client, tid, auth_headers, ms[0]["id"], [[6, 4], [3, 6], [10, 8]]).status_code == 200

    def test_convert_league_requires_mexicano(self, client, auth_headers):
        rid = client.post("/api/registrations", json={"name": "Lobby"}, headers=auth_headers).json()["id"]
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={"tournament_type": "group_playoff", "player_names": NAMES, "league": True},
            headers=auth_headers,
        )
        assert r.status_code == 422

    def test_courts_cannot_be_added(self, client, auth_headers):
        tid = _create(client, auth_headers)
        r = client.patch(f"/api/tournaments/{tid}/mex/courts", json={"court_names": ["C1"]}, headers=auth_headers)
        assert r.status_code == 400


# ── Round lifecycle ───────────────────────────────────────────────────────────


class TestLifecycle:
    def test_draft_window_publish_close(self, client, auth_headers, pushes):
        tid = _create(client, auth_headers)
        start, end = time.time() + 3600, time.time() + 7200
        draft = _draft(client, tid, auth_headers, window_start=start, deadline=end)
        assert draft["current_round"] == 1 and len(draft["matches"]) == 2
        assert draft["round"]["status"] == "draft" and draft["round"]["deadline"] == end
        assert pushes == []  # a draft never pushes

        r = client.patch(
            f"/api/tournaments/{tid}/mex/rounds/1/window",
            json={"window_start": None, "deadline": end},
            headers=auth_headers,
        )
        assert r.status_code == 200 and r.json()["round"]["window_start"] is None

        pub = _publish(client, tid, auth_headers, 1)
        assert pub["round"]["status"] == "published"
        assert pushes == [[m["id"] for m in draft["matches"]]]

        for m in draft["matches"]:
            assert _record(client, tid, auth_headers, m["id"]).status_code == 200
        r = client.post(f"/api/tournaments/{tid}/mex/rounds/1/close", json={}, headers=auth_headers)
        assert r.status_code == 200, r.text
        assert r.json()["round"]["status"] == "closed"
        assert _status(client, tid)["round_info"][0]["status"] == "closed"

    def test_window_order_validated(self, client, auth_headers):
        tid = _create(client, auth_headers)
        r = client.post(
            f"/api/tournaments/{tid}/mex/rounds/draft",
            json={"window_start": 200, "deadline": 100},
            headers=auth_headers,
        )
        assert r.status_code == 422

    def test_next_round_needs_closed_round(self, client, auth_headers):
        tid = _create(client, auth_headers)
        _published_round(client, tid, auth_headers)
        r = client.post(f"/api/tournaments/{tid}/mex/rounds/draft", json={}, headers=auth_headers)
        assert r.status_code == 400 and "Close round 1" in r.json()["detail"]
        # The legacy next-round route drafts too and follows the same rule.
        r = client.post(f"/api/tournaments/{tid}/mex/next-round", json={}, headers=auth_headers)
        assert r.status_code == 400

    def test_publish_twice_conflicts(self, client, auth_headers):
        tid = _create(client, auth_headers)
        _published_round(client, tid, auth_headers)
        r = client.post(f"/api/tournaments/{tid}/mex/rounds/1/publish", headers=auth_headers)
        assert r.status_code == 409

    def test_deadline_passed(self, client, auth_headers):
        tid = _create(client, auth_headers)
        _draft(client, tid, auth_headers, deadline=time.time() - 10)
        assert _status(client, tid, auth_headers)["deadline_passed"] is False  # a draft is not running
        _publish(client, tid, auth_headers, 1)
        st = _status(client, tid)
        assert st["deadline_passed"] is True
        assert st["current_round_info"]["round_number"] == 1

    def test_close_needs_resolutions(self, client, auth_headers):
        tid = _create(client, auth_headers)
        ms = _published_round(client, tid, auth_headers)
        _record(client, tid, auth_headers, ms[0]["id"])
        r = client.post(f"/api/tournaments/{tid}/mex/rounds/1/close", json={}, headers=auth_headers)
        assert r.status_code == 400 and "Resolve every unplayed match" in r.json()["detail"]

    def test_close_with_walkover_and_annul(self, client, auth_headers):
        tid = _create(client, auth_headers, player_names=NAMES + ["Ivo", "Juan", "Kiko", "Luis"])
        ms = _published_round(client, tid, auth_headers)
        _record(client, tid, auth_headers, ms[0]["id"])
        body = {
            "resolutions": {
                ms[1]["id"]: {"action": "walkover", "winner_team": 2},
                ms[2]["id"]: {"action": "annul"},
            }
        }
        r = client.post(f"/api/tournaments/{tid}/mex/rounds/1/close", json=body, headers=auth_headers)
        assert r.status_code == 200, r.text
        res = r.json()["result"]
        assert res["walkover_ids"] == [ms[1]["id"]] and res["annulled_ids"] == [ms[2]["id"]]
        all_ids = {m["id"]: m for m in _matches(client, tid)["all_matches"]}
        assert ms[2]["id"] not in all_ids
        wo = all_ids[ms[1]["id"]]
        assert wo["walkover"] is True and wo["sets"] == [[0, 6], [0, 6]] and wo["score_confirmed"] is True
        # Walkovers are never ELO-rated; played matches are.
        assert has_match_elo_log(tid, ms[0]["id"], "padel")
        assert not has_match_elo_log(tid, ms[1]["id"], "padel")

    def test_walkover_win_setting(self, client, auth_headers, bob_headers):
        tid = _create(client, auth_headers)
        ms = _published_round(client, tid, auth_headers)
        _record(client, tid, auth_headers, ms[0]["id"])
        body = {"resolutions": {ms[1]["id"]: {"action": "walkover", "winner_team": 1}}}
        client.post(f"/api/tournaments/{tid}/mex/rounds/1/close", json=body, headers=auth_headers)
        winner = ms[1]["team1_ids"][0]

        def points() -> int:
            rows = _status(client, tid)["leaderboard"]
            return next(r["league_points"] for r in rows if r["player_id"] == winner)

        url = f"/api/tournaments/{tid}/mex/league-settings"
        assert _status(client, tid)["league_config"]["walkover_win_counts"] is False and points() == 0
        assert client.patch(url, json={"walkover_win_counts": True}).status_code == 401
        assert client.patch(url, json={"walkover_win_counts": True}, headers=bob_headers).status_code == 403
        assert client.patch(url, json={"win_points": 9}, headers=auth_headers).status_code == 422
        r = client.patch(url, json={"walkover_win_counts": True}, headers=auth_headers)
        assert r.status_code == 200 and r.json()["league_config"]["walkover_win_counts"] is True
        assert points() == 3

    def test_pairing_closeness_setting(self, client, auth_headers):
        tid = _create(client, auth_headers, league_config={"pairing_closeness": 25})
        url = f"/api/tournaments/{tid}/mex/league-settings"
        assert _status(client, tid)["league_config"]["pairing_closeness"] == 25
        client.patch(url, json={"walkover_win_counts": True}, headers=auth_headers)
        r = client.patch(url, json={"pairing_closeness": 75}, headers=auth_headers)
        # One setting at a time: the other one keeps its value.
        config = r.json()["league_config"]
        assert config["pairing_closeness"] == 75 and config["walkover_win_counts"] is True
        assert client.patch(url, json={"pairing_closeness": 101}, headers=auth_headers).status_code == 422

    def test_postpone_route_and_late_score(self, client, auth_headers):
        tid = _create(client, auth_headers)
        ms = _published_round(client, tid, auth_headers)
        late = ms[0]["id"]
        r = client.post(f"/api/tournaments/{tid}/mex/matches/{late}/postpone", json={}, headers=auth_headers)
        assert r.status_code == 200 and r.json()["match"]["postponed"] is True
        _record(client, tid, auth_headers, ms[1]["id"])
        assert (
            client.post(f"/api/tournaments/{tid}/mex/rounds/1/close", json={}, headers=auth_headers).status_code == 200
        )
        assert _matches(client, tid)["postponed"][0]["id"] == late
        assert _status(client, tid)["postponed_match_ids"] == [late]

        # Round 2 runs while the postponed match stays open.
        _published_round(client, tid, auth_headers)
        r = _record(client, tid, auth_headers, late, WIN_2_1)
        assert r.status_code == 200, r.text
        assert has_match_elo_log(tid, late, "padel")  # rated when entered
        assert _status(client, tid)["postponed_match_ids"] == []
        undo = client.post(f"/api/tournaments/{tid}/mex/matches/{late}/postpone", json={}, headers=auth_headers)
        assert undo.status_code == 409  # already scored

    def test_postpone_draft_match_rejected(self, client, auth_headers):
        tid = _create(client, auth_headers)
        mid = _draft(client, tid, auth_headers)["matches"][0]["id"]
        r = client.post(f"/api/tournaments/{tid}/mex/matches/{mid}/postpone", json={}, headers=auth_headers)
        assert r.status_code == 409

    def test_organizer_routes_need_editor(self, client, auth_headers, alice_headers):
        tid = _create(client, auth_headers)
        assert (
            client.post(f"/api/tournaments/{tid}/mex/rounds/draft", json={}, headers=alice_headers).status_code == 403
        )
        _draft(client, tid, auth_headers)
        for path, body in (
            ("rounds/1/publish", None),
            ("rounds/1/close", {}),
            ("rounds/1/regenerate", {"scope": "full"}),
            ("rounds/1/flags", {"player_id": "x"}),
        ):
            r = client.post(f"/api/tournaments/{tid}/mex/{path}", json=body, headers=alice_headers)
            assert r.status_code == 403, path
        r = client.patch(f"/api/tournaments/{tid}/mex/rounds/1/window", json={}, headers=alice_headers)
        assert r.status_code == 403

    def test_session_mexicano_rejects_league_routes(self, client, auth_headers):
        r = client.post(
            "/api/tournaments/mexicano", json={"name": "S", "player_names": NAMES[:4]}, headers=auth_headers
        )
        tid = r.json()["id"]
        assert client.post(f"/api/tournaments/{tid}/mex/rounds/draft", json={}, headers=auth_headers).status_code == 400


# ── Draft visibility ──────────────────────────────────────────────────────────


class TestDraftVisibility:
    def test_draft_hidden_from_anonymous_player_and_tv(self, client, auth_headers):
        tid = _create(client, auth_headers)
        draft = _draft(client, tid, auth_headers)
        pid = draft["matches"][0]["team1_ids"][0]
        player = _player_headers(client, tid, auth_headers, pid)
        for headers in (None, player):  # anonymous / TV, and a player token
            data = _matches(client, tid, headers)
            assert data["current_round"] == 0
            assert data["current_matches"] == [] and data["pending"] == [] and data["all_matches"] == []
            st = _status(client, tid, headers)
            assert st["current_round"] == 0 and st["round_info"] == [] and st["current_sit_out_ids"] == []
            assert st["league_flags"] is None
        ws = client.get(f"/api/tournaments/{tid}/workspace").json()
        assert ws["data"]["current_matches"] == [] and ws["status"]["round_info"] == []
        # The organizer sees the draft.
        org = _matches(client, tid, auth_headers)
        assert org["current_round"] == 1 and len(org["current_matches"]) == 2
        assert _status(client, tid, auth_headers)["round_info"][0]["status"] == "draft"

    def test_player_cannot_score_draft(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _draft(client, tid, auth_headers)["matches"][0]
        player = _player_headers(client, tid, auth_headers, m["team1_ids"][0])
        assert _record(client, tid, player, m["id"]).status_code == 403
        assert _record(client, tid, auth_headers, m["id"]).status_code == 409

    def test_previous_round_stays_visible_while_next_is_draft(self, client, auth_headers):
        tid = _create(client, auth_headers)
        ms = _published_round(client, tid, auth_headers)
        for m in ms:
            _record(client, tid, auth_headers, m["id"])
        client.post(f"/api/tournaments/{tid}/mex/rounds/1/close", json={}, headers=auth_headers)
        _draft(client, tid, auth_headers)
        data = _matches(client, tid)
        assert data["current_round"] == 1
        assert {m["id"] for m in data["all_matches"]} == {m["id"] for m in ms}
        assert [r["round_number"] for r in _status(client, tid)["round_info"]] == [1]

    def test_opponents_endpoint_hides_draft(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _draft(client, tid, auth_headers)["matches"][0]
        player = _player_headers(client, tid, auth_headers, m["team1_ids"][0])
        url = f"/api/tournaments/{tid}/player/opponents"
        assert client.get(url, headers=player).json()["opponents"] == []
        _publish(client, tid, auth_headers, 1)
        assert len(client.get(url, headers=player).json()["opponents"]) == 3


# ── Set scoring ───────────────────────────────────────────────────────────────


class TestRecordTennis:
    def test_points_record_rejected(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _published_round(client, tid, auth_headers)[0]
        r = client.post(
            f"/api/tournaments/{tid}/mex/record",
            json={"match_id": m["id"], "score1": 6, "score2": 2},
            headers=auth_headers,
        )
        assert r.status_code == 400 and "sets" in r.json()["detail"]

    def test_admin_record_and_standings(self, client, auth_headers):
        tid = _create(client, auth_headers)
        ms = _published_round(client, tid, auth_headers)
        assert _record(client, tid, auth_headers, ms[0]["id"], [[6, 5], [6, 3]]).status_code == 400  # unfinished set
        r = _record(client, tid, auth_headers, ms[0]["id"], LOSS_1_2)
        assert r.status_code == 200 and r.json()["score_confirmed"] is True
        board = {e["player_id"]: e for e in _status(client, tid)["leaderboard"]}
        for pid in ms[0]["team2_ids"]:
            assert board[pid]["league_points"] == 3 and board[pid]["wins"] == 1
        for pid in ms[0]["team1_ids"]:
            assert board[pid]["league_points"] == 1 and board[pid]["third_set_losses"] == 1
        # An organizer can re-record.
        assert _record(client, tid, auth_headers, ms[0]["id"], WIN_2_0).status_code == 200
        board = {e["player_id"]: e for e in _status(client, tid)["leaderboard"]}
        assert {board[pid]["league_points"] for pid in ms[0]["team1_ids"]} == {3}

    def test_player_immediate(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _published_round(client, tid, auth_headers)[0]
        pid = m["team1_ids"][0]
        player = _player_headers(client, tid, auth_headers, pid)
        r = _record(client, tid, player, m["id"])
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "completed" and r.json()["score_confirmed"] is True
        stored = next(x for x in _matches(client, tid)["all_matches"] if x["id"] == m["id"])
        assert stored["scored_by"] == pid and stored["scored_at"] is not None
        assert has_match_elo_log(tid, m["id"], "padel")
        # A player never overwrites a recorded score.
        assert _record(client, tid, player, m["id"], WIN_2_1).status_code == 409

    def test_player_not_in_match_forbidden(self, client, auth_headers):
        tid = _create(client, auth_headers)
        ms = _published_round(client, tid, auth_headers)
        other = _player_headers(client, tid, auth_headers, ms[1]["team1_ids"][0])
        assert _record(client, tid, other, ms[0]["id"]).status_code == 403

    def test_player_required_confirmation_then_accept(self, client, auth_headers):
        tid = _create(client, auth_headers)
        _set_confirmation(client, tid, auth_headers, "required")
        m = _published_round(client, tid, auth_headers)[0]
        submitter = _player_headers(client, tid, auth_headers, m["team1_ids"][0])
        opponent = _player_headers(client, tid, auth_headers, m["team2_ids"][0])
        r = _record(client, tid, submitter, m["id"], WIN_2_1)
        assert r.status_code == 200 and r.json()["status"] == "in_progress" and r.json()["score_confirmed"] is False
        assert all(e["matches_played"] == 0 for e in _status(client, tid)["leaderboard"])
        assert not has_match_elo_log(tid, m["id"], "padel")

        r = client.post(f"/api/tournaments/{tid}/matches/{m['id']}/accept", headers=opponent)
        assert r.status_code == 200, r.text
        stored = next(x for x in _matches(client, tid)["all_matches"] if x["id"] == m["id"])
        assert stored["status"] == "completed" and stored["score_confirmed"] is True
        assert stored["sets"] == WIN_2_1
        assert has_match_elo_log(tid, m["id"], "padel")

    def test_dispute_and_resolve(self, client, auth_headers):
        tid = _create(client, auth_headers)
        _set_confirmation(client, tid, auth_headers, "required")  # immediate scores cannot be corrected
        m = _published_round(client, tid, auth_headers)[0]
        submitter = _player_headers(client, tid, auth_headers, m["team1_ids"][0])
        opponent = _player_headers(client, tid, auth_headers, m["team2_ids"][0])
        assert _record(client, tid, submitter, m["id"], WIN_2_0).status_code == 200

        # Points corrections do not apply to league matches; set corrections are strict.
        r = client.post(
            f"/api/tournaments/{tid}/matches/{m['id']}/correct",
            json={"match_id": m["id"], "score1": 1, "score2": 2},
            headers=opponent,
        )
        assert r.status_code == 400
        bad = client.post(
            f"/api/tournaments/{tid}/matches/{m['id']}/correct-tennis",
            json={"match_id": m["id"], "sets": [[5, 6], [2, 6]]},
            headers=opponent,
        )
        assert bad.status_code == 400
        r = client.post(
            f"/api/tournaments/{tid}/matches/{m['id']}/correct-tennis",
            json={"match_id": m["id"], "sets": LOSS_1_2},
            headers=opponent,
        )
        assert r.status_code == 200, r.text
        r = client.post(
            f"/api/tournaments/{tid}/matches/{m['id']}/resolve-dispute",
            json={"chosen": "correction"},
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        stored = next(x for x in _matches(client, tid)["all_matches"] if x["id"] == m["id"])
        assert stored["sets"] == LOSS_1_2 and stored["disputed"] is False
        board = {e["player_id"]: e for e in _status(client, tid)["leaderboard"]}
        assert {board[pid]["league_points"] for pid in m["team2_ids"]} == {3}

    def test_off_format_review_then_approve(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _published_round(client, tid, auth_headers)[0]
        player = _player_headers(client, tid, auth_headers, m["team1_ids"][0])
        r = _record(client, tid, player, m["id"], [[6, 4], [3, 6], [10, 7]], decider="match_tiebreak")
        assert r.status_code == 200 and r.json()["review"] is True
        stored = next(x for x in _matches(client, tid)["all_matches"] if x["id"] == m["id"])
        assert stored["format_review"] is True and stored["status"] == "scheduled"
        r = client.post(f"/api/tournaments/{tid}/matches/{m['id']}/approve-review", headers=auth_headers)
        assert r.status_code == 200, r.text
        stored = next(x for x in _matches(client, tid)["all_matches"] if x["id"] == m["id"])
        assert stored["status"] == "completed" and stored["format_review"] is False
        assert stored["effective_decider"] == "match_tiebreak"

    def test_admin_record_clears_review(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _published_round(client, tid, auth_headers)[0]
        player = _player_headers(client, tid, auth_headers, m["team1_ids"][0])
        _record(client, tid, player, m["id"], [[6, 4], [3, 6], [10, 7]], decider="match_tiebreak")
        assert _record(client, tid, auth_headers, m["id"], WIN_2_0).status_code == 200
        stored = next(x for x in _matches(client, tid)["all_matches"] if x["id"] == m["id"])
        assert stored["format_review"] is False and stored["review_sets"] is None and stored["sets"] == WIN_2_0

    def test_clear_result(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _published_round(client, tid, auth_headers)[0]
        _record(client, tid, auth_headers, m["id"])
        r = client.post(f"/api/tournaments/{tid}/matches/{m['id']}/clear", headers=auth_headers)
        assert r.status_code == 200
        assert all(e["matches_played"] == 0 for e in _status(client, tid)["leaderboard"])

    def test_hub_path_rank_uses_league_order(self, client, auth_headers):
        """The Player Hub "Your tournament" rank agrees with the league standings.

        Equal league points: set difference decides (6-0 6-0 winners first), not the
        session-Mexicano Buchholz order (which would put the 2-1 winners first).
        """
        tid = _create(client, auth_headers)
        ms = _published_round(client, tid, auth_headers)
        assert _record(client, tid, auth_headers, ms[0]["id"], [[6, 0], [6, 0]]).status_code == 200
        assert _record(client, tid, auth_headers, ms[1]["id"], WIN_2_1).status_code == 200
        board = {e["player_id"]: e["rank"] for e in _status(client, tid)["leaderboard"]}
        assert {board[pid] for pid in ms[0]["team1_ids"]} == {1, 2}
        t = _engine(tid)
        for pid, rank in board.items():
            rows = _build_mex_path_rows(t, pid)
            assert rows[-1].rank == rank, pid

    def test_elo_weight_is_full_sets(self, client, auth_headers):
        tid = _create(client, auth_headers, total_points_per_match=8)
        m = _published_round(client, tid, auth_headers)[0]
        _record(client, tid, auth_headers, m["id"])
        match = _engine(tid)._match_index[m["id"]]
        # Sets weight, never scaled by the Mexicano points length factor.
        assert elo_match_weight(_tournaments[tid], match) == SCORE_FORMAT_WEIGHTS[EloScoreFormat.SETS]


class TestMatchFormat:
    def _url(self, tid: str, mid: str) -> str:
        return f"/api/tournaments/{tid}/matches/{mid}/format"

    def test_decider_allowed_points_rejected(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _published_round(client, tid, auth_headers)[0]
        r = client.patch(self._url(tid, m["id"]), json={"override": {"points_target": 20}}, headers=auth_headers)
        assert r.status_code == 400
        r = client.patch(self._url(tid, m["id"]), json={"override": {"mode": "points"}}, headers=auth_headers)
        assert r.status_code == 400
        r = client.patch(
            self._url(tid, m["id"]), json={"override": {"decider": "match_tiebreak"}}, headers=auth_headers
        )
        assert r.status_code == 200, r.text
        assert r.json()["match"]["effective_decider"] == "match_tiebreak"
        assert "effective_points_target" not in r.json()["match"]
        assert _record(client, tid, auth_headers, m["id"], [[6, 4], [3, 6], [10, 5]]).status_code == 200

    def test_decider_change_on_three_set_score_needs_sets(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _published_round(client, tid, auth_headers)[0]
        _record(client, tid, auth_headers, m["id"], WIN_2_1)
        url = self._url(tid, m["id"])
        r = client.patch(url, json={"override": {"decider": "match_tiebreak"}}, headers=auth_headers)
        assert r.status_code == 409
        r = client.patch(
            url,
            json={"override": {"decider": "match_tiebreak"}, "sets": [[6, 4], [3, 6], [10, 8]]},
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        assert r.json()["match"]["sets"] == [[6, 4], [3, 6], [10, 8]]


# ── Regeneration ──────────────────────────────────────────────────────────────


class TestRegenerate:
    def test_regenerate_affected_keeps_locked_and_pushes(self, client, auth_headers, pushes):
        tid = _create(client, auth_headers, player_names=NAMES + ["Ivo", "Juan", "Kiko", "Luis"])
        ms = _published_round(client, tid, auth_headers)
        pushes.clear()
        locked, target = ms[0], ms[1]
        _record(client, tid, auth_headers, locked["id"])
        flagged = target["team1_ids"][0]
        r = client.post(
            f"/api/tournaments/{tid}/mex/rounds/1/flags",
            json={"player_id": flagged, "note": "sick"},
            headers=auth_headers,
        )
        assert r.status_code == 200 and r.json()["affected_match_ids"] == [target["id"]]
        assert _status(client, tid, auth_headers)["affected_match_ids"] == [target["id"]]

        r = client.post(f"/api/tournaments/{tid}/mex/rounds/1/regenerate", json={"scope": "full"}, headers=auth_headers)
        assert r.status_code == 409  # a scored match blocks a full regeneration
        r = client.post(
            f"/api/tournaments/{tid}/mex/rounds/1/regenerate", json={"scope": "affected"}, headers=auth_headers
        )
        assert r.status_code == 200, r.text
        body = r.json()
        ids = {m["id"] for m in body["matches"]}
        assert locked["id"] in ids and ms[2]["id"] in ids and target["id"] not in ids
        assert flagged not in {pid for m in body["matches"] for pid in m["team1_ids"] + m["team2_ids"]}
        assert body["result"]["removed"][0]["match_id"] == target["id"]
        # Three players left: no new match, so no push.
        assert body["result"]["added"] == [] and pushes == []
        assert len(body["result"]["left_out_ids"]) == 3

    def test_regenerate_published_pushes_new_matches(self, client, auth_headers, pushes):
        tid = _create(client, auth_headers)
        _published_round(client, tid, auth_headers)
        pushes.clear()
        r = client.post(f"/api/tournaments/{tid}/mex/rounds/1/regenerate", json={"scope": "full"}, headers=auth_headers)
        assert r.status_code == 200, r.text
        added = [s["match_id"] for s in r.json()["result"]["added"]]
        assert len(added) == 2 and pushes == [added]

    def test_regenerate_draft_sends_no_push(self, client, auth_headers, pushes):
        tid = _create(client, auth_headers)
        _draft(client, tid, auth_headers)
        r = client.post(f"/api/tournaments/{tid}/mex/rounds/1/regenerate", json={"scope": "full"}, headers=auth_headers)
        assert r.status_code == 200 and pushes == []

    def test_regenerate_only_latest_round(self, client, auth_headers):
        tid = _create(client, auth_headers)
        _draft(client, tid, auth_headers)
        r = client.post(f"/api/tournaments/{tid}/mex/rounds/2/regenerate", json={"scope": "full"}, headers=auth_headers)
        assert r.status_code == 409


# ── Player "can't play" flag ──────────────────────────────────────────────────


class TestPlayerFlagSecurity:
    def _url(self, tid: str, n: int) -> str:
        return f"/api/tournaments/{tid}/mex/rounds/{n}/unavailable"

    def test_admin_jwt_forbidden(self, client, auth_headers):
        tid = _create(client, auth_headers)
        r = client.post(self._url(tid, 1), json={}, headers=auth_headers)
        assert r.status_code == 403

    def test_anonymous_forbidden(self, client, auth_headers):
        tid = _create(client, auth_headers)
        assert client.post(self._url(tid, 1), json={}).status_code == 403

    def test_token_from_another_tournament_forbidden(self, client, auth_headers):
        tid = _create(client, auth_headers)
        other = _create(client, auth_headers)
        pid = _engine(other).players[0].id
        headers = _player_headers(client, other, auth_headers, pid)
        assert client.post(self._url(tid, 1), json={}, headers=headers).status_code == 403
        # A forged token naming a player of *tid* but signed for another tournament is no better.
        forged = {"Authorization": f"Bearer {create_player_token(other, _engine(tid).players[0].id)}"}
        assert client.post(self._url(tid, 1), json={}, headers=forged).status_code == 403
        assert _engine(tid).unavailable_flags(1) == {}

    def test_no_player_id_spoofing(self, client, auth_headers):
        tid = _create(client, auth_headers)
        t = _engine(tid)
        me, victim = t.players[0].id, t.players[1].id
        headers = _player_headers(client, tid, auth_headers, me)
        r = client.post(self._url(tid, 1), json={"player_id": victim}, headers=headers)
        assert r.status_code == 422  # unknown field rejected
        r = client.post(self._url(tid, 1), json={"note": "away"}, headers=headers)
        assert r.status_code == 200 and r.json()["player_id"] == me
        assert set(t.unavailable_flags(1)) == {me}

    def test_conflict_after_score(self, client, auth_headers):
        tid = _create(client, auth_headers)
        m = _published_round(client, tid, auth_headers)[0]
        pid = m["team1_ids"][0]
        headers = _player_headers(client, tid, auth_headers, pid)
        _record(client, tid, auth_headers, m["id"])
        assert client.post(self._url(tid, 1), json={}, headers=headers).status_code == 409
        # The next round is still open for a flag.
        assert client.post(self._url(tid, 2), json={}, headers=headers).status_code == 200

    def test_conflict_for_removed_player(self, client, auth_headers):
        tid = _create(client, auth_headers, player_names=NAMES + ["Ivo"])
        pid = _engine(tid).players[-1].id
        headers = _player_headers(client, tid, auth_headers, pid)
        assert client.delete(f"/api/tournaments/{tid}/players/{pid}", headers=auth_headers).status_code == 200
        assert client.post(self._url(tid, 1), json={}, headers=headers).status_code == 409

    def test_round_must_be_current_or_next(self, client, auth_headers):
        tid = _create(client, auth_headers)
        headers = _player_headers(client, tid, auth_headers, _engine(tid).players[0].id)
        assert client.post(self._url(tid, 3), json={}, headers=headers).status_code == 400
        assert client.post(self._url(tid, 0), json={}, headers=headers).status_code == 400

    def test_note_limit_and_plain_text(self, client, auth_headers):
        tid = _create(client, auth_headers)
        headers = _player_headers(client, tid, auth_headers, _engine(tid).players[0].id)
        assert client.post(self._url(tid, 1), json={"note": "x" * 201}, headers=headers).status_code == 422
        note = "<b>away</b>\x07 til Friday"
        r = client.post(self._url(tid, 1), json={"note": note}, headers=headers)
        assert r.status_code == 200 and r.json()["note"] == "<b>away</b> til Friday"

    def test_rate_limited(self, client, auth_headers):
        tid = _create(client, auth_headers)
        headers = _player_headers(client, tid, auth_headers, _engine(tid).players[0].id)
        codes = [
            client.post(self._url(tid, 1), json={"available": i % 2 == 1}, headers=headers).status_code
            for i in range(11)
        ]
        assert codes[:10] == [200] * 10 and codes[10] == 429


class TestPlayerFlag:
    def _url(self, tid: str, n: int) -> str:
        return f"/api/tournaments/{tid}/mex/rounds/{n}/unavailable"

    def test_flag_and_clear_next_round(self, client, auth_headers, sent_emails):
        tid = _create(client, auth_headers)
        pid = _engine(tid).players[0].id
        headers = _player_headers(client, tid, auth_headers, pid)
        r = client.post(self._url(tid, 1), json={"note": "holiday"}, headers=headers)
        assert r.status_code == 200 and r.json()["unavailable"] is True
        mine = client.get(f"/api/tournaments/{tid}/mex/rounds/my-availability", headers=headers).json()
        assert mine["rounds"] == [{"round_number": 1, "unavailable": True, "note": "holiday"}]
        draft = _draft(client, tid, auth_headers)
        assert pid not in {p for m in draft["matches"] for p in m["team1_ids"] + m["team2_ids"]}
        r = client.post(self._url(tid, 1), json={"available": True}, headers=headers)
        assert r.status_code == 200 and r.json()["unavailable"] is False

    def test_flags_only_for_editors(self, client, auth_headers):
        tid = _create(client, auth_headers)
        pid = _engine(tid).players[0].id
        headers = _player_headers(client, tid, auth_headers, pid)
        client.post(self._url(tid, 1), json={"note": "private reason"}, headers=headers)
        assert _status(client, tid)["league_flags"] is None
        assert _status(client, tid, headers)["league_flags"] is None
        flags = _status(client, tid, auth_headers)["league_flags"]
        assert flags["next_round"] == 1 and flags["next"][pid]["note"] == "private reason"
        _published_round(client, tid, auth_headers)
        assert "unavailable" not in _status(client, tid)["round_info"][0]
        assert _status(client, tid, auth_headers)["round_info"][0]["unavailable"][pid]["note"] == "private reason"

    def test_my_availability_player_only(self, client, auth_headers):
        tid = _create(client, auth_headers)
        url = f"/api/tournaments/{tid}/mex/rounds/my-availability"
        assert client.get(url, headers=auth_headers).status_code == 403
        assert client.get(url).status_code == 403

    def test_team_mode_member_flags_team(self, client, auth_headers):
        tid = _create(
            client,
            auth_headers,
            team_mode=True,
            teams=[NAMES[0:2], NAMES[2:4], NAMES[4:6], NAMES[6:8]],
        )
        t = _engine(tid)
        team_id, members = next(iter(t.team_roster.items()))
        headers = _player_headers(client, tid, auth_headers, members[1])
        r = client.post(self._url(tid, 1), json={}, headers=headers)
        assert r.status_code == 200 and r.json()["player_id"] == team_id
        assert set(t.unavailable_flags(1)) == {team_id}

    def test_email_to_owner_and_co_editors(self, client, auth_headers, sent_emails):
        tid = _create(client, auth_headers)
        user_store.set_email("admin", "owner@example.com")
        user_store.set_email("alice", "alice@example.com")
        add_co_editor(tid, "alice")
        m = _published_round(client, tid, auth_headers)[0]
        pid = m["team1_ids"][0]
        headers = _player_headers(client, tid, auth_headers, pid)
        r = client.post(self._url(tid, 1), json={"note": "<script>x</script>"}, headers=headers)
        assert r.status_code == 200
        assert sorted(e["to"] for e in sent_emails) == ["alice@example.com", "owner@example.com"]
        name = _engine(tid)._player_map[pid].name
        assert name in sent_emails[0]["subject"] and "round 1" in sent_emails[0]["subject"]
        assert "<script>" not in sent_emails[0]["body"] and "&lt;script&gt;" in sent_emails[0]["body"]
        # Clearing the flag sends nothing; the organizer's own flag sends nothing.
        sent_emails.clear()
        client.post(self._url(tid, 1), json={"available": True}, headers=headers)
        client.post(f"/api/tournaments/{tid}/mex/rounds/1/flags", json={"player_id": pid}, headers=auth_headers)
        assert sent_emails == []

    def test_email_failure_never_fails_request(self, client, auth_headers, monkeypatch):
        tid = _create(client, auth_headers)
        user_store.set_email("admin", "owner@example.com")

        def _boom(*a, **kw):
            raise RuntimeError("transport down")

        monkeypatch.setattr(league_alerts, "send_email_background", _boom)
        headers = _player_headers(client, tid, auth_headers, _engine(tid).players[0].id)
        assert client.post(self._url(tid, 1), json={}, headers=headers).status_code == 200

    def test_admin_flag_validation(self, client, auth_headers):
        tid = _create(client, auth_headers)
        url = f"/api/tournaments/{tid}/mex/rounds/1/flags"
        assert client.post(url, json={"player_id": "nobody"}, headers=auth_headers).status_code == 409
        pid = _engine(tid).players[0].id
        r = client.post(url, json={"player_id": pid, "note": "told me"}, headers=auth_headers)
        assert r.status_code == 200 and r.json()["note"] == "told me"


# ── Players ───────────────────────────────────────────────────────────────────


class TestLateJoiner:
    def test_late_joiner_starts_at_zero_and_joins_next_draft(self, client, auth_headers):
        tid = _create(client, auth_headers, player_names=NAMES[:7] + ["Hugo"])
        ms = _published_round(client, tid, auth_headers)
        for m in ms:
            _record(client, tid, auth_headers, m["id"])
        client.post(f"/api/tournaments/{tid}/mex/rounds/1/close", json={}, headers=auth_headers)
        for name in ("Ivo", "Juan", "Kiko", "Luis"):
            r = client.post(f"/api/tournaments/{tid}/players", json={"name": name}, headers=auth_headers)
            assert r.status_code == 200, r.text
        board = {e["player"]: e for e in _status(client, tid, auth_headers)["leaderboard"]}
        assert board["Ivo"]["league_points"] == 0 and board["Ivo"]["matches_played"] == 0
        draft = _draft(client, tid, auth_headers)
        assert len(draft["matches"]) == 3  # 12 players, everyone paired


# ── Sports: tennis singles (1v1) and padel doubles (2v2) ──────────────────────


class TestSportVariants:
    def test_tennis_singles_league(self, client, auth_headers, pushes):
        """Tennis 1v1 (team_mode, no roster): leave-out in twos, the player flag, regenerate, sets."""
        tid = _create(client, auth_headers, player_names=NAMES[:5], sport="tennis", team_mode=True)
        st = _status(client, tid, auth_headers)
        assert st["mode"] == "league" and st["sport"] == "tennis" and st["team_mode"] is True
        draft = _draft(client, tid, auth_headers)
        assert len(draft["matches"]) == 2
        assert all(len(m["team1_ids"]) == 1 and len(m["team2_ids"]) == 1 for m in draft["matches"])
        assert len(draft["left_out_ids"]) == 1
        left_out = draft["left_out_ids"][0]
        _publish(client, tid, auth_headers, 1)

        # The single player flags themselves with their own tournament token.
        target = draft["matches"][0]
        flagged = target["team1_ids"][0]
        headers = _player_headers(client, tid, auth_headers, flagged)
        avail = client.get(f"/api/tournaments/{tid}/mex/rounds/my-availability", headers=headers).json()
        assert avail["player_id"] == flagged
        r = client.post(f"/api/tournaments/{tid}/mex/rounds/1/unavailable", json={"note": "away"}, headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["player_id"] == flagged and r.json()["affected_match_ids"] == [target["id"]]

        # Regenerate the affected match with the left-out player: a new 1v1 without the flagged one.
        pushes.clear()
        r = client.post(
            f"/api/tournaments/{tid}/mex/rounds/1/regenerate",
            json={"scope": "affected", "extra_ids": [left_out]},
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["result"]["added"]) == 1
        new = next(m for m in body["matches"] if m["id"] == body["result"]["added"][0]["match_id"])
        assert set(new["team1_ids"] + new["team2_ids"]) == {target["team2_ids"][0], left_out}
        assert len(pushes) == 1

        # Sets for a singles match: 2/1/0 points go to one player each.
        assert _record(client, tid, auth_headers, new["id"], WIN_2_1).status_code == 200
        board = {e["player_id"]: e for e in _status(client, tid)["leaderboard"]}
        assert board[new["team1_ids"][0]]["league_points"] == 3
        assert board[new["team2_ids"][0]]["league_points"] == 1
        assert board[new["team2_ids"][0]]["third_set_losses"] == 1

    def test_tennis_singles_flag_for_next_round(self, client, auth_headers):
        tid = _create(client, auth_headers, player_names=NAMES[:4], sport="tennis", team_mode=True)
        ms = _published_round(client, tid, auth_headers)
        for m in ms:
            assert _record(client, tid, auth_headers, m["id"]).status_code == 200
        assert (
            client.post(f"/api/tournaments/{tid}/mex/rounds/1/close", json={}, headers=auth_headers).status_code == 200
        )
        pid = ms[0]["team1_ids"][0]
        headers = _player_headers(client, tid, auth_headers, pid)
        assert (
            client.post(f"/api/tournaments/{tid}/mex/rounds/2/unavailable", json={}, headers=headers).status_code == 200
        )
        draft = _draft(client, tid, auth_headers)
        assert len(draft["matches"]) == 1 and len(draft["left_out_ids"]) == 1
        assert pid not in {x for m in draft["matches"] for x in m["team1_ids"] + m["team2_ids"]}
        assert pid not in draft["left_out_ids"]

    def test_padel_doubles_league_leave_out_in_fours(self, client, auth_headers):
        tid = _create(client, auth_headers, player_names=NAMES + ["Ivo", "Juan"], sport="padel")
        st = _status(client, tid, auth_headers)
        assert st["sport"] == "padel" and st["team_mode"] is False
        draft = _draft(client, tid, auth_headers)
        assert len(draft["matches"]) == 2
        assert all(len(m["team1_ids"]) == 2 and len(m["team2_ids"]) == 2 for m in draft["matches"])
        assert len(draft["left_out_ids"]) == 2

    def test_tennis_singles_convert_from_lobby(self, client, auth_headers):
        rid = client.post("/api/registrations", json={"name": "Lobby", "sport": "tennis"}, headers=auth_headers).json()[
            "id"
        ]
        for name in NAMES[:4]:
            assert client.post(f"/api/registrations/{rid}/register", json={"player_name": name}).status_code == 200
        r = client.post(
            f"/api/registrations/{rid}/convert",
            json={
                "tournament_type": "mexicano",
                "sport": "tennis",
                "team_mode": True,
                "player_names": NAMES[:4],
                "league": True,
            },
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        tid = r.json()["tournament_id"]
        st = _status(client, tid, auth_headers)
        assert st["mode"] == "league" and st["sport"] == "tennis"
        draft = _draft(client, tid, auth_headers)
        assert len(draft["matches"]) == 2
        assert all(len(m["team1_ids"]) == 1 for m in draft["matches"])


class TestLeagueFlagInLists:
    """The UI shows a league as its own format, so every event list must tell it from a session."""

    def test_flag(self, client, auth_headers):
        body = {"name": "Session", "player_names": NAMES, "court_names": ["C1", "C2"]}
        session = client.post("/api/tournaments/mexicano", json=body, headers=auth_headers).json()["id"]
        for tid, expected in ((_create(client, auth_headers), True), (session, False)):
            rows = client.get("/api/tournaments", headers=auth_headers).json()
            assert next(r for r in rows if r["id"] == tid)["league"] is expected
            assert client.get(f"/api/tournaments/{tid}/meta").json()["league"] is expected
            workspace = client.get(f"/api/tournaments/{tid}/workspace", headers=auth_headers).json()
            assert workspace["tournament"]["league"] is expected
            assert workspace["type"] == "mexicano"
            events = client.get("/api/public-events").json()
            rows = events if isinstance(events, list) else next(v for v in events.values() if isinstance(v, list))
            assert next(r for r in rows if r["id"] == tid)["league"] is expected

    def test_flag_in_the_player_hub(self, client, auth_headers):
        tid = _create(client, auth_headers)
        player = _tournaments[tid]["tournament"].players[0]
        # The fixtures keep player secrets out of the DB; the Hub reads them from there.
        with get_db() as conn:
            conn.execute(
                "INSERT INTO player_secrets (tournament_id, player_id, player_name, passphrase, token)"
                " VALUES (?, ?, ?, 'one-two-three', 'token')",
                (tid, player.id, player.name),
            )
        created = client.post(
            "/api/player-profile",
            json={"name": "Ana", "email": "ana@example.com", "participant_passphrase": "one-two-three"},
        )
        assert created.status_code == 200, created.text
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}
        entries = client.get("/api/player-profile/space", headers=headers).json()["entries"]
        assert [e["league"] for e in entries if e["entity_id"] == tid] == [True]
