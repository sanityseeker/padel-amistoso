"""The play-off mixin must work for a host that shares nothing else with Mexicano."""

from __future__ import annotations

from enum import StrEnum

import pytest

from backend.models import Court, Match, Player
from backend.tournaments import withdrawal as wd
from backend.tournaments.errors import WithdrawalBlocked
from backend.tournaments.playoff_start import PlayoffBracket
from backend.tournaments.rounds_playoffs import RoundsPlayoffMixin


class _Phase(StrEnum):
    ROUNDS = "rounds"
    PLAYOFFS = "playoffs"
    FINISHED = "finished"


class _Host(RoundsPlayoffMixin):
    """Exactly what the mixin's docstring asks for; teams are one player each, table order is fixed."""

    _phase_type = _Phase
    _rounds_name = "Ladder"

    def __init__(self) -> None:
        self.players = [Player(name=f"T{i}") for i in range(4)]
        self.courts = [Court(name="C1"), Court(name="C2")]
        self.team_mode = True
        self.team_roster: dict[str, list[str]] = {}
        self.withdrawals: dict[str, wd.WithdrawalRecord] = {}
        self.playoff_bracket: PlayoffBracket | None = None
        self._phase = _Phase.ROUNDS
        self._player_map = {p.id: p for p in self.players}
        self.closed = False

    def pending_matches(self) -> list[Match]:
        return []

    def leaderboard(self) -> list[dict]:
        return [{"player_id": p.id, "removed": False} for p in self.players]

    def _rounds_are_over(self) -> bool:
        return self.closed

    def _playoff_points(self) -> dict[str, float]:
        return {p.id: float(len(self.players) - i) for i, p in enumerate(self.players)}

    def _register_external(self, player: Player, score: float) -> None:
        self._player_map[player.id] = player


def test_host_runs_the_play_offs_in_its_own_phase_and_words() -> None:
    host = _Host()
    ids = [p.id for p in host.players]

    with pytest.raises(RuntimeError, match="End Ladder first"):
        host.plan_playoffs(ids)
    host.closed = True
    with pytest.raises(WithdrawalBlocked, match="during the Ladder rounds"):
        host.plan_withdrawal(ids[0])

    host.start_planned_playoffs(host.plan_playoffs(ids))
    assert host._phase is _Phase.PLAYOFFS
    assert all(m.court is not None for m in host.pending_playoff_matches())

    while pending := host.pending_playoff_matches():
        host.record_playoff_result(pending[0].id, (6, 2))
    assert host._phase is _Phase.FINISHED
    assert host.champion() == [host.players[0]]


def test_a_finished_event_cannot_start_play_offs() -> None:
    """Finishing without play-offs leaves the rounds over and no bracket: that must not reopen it."""
    host = _Host()
    ids = [p.id for p in host.players]
    host.closed = True
    host._phase = _Phase.FINISHED

    with pytest.raises(RuntimeError, match="The tournament is finished"):
        host.plan_playoffs(ids)
    assert host.playoff_bracket is None
    assert host._phase is _Phase.FINISHED
