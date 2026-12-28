"""Pozo in the connected features: notifications and emails, late and leaving players, history and the Hub."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from backend.api import db as db_mod
from backend.api import player_secret_store as store
from backend.api import push_events, routes_crud, routes_player_auth, routes_pozo, routes_registration
from backend.api import state as state_mod
from backend.api.elo_integration import elo_recalculate_tournament
from backend.auth.security import create_access_token, create_profile_token
from backend.models import Sport, TournamentType
from backend.tournaments.pozo import PozoTournament

# conftest stubs persistence and secrets; these features need the real ones.
_REAL_STORE = {
    name: getattr(store, name)
    for name in (
        "create_secrets_for_tournament",
        "delete_secrets_for_tournament",
        "get_secrets_for_tournament",
        "get_contacts_for_tournament",
        "lookup_by_passphrase",
    )
}
_REAL_SAVE = state_mod._save_tournament

Headers = dict[str, str]


@pytest.fixture(autouse=True)
def _real_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state_mod, "_save_tournament", _REAL_SAVE)
    for module in (store, state_mod, routes_pozo, routes_player_auth, routes_crud):
        for name, real in _REAL_STORE.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, real)


class Push(BaseModel):
    """One alert: who it went to and what each of them reads."""

    player_ids: set[str]
    texts: dict[str, str]


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> list[Push]:
    sent: list[Push] = []

    def capture(*, player_ids, body, body_for=None, **_) -> None:
        texts = {pid: body_for(pid) if body_for else body for pid in player_ids}
        sent.append(Push(player_ids=set(player_ids), texts=texts))

    monkeypatch.setattr(push_events, "send_push_to_players", capture)
    return sent


def _owner() -> Headers:
    return {"Authorization": f"Bearer {create_access_token('alice')}"}


def _create(client: TestClient, players: int = 12, **body) -> str:
    names = [f"P{n:02d}" for n in range(players)]
    request = {"name": "Friday", "player_names": names, "court_names": ["A", "B", "C"], "num_rounds": 4, **body}
    r = client.post("/api/tournaments/pozo", json=request, headers=_owner())
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _teams(client: TestClient, teams: int = 4) -> str:
    pairs = [[f"T{n}a", f"T{n}b"] for n in range(teams)]
    return _create(
        client,
        player_names=[name for pair in pairs for name in pair],
        court_names=["A", "B"],
        team_mode=True,
        teams=pairs,
        team_names=[f"Team {n}" for n in range(teams)],
    )


def _engine(tid: str) -> PozoTournament:
    return state_mod._tournaments[tid]["tournament"]


def _post(client: TestClient, tid: str, path: str, body: dict | None = None):
    return client.post(f"/api/tournaments/{tid}{path}", json=body, headers=_owner())


def _draw(client: TestClient, tid: str) -> None:
    r = _post(client, tid, "/pozo/next-round", {"expected_round": _engine(tid).current_round})
    assert r.status_code == 200, r.text


def _score_all(client: TestClient, tid: str) -> None:
    for match in _engine(tid).pending_matches():
        r = _post(client, tid, "/pozo/record", {"match_id": match.id, "score1": 4, "score2": 2})
        assert r.status_code == 200, r.text


def _play(client: TestClient, tid: str, rounds: int = 1) -> None:
    for _ in range(rounds):
        _draw(client, tid)
        _score_all(client, tid)


def _final(tid: str) -> list[str]:
    """The players of court 1, who play the final."""
    return [pid for team in _engine(tid).playoff_teams(1) for pid in team]


def _secrets(tid: str) -> dict[str, dict]:
    return _REAL_STORE["get_secrets_for_tournament"](tid)


def _partner(tid: str, pid: str, number: int) -> str | None:
    """Read from the matches themselves, not from the engine's round summary."""
    for match in _engine(tid).rounds[number - 1]:
        for team in (match.team1, match.team2):
            ids = [p.id for p in team]
            if pid in ids:
                return next((other for other in ids if other != pid), None)
    return None


def _last_partner(tid: str, pid: str, before: int) -> str | None:
    return next((p for n in range(before - 1, 0, -1) if (p := _partner(tid, pid, n))), None)


def _set_lang(tid: str, pid: str, lang: str) -> None:
    assert store.update_lang(tid, pid, lang)


# ── Notifications ────────────────────────────────────────────────────────────


