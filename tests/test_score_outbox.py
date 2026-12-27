"""Safe retries of score submissions: ``submission_id`` replay and ``expected`` state.

A score that is kept on a device and sent later may arrive twice (the first reply was
lost) or after someone else changed the match. The replay must change nothing: no
history entry, no ELO change, no notification. A stale ``expected`` state must give 409
and leave the recorded score alone.
"""

from __future__ import annotations

import pickle
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

import backend.api.routes_gp as gp_mod
import backend.api.routes_mex as mex_mod
import backend.api.routes_playoff as po_mod
from backend.api.db import get_db
from backend.api.helpers import MATCH_CHANGED, _find_match
from backend.api.state import _tournaments

_EIGHT = ["Alice", "Bob", "Charlie", "Diana", "Eve", "Frank", "Grace", "Hank"]
_FOUR = ["Alice", "Bob", "Carol", "Dave"]
_SETS = [[6, 3], [6, 4]]
_NOTIFIERS = ("notify_score_submitted", "notify_champion", "notify_winners")


def _create(client: TestClient, headers: dict, kind: str, **body: object) -> str:
    r = client.post(f"/api/tournaments/{kind}", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _gp(client: TestClient, headers: dict) -> tuple[str, dict]:
    tid = _create(
        client,
        headers,
        "group-playoff",
        player_names=_EIGHT,
        num_groups=2,
        top_per_group=2,
        num_courts=2,
        score_mode="points",
    )
    groups = client.get(f"/api/tournaments/{tid}/gp/groups", headers=headers).json()
    return tid, next(m for ms in groups["matches"].values() for m in ms)


def _gp_playoff(client: TestClient, headers: dict) -> tuple[str, dict]:
    tid, _ = _gp(client, headers)
    groups = client.get(f"/api/tournaments/{tid}/gp/groups", headers=headers).json()
    for match in (m for ms in groups["matches"].values() for m in ms):
        r = client.post(
            f"/api/tournaments/{tid}/gp/record-group",
            json={"match_id": match["id"], "score1": 6, "score2": 3},
            headers=headers,
        )
        assert r.status_code == 200, r.text
    r = client.post(f"/api/tournaments/{tid}/gp/start-playoffs", json={}, headers=headers)
    assert r.status_code == 200, r.text
    return tid, client.get(f"/api/tournaments/{tid}/gp/playoffs", headers=headers).json()["pending"][0]


def _mex(client: TestClient, headers: dict) -> tuple[str, dict]:
    tid = _create(
        client,
        headers,
        "mexicano",
        player_names=_FOUR,
        court_names=["Court 1"],
        total_points_per_match=32,
        num_rounds=2,
    )
    client.post(f"/api/tournaments/{tid}/mex/next-round", headers=headers)
    return tid, client.get(f"/api/tournaments/{tid}/mex/matches").json()["current_matches"][0]


def _league(client: TestClient, headers: dict) -> tuple[str, dict]:
    tid = _create(
        client,
        headers,
        "mexicano",
        player_names=_FOUR,
        court_names=["Court 1"],
        num_rounds=2,
        league=True,
    )
    r = client.post(f"/api/tournaments/{tid}/mex/next-round", headers=headers)
    assert r.status_code == 200, r.text
    r = client.post(f"/api/tournaments/{tid}/mex/rounds/1/publish", headers=headers)
    assert r.status_code == 200, r.text
    return tid, client.get(f"/api/tournaments/{tid}/mex/matches", headers=headers).json()["current_matches"][0]


def _mex_playoff(client: TestClient, headers: dict) -> tuple[str, dict]:
    tid = _create(
        client,
        headers,
        "mexicano",
        player_names=_EIGHT,
        court_names=["Court 1", "Court 2"],
        total_points_per_match=32,
        num_rounds=1,
    )
    client.post(f"/api/tournaments/{tid}/mex/next-round", headers=headers)
    for match in client.get(f"/api/tournaments/{tid}/mex/matches").json()["current_matches"]:
        client.post(
            f"/api/tournaments/{tid}/mex/record",
            json={"match_id": match["id"], "score1": 20, "score2": 12},
            headers=headers,
        )
    client.post(f"/api/tournaments/{tid}/mex/end", headers=headers)
    r = client.post(
        f"/api/tournaments/{tid}/mex/start-playoffs",
        json={"n_teams": 4},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return tid, client.get(f"/api/tournaments/{tid}/mex/playoffs").json()["pending"][0]


def _po(client: TestClient, headers: dict) -> tuple[str, dict]:
    tid = _create(
        client,
        headers,
        "playoff",
        name="Quick Play-off",
        participant_names=_FOUR,
        court_names=["Court 1"],
        double_elimination=False,
    )
    return tid, client.get(f"/api/tournaments/{tid}/po/playoffs").json()["pending"][0]


# name -> (setup, path under the tournament, score fields)
_ENDPOINTS: dict[str, tuple[Callable, str, dict]] = {
    "gp-group": (_gp, "gp/record-group", {"score1": 6, "score2": 3}),
    "gp-group-tennis": (_gp, "gp/record-group-tennis", {"sets": _SETS}),
    "gp-playoff": (_gp_playoff, "gp/record-playoff", {"score1": 6, "score2": 3}),
    "gp-playoff-tennis": (_gp_playoff, "gp/record-playoff-tennis", {"sets": _SETS}),
    "mex": (_mex, "mex/record", {"score1": 20, "score2": 12}),
    "mex-league-tennis": (_league, "mex/record-tennis", {"sets": _SETS}),
    "mex-playoff": (_mex_playoff, "mex/record-playoff", {"score1": 20, "score2": 12}),
    "mex-playoff-tennis": (_mex_playoff, "mex/record-playoff-tennis", {"sets": _SETS}),
    "po": (_po, "po/record", {"score1": 6, "score2": 3}),
    "po-tennis": (_po, "po/record-tennis", {"sets": _SETS}),
}


def _case(client: TestClient, headers: dict, name: str) -> tuple[str, dict, str, dict]:
    setup, path, score = _ENDPOINTS[name]
    tid, match = setup(client, headers)
    body = {"match_id": match["id"], "submission_id": "sub-00000001", **score}
    return tid, match, f"/api/tournaments/{tid}/{path}", body


def _match(tid: str, mid: str):
    return _find_match(_tournaments[tid]["tournament"], mid)


def _snapshot(tid: str, mid: str) -> tuple:
    """Everything a second write would change: the match and every ELO row."""
    match = _match(tid, mid)
    with get_db() as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE '%elo%'")]
        elo = {table: [tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid")] for table in tables}
    assert tables
    return (match.score, match.sets, match.status, len(match.score_history), elo)


def _expected(match: dict, **changes: object) -> dict:
    return {
        "activity_at": match.get("last_activity_at"),
        "team1_ids": match["team1_ids"],
        "team2_ids": match["team2_ids"],
        **changes,
    }


def _current(tid: str, mid: str) -> dict:
    """The match as a client that has just refetched would send it."""
    from backend.api.helpers import _last_score_activity

    m = _match(tid, mid)
    return {
        "activity_at": _last_score_activity(m),
        "team1_ids": [p.id for p in m.team1],
        "team2_ids": [p.id for p in m.team2],
    }


def _player(client: TestClient, tid: str, headers: dict, player_id: str) -> dict[str, str]:
    secrets = client.get(f"/api/tournaments/{tid}/player-secrets", headers=headers).json()["players"]
    r = client.post(f"/api/tournaments/{tid}/player-auth", json={"passphrase": secrets[player_id]["passphrase"]})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _set_mode(client: TestClient, tid: str, headers: dict, mode: str) -> None:
    r = client.patch(f"/api/tournaments/{tid}/tv-settings", json={"score_confirmation": mode}, headers=headers)
    assert r.status_code == 200


@pytest.fixture
def notified(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Names of the notifications the score routes sent."""
    calls: list[str] = []
    for module in (gp_mod, mex_mod, po_mod):
        for name in _NOTIFIERS:
            if hasattr(module, name):
                monkeypatch.setattr(module, name, lambda *a, _n=name, **k: calls.append(_n))
    return calls


@pytest.mark.parametrize("name", list(_ENDPOINTS))
def test_same_submission_twice_changes_nothing(
    client: TestClient, auth_headers: dict, notified: list[str], name: str
) -> None:
    tid, match, url, body = _case(client, auth_headers, name)
    body["expected"] = _expected(match)
    unplayed = _snapshot(tid, match["id"])
    first = client.post(url, json=body, headers=auth_headers)
    assert first.status_code == 200, first.text
    recorded = _snapshot(tid, match["id"])
    assert recorded[-1] != unplayed[-1], "the first try must rate the match, or the replay proves nothing"
    calls = list(notified)

    # The retry carries the expected state of before the first try.
    again = client.post(url, json=body, headers=auth_headers)
    assert again.status_code == 200, again.text
    assert again.json() == {"ok": True, "replayed": True, "review": False}
    assert _snapshot(tid, match["id"]) == recorded
    assert notified == calls
    ids = [e.get("submission_id") for e in _match(tid, match["id"]).score_history]
    assert ids.count("sub-00000001") == 1


@pytest.mark.parametrize("kind", ["po", "gp-playoff"])
def test_replayed_final_announces_the_champion_once(
    client: TestClient, auth_headers: dict, notified: list[str], kind: str
) -> None:
    path = "po/record" if kind == "po" else "gp/record-playoff"
    listing = "po/playoffs" if kind == "po" else "gp/playoffs"
    tid, _ = (_po if kind == "po" else _gp_playoff)(client, auth_headers)
    body: dict = {}
    for n in range(20):
        pending = client.get(f"/api/tournaments/{tid}/{listing}", headers=auth_headers).json()["pending"]
        if not pending:
            break
        body = {"match_id": pending[0]["id"], "score1": 6, "score2": 3, "submission_id": f"sub-final-{n:03}"}
        assert client.post(f"/api/tournaments/{tid}/{path}", json=body, headers=auth_headers).status_code == 200
    assert notified == ["notify_champion"]
    recorded = _snapshot(tid, body["match_id"])
    r = client.post(f"/api/tournaments/{tid}/{path}", json=body, headers=auth_headers)
    assert r.json()["replayed"] is True
    assert notified == ["notify_champion"]
    assert _snapshot(tid, body["match_id"]) == recorded


@pytest.mark.parametrize("name", ["gp-group", "mex", "mex-league-tennis"])
@pytest.mark.parametrize("mode", ["immediate", "required"])
def test_player_replay(client: TestClient, auth_headers: dict, notified: list[str], name: str, mode: str) -> None:
    tid, match, url, body = _case(client, auth_headers, name)
    _set_mode(client, tid, auth_headers, mode)
    player = _player(client, tid, auth_headers, match["team1_ids"][0])
    body["expected"] = _expected(match)
    assert client.post(url, json=body, headers=player).status_code == 200
    recorded = _snapshot(tid, match["id"])
    assert notified == (["notify_score_submitted"] if mode == "required" else [])

    again = client.post(url, json=body, headers=player)
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert _snapshot(tid, match["id"]) == recorded
    assert notified == (["notify_score_submitted"] if mode == "required" else [])


def test_player_replay_of_an_off_format_review(client: TestClient, auth_headers: dict) -> None:
    tid, match = _gp(client, auth_headers)
    player = _player(client, tid, auth_headers, match["team1_ids"][0])
    url = f"/api/tournaments/{tid}/gp/record-group-tennis"
    body = {"match_id": match["id"], "sets": _SETS, "submission_id": "sub-review-1"}
    assert client.post(url, json=body, headers=player).json() == {"ok": True, "review": True}
    again = client.post(url, json=body, headers=player)
    assert again.status_code == 200, again.text
    assert again.json() == {"ok": True, "replayed": True, "review": True}
    assert len(_match(tid, match["id"]).score_history) == 1


def test_replay_after_a_clear_leaves_the_match_cleared(client: TestClient, auth_headers: dict) -> None:
    tid, match, url, body = _case(client, auth_headers, "gp-group")
    assert client.post(url, json=body, headers=auth_headers).status_code == 200
    r = client.post(f"/api/tournaments/{tid}/matches/{match['id']}/clear", headers=auth_headers)
    assert r.status_code == 200, r.text
    again = client.post(url, json=body, headers=auth_headers)
    assert again.json()["replayed"] is True
    assert _match(tid, match["id"]).score is None


def test_same_id_from_another_actor_is_not_a_replay(client: TestClient, auth_headers: dict) -> None:
    tid, match, url, body = _case(client, auth_headers, "gp-group")
    first = _player(client, tid, auth_headers, match["team1_ids"][0])
    assert client.post(url, json=body, headers=first).status_code == 200
    other = _player(client, tid, auth_headers, match["team2_ids"][0])
    r = client.post(url, json=body, headers=other)
    assert r.status_code == 409
    assert r.json()["detail"] == "A score was already submitted for this match"


def test_token_of_another_tournament_is_not_a_replay(client: TestClient, auth_headers: dict) -> None:
    tid, match, url, body = _case(client, auth_headers, "gp-group")
    player_id = match["team1_ids"][0]
    assert client.post(url, json=body, headers=_player(client, tid, auth_headers, player_id)).status_code == 200
    from backend.auth.security import create_player_token

    foreign = {"Authorization": f"Bearer {create_player_token(player_id, 'another-tournament')}"}
    r = client.post(url, json=body, headers=foreign)
    assert r.status_code == 403
    assert client.post(url, json=body).status_code == 403


class TestExpectedState:
    def test_organizer_score_entered_before_a_player_score_is_refused(
        self, client: TestClient, auth_headers: dict
    ) -> None:
        tid, match, url, body = _case(client, auth_headers, "gp-group")
        stale = _expected(match)
        player = _player(client, tid, auth_headers, match["team1_ids"][0])
        r = client.post(url, json={"match_id": match["id"], "score1": 9, "score2": 1}, headers=player)
        assert r.status_code == 200
        recorded = _snapshot(tid, match["id"])

        r = client.post(url, json={**body, "expected": stale}, headers=auth_headers)
        assert r.status_code == 409
        assert r.json()["detail"] == MATCH_CHANGED
        assert _snapshot(tid, match["id"]) == recorded

        fresh = {**body, "expected": _current(tid, match["id"])}
        assert client.post(url, json=fresh, headers=auth_headers).status_code == 200
        assert tuple(_match(tid, match["id"]).score) == (6, 3)

    def test_stale_after_a_clear(self, client: TestClient, auth_headers: dict) -> None:
        tid, match, url, body = _case(client, auth_headers, "gp-group")
        assert client.post(url, json=body, headers=auth_headers).status_code == 200
        seen = _current(tid, match["id"])
        r = client.post(f"/api/tournaments/{tid}/matches/{match['id']}/clear", headers=auth_headers)
        assert r.status_code == 200, r.text
        late = {**body, "submission_id": "sub-00000002", "expected": seen}
        assert client.post(url, json=late, headers=auth_headers).status_code == 409
        assert _match(tid, match["id"]).score is None

    def test_stale_after_a_format_change(self, client: TestClient, auth_headers: dict) -> None:
        tid, match, url, body = _case(client, auth_headers, "gp-group")
        seen = _expected(match)
        r = client.patch(
            f"/api/tournaments/{tid}/matches/{match['id']}/format",
            json={"mode": "sets"},
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        assert client.post(url, json={**body, "expected": seen}, headers=auth_headers).status_code == 409
        assert _match(tid, match["id"]).score is None

    def test_swapped_teams_are_stale(self, client: TestClient, auth_headers: dict) -> None:
        tid, match, url, body = _case(client, auth_headers, "gp-group")
        swapped = _expected(match, team1_ids=match["team2_ids"], team2_ids=match["team1_ids"])
        r = client.post(url, json={**body, "expected": swapped}, headers=auth_headers)
        assert r.status_code == 409
        assert r.json()["detail"] == MATCH_CHANGED
        assert _match(tid, match["id"]).score is None

    def test_without_the_new_fields_the_organizer_still_overwrites(
        self, client: TestClient, auth_headers: dict
    ) -> None:
        tid, match, url, _ = _case(client, auth_headers, "gp-group")
        for score in ((6, 3), (1, 6)):
            r = client.post(
                url, json={"match_id": match["id"], "score1": score[0], "score2": score[1]}, headers=auth_headers
            )
            assert r.status_code == 200
        match_now = _match(tid, match["id"])
        assert tuple(match_now.score) == (1, 6)
        assert all("submission_id" not in entry for entry in match_now.score_history)


def test_replay_survives_a_pickle_round_trip(client: TestClient, auth_headers: dict) -> None:
    tid, match, url, body = _case(client, auth_headers, "mex")
    assert client.post(url, json=body, headers=auth_headers).status_code == 200
    _tournaments[tid]["tournament"] = pickle.loads(pickle.dumps(_tournaments[tid]["tournament"]))
    assert client.post(url, json=body, headers=auth_headers).json()["replayed"] is True