class TestRoundPush:
    def test_every_player_gets_one_alert_and_the_resting_one_is_told_the_court(
        self, client: TestClient, pushes: list[Push]
    ) -> None:
        tid = _create(client, players=13)
        _draw(client, tid)
        (push,) = pushes
        t = _engine(tid)
        (resting,) = t.resting()
        assert push.player_ids == {p.id for p in t.players}
        assert push.texts[resting.id] == "Round 1: You rest this round. You return on court C"
        match = t.rounds[0][0]
        one, partner = match.team1
        rivals = ", ".join(p.name for p in match.team2)
        assert push.texts[one.id] == f"Round 1: With {partner.name} vs {rivals}, court A"

    @pytest.mark.parametrize(("players", "every"), [(12, 1), (13, 0), (13, 2), (14, 0)])
    def test_new_partner_is_said_exactly_when_the_partner_changed(
        self, client: TestClient, pushes: list[Push], players: int, every: int
    ) -> None:
        """Also between shuffles, when a rest breaks a pair."""
        tid = _create(client, players=players, shuffle_every=every, num_rounds=6)
        seen = 0
        for number in range(1, 7):
            pushes.clear()
            _play(client, tid)
            (push,) = pushes
            for pid, text in push.texts.items():
                partner = _partner(tid, pid, number)
                before = _last_partner(tid, pid, number)
                changed = bool(partner and before and partner != before)
                assert ("(new partner)" in text) == changed, (number, text)
                seen += changed
        assert seen or (players, every) == (14, 0)

    @pytest.mark.parametrize(
        ("lang", "rest", "new"),
        [
            ("es", "Ronda 2: Descansas esta ronda. Vuelves en pista C", "(nueva pareja)"),
            ("ru", "Раунд 2: В этом раунде вы отдыхаете. Вы вернётесь на корт C", "Новый партнёр:"),
        ],
    )
    def test_languages(self, client: TestClient, pushes: list[Push], lang: str, rest: str, new: str) -> None:
        tid = _create(client, players=13)
        for pid in _secrets(tid):
            _set_lang(tid, pid, lang)
        _play(client, tid)
        pushes.clear()
        _draw(client, tid)
        (push,) = pushes
        (resting,) = _engine(tid).resting()
        assert push.texts[resting.id] == rest
        assert any(new in text for text in push.texts.values())

    def test_fixed_teams_reach_each_member_with_their_partner(self, client: TestClient, pushes: list[Push]) -> None:
        tid = _teams(client, teams=5)
        _draw(client, tid)
        (push,) = pushes
        secrets = _secrets(tid)
        assert push.player_ids == set(secrets)
        by_name = {info["name"]: pid for pid, info in secrets.items()}
        (resting,) = _engine(tid).resting()
        for name in _engine(tid).team_member_names[resting.id]:
            assert "You rest this round" in push.texts[by_name[name]]
        playing = _engine(tid).rounds[0][0].team1[0]
        first, second = _engine(tid).team_member_names[playing.id]
        assert f"With {second} vs " in push.texts[by_name[first]]

    def test_a_hidden_schedule_sends_nothing(self, client: TestClient, pushes: list[Push]) -> None:
        tid = _create(client, players=13)
        r = client.patch(f"/api/tournaments/{tid}/tv-settings", json={"hide_schedule": True}, headers=_owner())
        assert r.status_code == 200
        _draw(client, tid)
        assert pushes == []


# ── Emails by button ─────────────────────────────────────────────────────────


class Sent(BaseModel):
    subject: str
    html: str
    push: str


@pytest.fixture
def mail(monkeypatch: pytest.MonkeyPatch) -> dict[str, Sent]:
    """What the organizer's send buttons would deliver, per player id."""
    sent: dict[str, Sent] = {}

    async def deliver(self, pid, email, *, render_email, push_body, tag, subject=None) -> None:
        title, html = render_email()
        sent[pid] = Sent(subject=title, html=html, push=push_body())

    monkeypatch.setattr(routes_crud.PlayerDelivery, "deliver", deliver)
    monkeypatch.setattr(routes_crud, "any_channel_configured", lambda: True)
    monkeypatch.setattr(routes_crud, "ensure_can_send", lambda method: None)
    return sent


class TestButtons:
    def test_next_round_names_the_stage_and_tells_the_resting(self, client: TestClient, mail: dict[str, Sent]) -> None:
        tid = _create(client, players=13)
        _draw(client, tid)
        assert _post(client, tid, "/send-next-round-emails").status_code == 200
        (resting,) = _engine(tid).resting()
        assert set(mail) == {p.id for p in _engine(tid).players}
        assert "You rest this round" in mail[resting.id].push
        assert "You rest this round" in mail[resting.id].html
        other = next(sent for pid, sent in mail.items() if pid != resting.id)
        assert other.subject.startswith("Pozo: ")
        assert "Mexicano" not in other.html

    def test_results_give_place_and_won_lost_to_every_team_member(
        self, client: TestClient, mail: dict[str, Sent]
    ) -> None:
        tid = _teams(client)
        _play(client, tid, rounds=2)
        assert _post(client, tid, "/send-results-emails").status_code == 200
        secrets = _secrets(tid)
        assert set(mail) == set(secrets)
        t = _engine(tid)
        for row in t.leaderboard():
            for member in t.team_roster[row["player_id"]]:
                assert f"you finished {row['rank']} of 4" in mail[member].push
                assert f"{row['wins']}\u2013{row['losses']}</td>" in mail[member].html
        assert ">W\u2013L</th>" in next(iter(mail.values())).html

    def test_after_the_final_its_winners_are_first_everywhere(self, client: TestClient, mail: dict[str, Sent]) -> None:
        """The pair that was lower on the ladder wins the final: they are champions, not second."""
        tid = _create(client)
        _play(client, tid, 2)
        _post(client, tid, "/pozo/end")
        _post(client, tid, "/pozo/start-playoffs", {"advancing_player_ids": _final(tid)})
        t = _engine(tid)
        ladder = {row["player_id"]: row["rank"] for row in t.leaderboard()}
        (final,) = t.pending_playoff_matches()
        sides = [[p.id for p in team] for team in (final.team1, final.team2)]
        winners, losers = sorted(sides, key=lambda side: -ladder[side[0]])
        assert ladder[winners[0]] > ladder[losers[0]]
        hubs = {pid: _link(tid, pid, pid) for pid in (winners[0], losers[0])}
        score = (6, 3) if winners == sides[0] else (3, 6)
        r = _post(client, tid, "/pozo/record-playoff", {"match_id": final.id, "score1": score[0], "score2": score[1]})
        assert r.status_code == 200, r.text

        assert _post(client, tid, "/send-results-emails").status_code == 200
        for place, side in ((1, winners), (2, losers)):
            for pid in side:  # partners share the place
                assert f"you finished {place} of 12" in mail[pid].push
        others = [pid for pid in mail if pid not in winners + losers]
        assert len(others) == 8
        assert not any(f"you finished {place} of" in mail[pid].push for pid in others for place in (1, 2))
        for pid, place in ((winners[0], 1), (losers[0], 2)):
            assert _history_row(tid, pid)["rank"] == place
            entries = client.get("/api/player-profile/space", headers=hubs[pid]).json()["entries"]
            assert [e["rank"] for e in entries if e["entity_id"] == tid] == [place]

    @pytest.mark.parametrize("lower_wins", [False, True])
    def test_places_with_a_third_place_match(self, client: TestClient, mail: dict[str, Sent], lower_wins: bool) -> None:
        """The loser of the final is second, above the winner of the 3rd-place match."""
        tid = _create(client)
        _play(client, tid, 2)
        _post(client, tid, "/pozo/end")
        entries = _engine(tid).playoff_teams(2)
        ids = [pid for team in entries for pid in team]
        _post(client, tid, "/pozo/start-playoffs", {"advancing_player_ids": ids, "third_place": True})
        seeds = {frozenset(team): n for n, team in enumerate(entries)}
        hubs = {pid: _link(tid, pid, pid) for pid in ids}
        results: dict[str, tuple[list[str], list[str]]] = {}
        while _engine(tid).pending_playoff_matches():
            match = _engine(tid).pending_playoff_matches()[0]
            sides = [[p.id for p in team] for team in (match.team1, match.team2)]
            lower, better = sorted(sides, key=lambda side: -seeds[frozenset(side)])
            winner, loser = (lower, better) if lower_wins else (better, lower)
            a, b = (6, 3) if winner == sides[0] else (3, 6)
            r = _post(client, tid, "/pozo/record-playoff", {"match_id": match.id, "score1": a, "score2": b})
            assert r.status_code == 200, r.text
            results[match.round_label] = (winner, loser)

        assert _post(client, tid, "/send-results-emails").status_code == 200
        for place, side in enumerate((*results["Final"], *results["3rd Place"]), start=1):
            for pid in side:
                assert f"you finished {place} of 12" in mail[pid].push
                assert _history_row(tid, pid)["rank"] == place
                entries_ = client.get("/api/player-profile/space", headers=hubs[pid]).json()["entries"]
                assert [e["rank"] for e in entries_ if e["entity_id"] == tid] == [place]

    @pytest.mark.parametrize(
        "options", [{"double_elimination": True}, {"espejo": True}, {"espejo_split": True}, {"num_winners": 2}]
    )
    def test_other_bracket_kinds_are_refused(self, client: TestClient, options: dict) -> None:
        tid = _create(client)
        _play(client, tid, 2)
        _post(client, tid, "/pozo/end")
        ids = [pid for team in _engine(tid).playoff_teams(2) for pid in team]
        if "espejo_split" in options:
            options = {**options, "oro_player_ids": ids[:4], "plata_player_ids": ids[4:]}
        else:
            options = {**options, "advancing_player_ids": ids}
        r = _post(client, tid, "/pozo/start-playoffs", options)
        assert r.status_code == 400, r.text
        assert _engine(tid).playoff_bracket is None

    def test_no_results_before_a_round(self, client: TestClient, mail: dict[str, Sent]) -> None:
        tid = _create(client)
        assert _post(client, tid, "/send-results-emails").status_code == 400
        assert mail == {}


# ── Late and leaving players ─────────────────────────────────────────────────


def _login(client: TestClient, tid: str, passphrase: str):
    return client.post(f"/api/tournaments/{tid}/player-auth", json={"passphrase": passphrase})


def _remove(client: TestClient, tid: str, pid: str):
    return client.delete(f"/api/tournaments/{tid}/players/{pid}", headers=_owner())


def _elo_row(tid: str, pid: str) -> sqlite3.Row | None:
    with db_mod.get_db() as conn:
        return conn.execute(
            "SELECT elo_after FROM player_elo WHERE tournament_id = ? AND player_id = ?", (tid, pid)
        ).fetchone()


class TestLateAndLeaving:
    def test_a_late_player_rests_then_starts_on_the_bottom_court(self, client: TestClient) -> None:
        tid = _create(client)
        _draw(client, tid)
        r = _post(client, tid, "/players", {"name": "Late"})
        assert r.status_code == 200, r.text
        pid = r.json()["player_id"]
        assert _login(client, tid, r.json()["passphrase"]).status_code == 200
        assert _elo_row(tid, pid) is not None
        status = client.get(f"/api/tournaments/{tid}/pozo/status").json()
        assert pid in status["resting"]
        _score_all(client, tid)
        _draw(client, tid)
        assert any(p.id == pid for p in _engine(tid).rounds[1][-1].team1 + _engine(tid).rounds[1][-1].team2)

    def test_a_past_participant_brings_their_rating(self, client: TestClient) -> None:
        earlier = _create(client)
        _play(client, earlier, rounds=2)
        t = _engine(earlier)
        best = max(t.players, key=lambda p: _elo_row(earlier, p.id)["elo_after"])
        rating = _elo_row(earlier, best.id)["elo_after"]
        assert rating > 1000
        tid = _create(client, name="Next")
        r = _post(client, tid, "/players", {"name": "Back", "past_player_id": best.id})
        assert r.status_code == 200, r.text
        assert _elo_row(tid, r.json()["player_id"])["elo_after"] == pytest.approx(rating)

    def test_a_player_with_an_open_match_stays(self, client: TestClient) -> None:
        tid = _create(client)
        _draw(client, tid)
        pid = _engine(tid).rounds[0][0].team1[0].id
        r = _remove(client, tid, pid)
        assert r.status_code == 409
        assert pid in {p.id for p in _engine(tid).players}
        assert pid in _secrets(tid)

    def test_a_leaver_keeps_the_results_and_loses_the_login(self, client: TestClient) -> None:
        tid = _create(client)
        _play(client, tid)
        pid = _engine(tid).rounds[0][0].team1[0].id
        passphrase = _secrets(tid)[pid]["passphrase"]
        assert _remove(client, tid, pid).status_code == 200
        assert _login(client, tid, passphrase).status_code == 401
        status = client.get(f"/api/tournaments/{tid}/pozo/status").json()
        row = next(r for r in status["leaderboard"] if r["player_id"] == pid)
        assert (row["removed"], row["rank"], row["wins"]) == (True, None, 1)
        _draw(client, tid)
        assert pid not in {p.id for m in _engine(tid).rounds[1] for p in m.team1 + m.team2}

    def test_unknown_player(self, client: TestClient) -> None:
        assert _remove(client, _create(client), "nobody").status_code == 404

    @pytest.mark.parametrize("stage", ["playoffs", "finished"])
    def test_no_changes_after_the_rounds(self, client: TestClient, stage: str) -> None:
        tid = _create(client)
        _play(client, tid)
        _post(client, tid, "/pozo/end")
        if stage == "finished":
            assert _post(client, tid, "/pozo/finish").status_code == 200
        else:
            r = _post(client, tid, "/pozo/start-playoffs", {"advancing_player_ids": _final(tid)})
            assert r.status_code == 200, r.text
        pid = _engine(tid).players[0].id
        assert _post(client, tid, "/players", {"name": "Late"}).status_code == 409
        assert _remove(client, tid, pid).status_code == 409
        assert "Late" not in {p.name for p in _engine(tid).players}

    @pytest.mark.parametrize("username", [None, "bob"])
    def test_only_an_editor(self, client: TestClient, username: str | None) -> None:
        tid = _create(client)
        headers = {"Authorization": f"Bearer {create_access_token(username)}"} if username else {}
        url = f"/api/tournaments/{tid}/players"
        assert client.post(url, json={"name": "Late"}, headers=headers).status_code in (401, 403)
        pid = _engine(tid).players[0].id
        assert client.delete(f"{url}/{pid}", headers=headers).status_code in (401, 403)

    def test_a_late_team_gets_two_logins_and_ratings(self, client: TestClient) -> None:
        tid = _teams(client)
        _play(client, tid)
        r = _post(client, tid, "/players", {"name": "Late pair", "member_names": ["Ana", "Bea"]})
        assert r.status_code == 200, r.text
        members = r.json()["members"]
        assert [m["player_name"] for m in members] == ["Ana", "Bea"]
        for member in members:
            assert _login(client, tid, member["passphrase"]).json()["player_id"] == member["player_id"]
            assert _elo_row(tid, member["player_id"]) is not None
        team_id = r.json()["player_id"]
        assert _engine(tid).team_roster[team_id] == [m["player_id"] for m in members]
        assert _elo_row(tid, team_id) is None  # people are rated, not the team
        assert [p.id for p in _engine(tid).resting()] == [team_id]

    @pytest.mark.parametrize(
        ("body", "code"),
        [
            ({"name": "Solo"}, 422),
            ({"name": "One", "member_names": ["Ana"]}, 422),
            ({"name": "Team 0", "member_names": ["Ana", "Bea"]}, 409),
            ({"name": "New", "member_names": ["T0a", "Bea"]}, 409),
            ({"name": "New", "member_names": ["Ana", "Ana"]}, 409),
        ],
    )
    def test_a_refused_late_team_changes_nothing(self, client: TestClient, body: dict, code: int) -> None:
        tid = _teams(client)
        before = (len(_engine(tid).players), set(_secrets(tid)))
        assert _post(client, tid, "/players", body).status_code == code
        assert (len(_engine(tid).players), set(_secrets(tid))) == before

    def test_individual_events_take_no_team(self, client: TestClient) -> None:
        tid = _create(client)
        assert _post(client, tid, "/players", {"name": "X", "member_names": ["Ana", "Bea"]}).status_code == 422

    def test_a_team_leaves_as_a_whole(self, client: TestClient) -> None:
        tid = _teams(client, teams=5)
        _play(client, tid)
        t = _engine(tid)
        team_id = t.players[0].id
        members = t.team_roster[team_id]
        assert _remove(client, tid, members[0]).status_code == 409
        assert _remove(client, tid, team_id).status_code == 200
        assert not set(members) & set(_secrets(tid))
        assert team_id not in {p.id for p in t.players}


# ── History and the Hub ──────────────────────────────────────────────────────


def _link(tid: str, pid: str, profile_id: str = "hub") -> Headers:
    with db_mod.get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO player_profiles (id, passphrase, name, created_at) VALUES (?, ?, 'Hub', '')",
            (profile_id, f"pp-{profile_id}"),
        )
        conn.execute(
            "UPDATE player_secrets SET profile_id = ? WHERE tournament_id = ? AND player_id = ?",
            (profile_id, tid, pid),
        )
    store.invalidate_secrets_cache(tid)
    return {"Authorization": f"Bearer {create_profile_token(profile_id)}"}


def _history_row(tid: str, pid: str) -> sqlite3.Row:
    with db_mod.get_db() as conn:
        return conn.execute("SELECT * FROM player_history WHERE entity_id = ? AND player_id = ?", (tid, pid)).fetchone()


def _path(client: TestClient, tid: str, pid: str, hub: Headers) -> list[dict]:
    r = client.get(f"/api/player-profile/tournament-path/{tid}/{pid}", headers=hub)
    assert r.status_code == 200, r.text
    return r.json()["rounds"]


class TestHistory:
    def test_no_place_before_the_first_complete_round(self, client: TestClient) -> None:
        tid = _create(client)
        _draw(client, tid)
        match = _engine(tid).rounds[0][0]
        pid = match.team1[0].id
        _link(tid, pid)
        _post(client, tid, "/pozo/record", {"match_id": match.id, "score1": 4, "score2": 2})
        row = _history_row(tid, pid)
        assert (row["rank"], row["wins"]) == (None, 1)

    def test_the_finished_row_has_the_court_place_and_the_games(self, client: TestClient) -> None:
        tid = _create(client)
        _play(client, tid)
        _draw(client, tid)
        match = _engine(tid).rounds[1][0]
        pid = match.team1[0].id
        _link(tid, pid)
        _post(client, tid, f"/pozo/matches/{match.id}/walkover", {"winner": 1})
        _score_all(client, tid)
        assert _post(client, tid, "/pozo/finish").status_code == 200
        board = next(r for r in _engine(tid).leaderboard() if r["player_id"] == pid)
        row = _history_row(tid, pid)
        assert (row["rank"], row["total_players"]) == (board["rank"], 12)
        assert (row["wins"], row["losses"]) == (board["wins"], board["losses"])
        # The walkover counts as a win and adds no games.
        first = _engine(tid).path(pid)[0]
        assert row["points_for"] == first.score[0]

    def test_play_off_stage(self, client: TestClient) -> None:
        tid = _create(client)
        _play(client, tid)
        _post(client, tid, "/pozo/end")
        _post(client, tid, "/pozo/start-playoffs", {"advancing_player_ids": _final(tid)})
        (final,) = _engine(tid).pending_playoff_matches()
        pid = final.team1[0].id
        hub = _link(tid, pid)
        r = _post(client, tid, "/pozo/record-playoff", {"match_id": final.id, "score1": 6, "score2": 3})
        assert r.status_code == 200, r.text
        assert _history_row(tid, pid)["playoff_stage"] == "Champion"
        rounds = _path(client, tid, pid, hub)
        assert [r["round_number"] for r in rounds] == [1, 2]
        assert (rounds[1]["stage"], rounds[1]["score"]) == ("playoff", "6-3")

    def test_a_team_member_has_the_team_place(self, client: TestClient) -> None:
        tid = _teams(client)
        _draw(client, tid)
        team = _engine(tid).rounds[0][0].team1[0]
        first, second = _engine(tid).team_roster[team.id]
        hub = _link(tid, first)
        _score_all(client, tid)
        (row,) = _path(client, tid, first, hub)
        assert row["partners"] == [_engine(tid).team_member_names[team.id][1]]
        assert len(row["opponents"]) == 2
        assert _post(client, tid, "/pozo/finish").status_code == 200
        assert _history_row(tid, first)["rank"] == _history_row(tid, second)["rank"] == 1

    def test_the_path_shows_courts_and_rests(self, client: TestClient) -> None:
        tid = _create(client, players=13)
        _draw(client, tid)
        (resting,) = _engine(tid).resting()
        hub = _link(tid, resting.id)
        _score_all(client, tid)
        _play(client, tid)
        rows = _path(client, tid, resting.id, hub)
        assert (rows[0]["rested"], rows[0]["court_position"], rows[0]["played"]) == (True, None, False)
        assert (rows[1]["rested"], rows[1]["court_position"], rows[1]["played"]) == (False, 3, True)
        step = _engine(tid).path(resting.id)[1]
        assert rows[1]["score"] == f"{step.score[0]}-{step.score[1]}"
        assert rows[1]["cumulative_points"] == step.score[0]
        board = next(r for r in _engine(tid).leaderboard() if r["player_id"] == resting.id)
        assert rows[1]["rank"] == board["rank"]

    @pytest.mark.parametrize("hidden", [False, True])
    def test_a_hidden_schedule_gives_no_row_for_a_round_to_play(self, client: TestClient, hidden: bool) -> None:
        tid = _create(client)
        _play(client, tid)
        _draw(client, tid)
        pid = _engine(tid).rounds[1][0].team1[0].id
        hub = _link(tid, pid)
        client.patch(f"/api/tournaments/{tid}/tv-settings", json={"hide_schedule": hidden}, headers=_owner())
        rows = _path(client, tid, pid, hub)
        assert [r["round_number"] for r in rows] == ([1] if hidden else [1, 2])
        if not hidden:
            assert (rows[1]["played"], rows[1]["partners"], rows[1]["rank"]) == (False, [], None)

    def test_the_card_of_a_private_event_lists_played_rounds_only(self, client: TestClient) -> None:
        tid = _create(client, public=False)
        _play(client, tid)
        _draw(client, tid)
        client.patch(f"/api/tournaments/{tid}/tv-settings", json={"hide_schedule": True}, headers=_owner())
        pid = _engine(tid).rounds[1][0].team1[0].id
        card = client.get(f"/api/tournaments/{tid}/players/{pid}/public-card").json()
        assert [(m["stage"], m["round_number"]) for m in card["recent_matches"]] == [("rounds", 1)]


# ── Not yet supported ────────────────────────────────────────────────────────


def _lobby(client: TestClient, names: list[str], **body) -> tuple[str, dict[str, dict]]:
    """A lobby with *names* signed up, and what each of them got at sign-up."""
    r = client.post("/api/registrations", json={"name": "Lobby", **body}, headers=_owner())
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    entries = {}
    for name in names:
        email = f"{name.lower()}@example.com"
        r = client.post(f"/api/registrations/{rid}/register", json={"player_name": name, "email": email})
        assert r.status_code == 200, r.text
        entries[name] = r.json()
    return rid, entries


def _convert(client: TestClient, rid: str, **body):
    request = {"tournament_type": TournamentType.POZO, "court_names": ["A", "B"], **body}
    return client.post(f"/api/registrations/{rid}/convert", json=request, headers=_owner())


_SIGNED_UP = [f"L{n:02d}" for n in range(10)]


class TestLobbyConversion:
    def test_individuals_keep_their_logins_and_get_the_pozo_settings(self, client: TestClient) -> None:
        rid, entries = _lobby(client, _SIGNED_UP)
        with db_mod.get_db() as conn:
            conn.execute("INSERT INTO player_profiles (id, passphrase, name, created_at) VALUES ('hub', 'pp', 'H', '')")
            conn.execute("UPDATE registrants SET profile_id = 'hub' WHERE player_name = 'L00'")
        r = _convert(client, rid, num_rounds=5, shuffle_every=3, unit="points", time_limit_minutes=90,
                     round_timer_minutes=12)  # fmt: skip
        assert r.status_code == 200, r.text
        assert r.json()["all_assigned"]
        tid = r.json()["tournament_id"]
        t = _engine(tid)
        assert (t.num_rounds, t.shuffle_every, t.unit, t.time_limit_minutes) == (5, 3, "points", 90)
        assert (t.current_round, t.team_mode, t.team_roster) == (0, False, {})
        # Ten players on two courts: nobody is left out, two rest each round.
        assert sorted(p.name for p in t.players) == _SIGNED_UP
        secrets = _secrets(tid)
        for name, entry in entries.items():
            secret = secrets[entry["player_id"]]
            assert (secret["name"], secret["passphrase"], secret["token"]) == (
                name,
                entry["passphrase"],
                entry["token"],
            )
            assert secret["email"] == f"{name.lower()}@example.com"
        assert secrets[entries["L00"]["player_id"]]["profile_id"] == "hub"
        email = client.get(f"/api/tournaments/{tid}/email-settings", headers=_owner()).json()
        assert email["methods"]["match_ready"] == "push"
        _draw(client, tid)
        assert len(t.resting()) == 2
        timer = client.get(f"/api/tournaments/{tid}/round-timer").json()
        assert (timer["state"], timer["minutes"]) == ("ready", 12)

    def test_starting_pairs_and_strengths_of_a_lobby(self, client: TestClient) -> None:
        rid, _ = _lobby(client, _SIGNED_UP)
        pair = ["L03", "L08"]
        r = _convert(client, rid, first_round="rating", starting_pairs=[pair],
                     player_strengths=dict.fromkeys(pair, 1700))  # fmt: skip
        assert r.status_code == 200, r.text
        tid = r.json()["tournament_id"]
        _draw(client, tid)
        assert {p.name for p in _engine(tid).current_round_matches()[0].team1} == set(pair)

    def test_reminders_switched_off_in_the_lobby_stay_off(self, client: TestClient) -> None:
        rid, _ = _lobby(client, _SIGNED_UP)
        r = client.patch(f"/api/registrations/{rid}/email-settings", json={"event_reminder": False}, headers=_owner())
        assert r.status_code == 200, r.text
        tid = _convert(client, rid).json()["tournament_id"]
        methods = client.get(f"/api/tournaments/{tid}/email-settings", headers=_owner()).json()["methods"]
        assert (methods["event_reminder"], methods["match_ready"]) == ("off", "push")
        _draw(client, tid)
        assert client.get(f"/api/tournaments/{tid}/round-timer").json()["state"] == "off"

    def test_fixed_teams_have_one_login_per_member(self, client: TestClient) -> None:
        names = _SIGNED_UP[:8]
        rid, entries = _lobby(client, names)
        teams = [names[i : i + 2] for i in range(0, 8, 2)]
        r = _convert(client, rid, player_names=names, team_mode=True, teams=teams, team_names=["Lobos"])
        assert r.status_code == 200, r.text
        tid = r.json()["tournament_id"]
        t = _engine(tid)
        assert [p.name for p in t.players] == ["Lobos", "L02 & L03", "L04 & L05", "L06 & L07"]
        assert t.shuffle_every == 0
        for team, members in zip(t.players, teams):
            assert t.team_roster[team.id] == [entries[n]["player_id"] for n in members]
            assert t.team_member_names[team.id] == members
        assert set(_secrets(tid)) == {entry["player_id"] for entry in entries.values()}
        assert _login(client, tid, entries["L01"]["passphrase"]).status_code == 200

    @pytest.mark.parametrize(
        ("players", "body", "message"),
        [
            (10, {"court_names": ["A"]}, "A Pozo needs at least 2 courts."),
            (7, {}, "A Pozo needs at least 8 players."),
            (
                6,
                {"team_mode": True, "teams": [_SIGNED_UP[i : i + 2] for i in (0, 2, 4)]},
                "A Pozo needs at least 4 teams or singles players.",
            ),
            (10, {"num_rounds": 101}, "Rounds must be between 0 and 100"),
        ],
    )
    def test_a_refused_conversion_writes_nothing(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch, players: int, body: dict, message: str
    ) -> None:
        rid, _ = _lobby(client, _SIGNED_UP[:players])

        async def allocate() -> str:
            raise AssertionError("no id may be allocated")

        monkeypatch.setattr(routes_registration, "allocate_tournament_id", allocate)
        r = _convert(client, rid, **body)
        assert (r.status_code, r.json()["detail"]) == (400, message)
        assert state_mod._tournaments == {}
        lobby = client.get(f"/api/registrations/{rid}", headers=_owner()).json()
        assert lobby["open"] and not lobby["converted_to_tids"]


class TestRepeat:
    def test_the_settings_as_they_are_now(self, client: TestClient) -> None:
        tid = _create(client, court_names=["Top", "Middle", "Low"], unit="points", round_timer_minutes=9)
        _play(client, tid)
        r = client.patch(
            f"/api/tournaments/{tid}/pozo/settings",
            json={"shuffle_every": 4, "num_rounds": 0, "time_limit_minutes": 120},
            headers=_owner(),
        )
        assert r.status_code == 200, r.text
        # The courts change order while the event runs.
        r = client.patch(
            f"/api/tournaments/{tid}/pozo/courts", json={"court_names": ["Low", "Top", "Middle"]}, headers=_owner()
        )
        assert r.status_code == 200, r.text
        s = client.get(f"/api/tournaments/{tid}/repeat-settings", headers=_owner()).json()
        assert s["court_names"] == ["Low", "Top", "Middle"]
        assert (s["num_rounds"], s["shuffle_every"], s["time_limit_minutes"]) == (0, 4, 120)
        assert (s["unit"], s["round_timer_minutes"], s["team_mode"], s["assign_courts"]) == ("points", 9, False, True)
        assert "P00" not in str(s)

    def test_fixed_teams_without_a_timer(self, client: TestClient) -> None:
        tid = _teams(client)
        s = client.get(f"/api/tournaments/{tid}/repeat-settings", headers=_owner()).json()
        assert (s["team_mode"], s["shuffle_every"], s["round_timer_minutes"]) == (True, 0, None)


# ── Tennis ───────────────────────────────────────────────────────────────────


def _tennis_teams(client: TestClient) -> str:
    pairs = [[f"T{n}a", f"T{n}b"] for n in range(4)]
    return _create(
        client,
        sport=Sport.TENNIS,
        player_names=[name for pair in pairs for name in pair],
        court_names=["A", "B"],
        team_mode=True,
        teams=pairs,
    )


def _rating_rows(tid: str) -> list[dict]:
    with db_mod.get_db() as conn:
        rows = conn.execute(
            "SELECT match_id, player_id, elo_before, elo_after FROM player_elo_log"
            " WHERE tournament_id = ? AND is_manual = 0 ORDER BY match_id, player_id",
            (tid,),
        ).fetchall()
    return [dict(row) for row in rows]


class TestTennis:
    @pytest.mark.parametrize(
        ("entry", "team_mode", "has_team_roster"),
        [("singles", True, False), ("changing partners", False, False), ("fixed teams", True, True)],
    )
    def test_a_repeat_can_tell_the_three_entries_apart(
        self, client: TestClient, entry: str, team_mode: bool, has_team_roster: bool
    ) -> None:
        if entry == "fixed teams":
            tid = _tennis_teams(client)
        else:
            tid = _create(client, sport=Sport.TENNIS, team_mode=team_mode, court_names=["A", "B"])
        s = client.get(f"/api/tournaments/{tid}/repeat-settings", headers=_owner()).json()
        assert (s["sport"], s["team_mode"], s["has_team_roster"]) == ("tennis", team_mode, has_team_roster)
        assert not any(p.name in str(s) for p in _engine(tid).players)
        assert "T0a" not in str(s)

    def test_a_lobby_becomes_doubles_with_changing_partners(self, client: TestClient) -> None:
        rid, _ = _lobby(client, _SIGNED_UP, sport=Sport.TENNIS)
        r = _convert(client, rid, sport=Sport.TENNIS, shuffle_every=3)
        assert r.status_code == 200, r.text
        t = _engine(r.json()["tournament_id"])
        assert (t.team_mode, t.shuffle_every, t.team_roster) == (False, 3, {})
        _draw(client, r.json()["tournament_id"])
        assert [(len(m.team1), len(m.team2)) for m in t.rounds[0]] == [(2, 2), (2, 2)]

    def test_a_lobby_becomes_doubles_with_fixed_teams(self, client: TestClient) -> None:
        names = _SIGNED_UP[:8]
        rid, entries = _lobby(client, names, sport=Sport.TENNIS)
        teams = [names[i : i + 2] for i in range(0, 8, 2)]
        r = _convert(client, rid, sport=Sport.TENNIS, player_names=names, team_mode=True, teams=teams)
        assert r.status_code == 200, r.text
        tid = r.json()["tournament_id"]
        t = _engine(tid)
        assert [t.team_member_names[team.id] for team in t.players] == teams
        assert sorted(pid for ids in t.team_roster.values() for pid in ids) == sorted(
            entry["player_id"] for entry in entries.values()
        )
        assert set(_secrets(tid)) == {entry["player_id"] for entry in entries.values()}

    def test_fixed_teams_are_rated_and_shown_as_people(self, client: TestClient) -> None:
        tid = _tennis_teams(client)
        _draw(client, tid)
        t = _engine(tid)
        match = t.rounds[0][0]
        teams = [match.team1[0].id, match.team2[0].id]
        members = [pid for team in teams for pid in t.team_roster[team]]
        hubs = {pid: _link(tid, pid, f"hub-{pid}") for pid in members}
        r = _post(client, tid, "/pozo/record", {"match_id": match.id, "score1": 4, "score2": 2})
        assert r.status_code == 200, r.text

        live = _rating_rows(tid)
        assert sorted(row["player_id"] for row in live) == sorted(members)
        assert all(row["elo_after"] != row["elo_before"] for row in live)
        for team in teams:
            names = t.team_member_names[team]
            for place, pid in enumerate(t.team_roster[team]):
                (row,) = _path(client, tid, pid, hubs[pid])
                assert row["partners"] == [names[1 - place]]
        elo_recalculate_tournament(tid)
        assert _rating_rows(tid) == live


class TestPlayoffPush:
    def test_the_final_is_announced_when_the_second_semi_final_ends(
        self, client: TestClient, pushes: list[Push]
    ) -> None:
        tid = _create(client)
        _play(client, tid, 2)
        _post(client, tid, "/pozo/end")
        ids = [pid for team in _engine(tid).playoff_teams(2) for pid in team]
        _post(client, tid, "/pozo/start-playoffs", {"advancing_player_ids": ids, "third_place": True})
        first, second = _engine(tid).pending_playoff_matches()
        pushes.clear()
        _post(client, tid, "/pozo/record-playoff", {"match_id": first.id, "score1": 6, "score2": 3})
        assert pushes == []  # Nothing is ready yet.
        _post(client, tid, "/pozo/record-playoff", {"match_id": second.id, "score1": 6, "score2": 3})
        (push,) = pushes
        assert push.player_ids == set(ids)
        winners = {p.id for match in (first, second) for p in match.team1}
        for pid, text in push.texts.items():
            assert text.startswith("Final: " if pid in winners else "3rd Place: ")
            assert text.endswith(", court A" if pid in winners else ", court B")  # The final is on top.
        # A correction that keeps the winner is no news.
        pushes.clear()
        _post(client, tid, "/pozo/record-playoff", {"match_id": second.id, "score1": 6, "score2": 4})
        assert pushes == []

    def test_the_status_lists_the_result_of_a_finished_event(self, client: TestClient) -> None:
        tid = _create(client)
        _play(client, tid, 2)
        assert client.get(f"/api/tournaments/{tid}/pozo/status").json()["final_places"] == []
        _post(client, tid, "/pozo/finish")
        lines = client.get(f"/api/tournaments/{tid}/pozo/status").json()["final_places"]
        assert lines[0]["place"] == 1
        assert len(lines[0]["names"]) == 2
