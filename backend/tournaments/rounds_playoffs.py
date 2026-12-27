"""The play-off stage of a format that is played in rounds and then in a bracket.

Kept apart from the round rules so that another round format can share it.
"""

from __future__ import annotations

import time
from enum import StrEnum

from ..models import Match, Player
from . import withdrawal as wd
from .errors import MatchClearBlocked, WithdrawalBlocked
from .playoff import EspejoSplitBracket, bracket_matches, bracket_sides, bracket_winners
from .playoff_start import (
    ExternalEntry,
    Externals,
    PlayoffBracket,
    PlayoffPlan,
    SeedInfo,
    SeedingMixin,
    apply_order,
    build_bracket,
    check_split_options,
    check_split_players,
    check_split_side,
    compose_teams,
)


class RoundsPlayoffMixin(SeedingMixin):
    """Play-offs that follow a stage of rounds.

    The host supplies:
        attributes: ``players``, ``courts``, ``team_mode``, ``team_roster``, ``withdrawals``,
            ``playoff_bracket`` (``None`` at first), ``_phase``, ``_player_map`` (id -> player).
        class attributes: ``_phase_type`` (enum with ``PLAYOFFS`` and ``FINISHED``),
            ``_rounds_name`` (the rounds stage as error messages name it).
        methods: ``pending_matches()`` (of the rounds), ``leaderboard()`` (rows with ``player_id``
            and ``removed``, best first), ``_rounds_are_over()``, ``_playoff_points()`` (seeding
            points per id, a fresh dict), ``_register_external(player, score)``.
        optional: ``_on_playoffs_start()``.
        for seeding edits (:class:`SeedingMixin`): ``leaderboard()`` rows also need ``rank``.
    """

    _phase_type: type[StrEnum]
    _rounds_name: str

    def _on_playoffs_start(self) -> None:
        """Let the host drop what it cached for the rounds."""

    def _standings_rows(self) -> list[dict]:
        return self.leaderboard()

    def seed_info(self) -> dict[str, SeedInfo]:
        points = self._playoff_points()
        return {
            row["player_id"]: SeedInfo(rank=row["rank"], points=round(points.get(row["player_id"], 0.0), 1))
            for row in self.leaderboard()
        }

    @staticmethod
    def _validate_unique_ids(player_ids: list[str]) -> None:
        """Ensure no duplicate player IDs are present in selection."""
        if len(set(player_ids)) != len(player_ids):
            raise RuntimeError("Play-off participants must be unique")

    def plan_playoffs(
        self,
        advancing_player_ids: list[str] | None = None,
        extra_players: Externals = None,
        *,
        double_elimination: bool | None = None,
        espejo: bool = False,
        playoff_teams: list[list[str]] | None = None,
        num_winners: int = 1,
        third_place: bool = False,
        espejo_split: bool = False,
        oro_player_ids: list[str] | None = None,
        plata_player_ids: list[str] | None = None,
        oro_extra_players: Externals = None,
        plata_extra_players: Externals = None,
        plata_third_place: bool = False,
        seed_order: list[list[str]] | None = None,
        oro_seed_order: list[list[str]] | None = None,
        plata_seed_order: list[list[str]] | None = None,
    ) -> PlayoffPlan:
        """Build the play-off bracket without changing the tournament.

        Same options as :meth:`GroupPlayoffTournament.plan_playoffs`.  Players
        keep the order of the table; an external participant goes above the
        first player with fewer points than their score.  Individual mode pairs
        neighbours in that order.
        """
        if self.playoff_bracket is not None:
            raise RuntimeError("Play-offs already started")
        # Without a bracket the rounds still count as over: a plan would reopen the event.
        if self._phase == self._phase_type.FINISHED:
            raise RuntimeError("The tournament is finished")
        if self.pending_matches():
            raise RuntimeError("Complete the current round before starting play-offs")
        if not self._rounds_are_over():
            raise RuntimeError(f"End {self._rounds_name} first before starting play-offs")

        points = self._playoff_points()
        table = [row["player_id"] for row in self.leaderboard() if not row["removed"]]
        players = {p.id: p for p in self.players}
        external_scores: dict[str, float] = {}
        ids_by_placeholder: dict[str, str] = {}

        def seed(
            ids: list[str],
            extras: Externals,
            order: list[list[str]] | None,
            composed: list[list[str]] | None = None,
        ) -> list[list[Player]]:
            self._validate_unique_ids(ids)
            for pid in ids:
                if pid not in points or pid not in table:
                    raise KeyError(f"Player {pid} not found in tournament")
            ranked = sorted(ids, key=table.index)
            guests: list[str] = []
            for raw in extras or []:
                entry = ExternalEntry(*raw)
                guest = Player(name=entry.name)
                guests.append(guest.id)
                players[guest.id] = guest
                points[guest.id] = external_scores[guest.id] = float(entry.score)
                if entry.placeholder_id:
                    if entry.placeholder_id in ids_by_placeholder or entry.placeholder_id in players:
                        raise ValueError("External participant ids must be unique")
                    ids_by_placeholder[entry.placeholder_id] = guest.id
            for guest_id in sorted(guests, key=lambda pid: -points[pid]):
                at = next((i for i, pid in enumerate(ranked) if points[pid] < points[guest_id]), len(ranked))
                ranked.insert(at, guest_id)

            def resolve(entries: list[list[str]]) -> list[list[str]]:
                return [[ids_by_placeholder.get(pid, pid) for pid in entry] for entry in entries]

            if composed is not None:
                teams = compose_teams(resolve(composed), players)
            elif self.team_mode:
                teams = [[players[pid]] for pid in ranked]
            elif len(ranked) % 2:
                raise RuntimeError(f"Need an even number of advancing players to form teams (got {len(ranked)})")
            else:
                teams = [[players[a], players[b]] for a, b in zip(ranked[::2], ranked[1::2])]
            if order is not None:
                return apply_order(teams, resolve(order))
            if composed is not None or not self.team_mode:
                teams.sort(key=lambda team: -sum(points[p.id] for p in team))
            return teams

        split_only = (
            oro_player_ids,
            plata_player_ids,
            oro_extra_players,
            plata_extra_players,
            plata_third_place,
            oro_seed_order,
            plata_seed_order,
        )
        if not espejo_split and any(split_only):
            raise RuntimeError("Oro/Plata options require the split Espejo mode")
        if espejo_split:
            check_split_options(
                advancing_player_ids=advancing_player_ids,
                extra_players=extra_players,
                playoff_teams=playoff_teams,
                double_elimination=double_elimination,
                num_winners=num_winners,
                seed_order=seed_order,
            )
            oro_ids, plata_ids = list(oro_player_ids or []), list(plata_player_ids or [])
            check_split_players(oro_ids, plata_ids)
            upper = seed(oro_ids, oro_extra_players, oro_seed_order)
            lower = seed(plata_ids, plata_extra_players, plata_seed_order)
            check_split_side("Oro", upper, third_place)
            check_split_side("Plata", lower, plata_third_place)
            bracket: PlayoffBracket = EspejoSplitBracket(
                upper, lower, third_place=third_place, lower_third_place=plata_third_place
            )
        else:
            teams = seed(list(advancing_player_ids or []), extra_players, seed_order, playoff_teams)
            if len(teams) < 2:
                raise RuntimeError("Need at least 2 teams to start play-offs")
            bracket = build_bracket(
                teams,
                double_elimination=bool(double_elimination),
                espejo=espejo,
                num_winners=num_winners,
                third_place=third_place,
                courts=self.courts,
            )
        return PlayoffPlan(
            bracket=bracket,
            double_elimination=bool(double_elimination),
            external_scores=external_scores,
            placeholders={pid: placeholder for placeholder, pid in ids_by_placeholder.items()},
        )

    def start_planned_playoffs(self, plan: PlayoffPlan) -> None:
        """Apply a plan of :meth:`plan_playoffs`."""
        for side in bracket_sides(plan.bracket).values():
            for p in (p for team in side.original_teams for p in team):
                if p.id in plan.external_scores:
                    self._register_external(p, plan.external_scores[p.id])
        self._on_playoffs_start()
        self.playoff_externals = plan.external_scores
        self._phase = self._phase_type.PLAYOFFS
        self._install_bracket(plan.bracket)

    def _install_bracket(self, bracket: PlayoffBracket) -> None:
        self.playoff_bracket = bracket
        self.pending_playoff_matches()  # assigns courts

    def playoff_matches(self) -> list[Match]:
        """All play-off matches."""
        return bracket_matches(self.playoff_bracket) if self.playoff_bracket is not None else []

    def _assign_courts_to_pending_playoff_matches(self, pending: list[Match]) -> None:
        """Assign courts to pending play-off matches when missing."""
        if not self.courts:
            return
        for idx, match in enumerate(pending):
            if match.court is None:
                match.court = self.courts[idx % len(self.courts)]

    def pending_playoff_matches(self) -> list[Match]:
        """Play-off matches that can be played now."""
        if self.playoff_bracket is None:
            return []
        pending = self.playoff_bracket.pending_matches()
        self._assign_courts_to_pending_playoff_matches(pending)
        return pending

    def record_playoff_result(
        self,
        match_id: str,
        score: tuple[int, int],
        sets: list[tuple[int, int]] | None = None,
    ):
        """Record a play-off match result."""
        if self.playoff_bracket is None:
            raise RuntimeError("Play-offs not started")
        m = wd.bracket_match(self.playoff_bracket, match_id)
        if m is not None and m.walkover:
            raise ValueError("This result is a walkover and cannot be edited")
        unwind = m is not None and wd.has_forfeits(self.withdrawals) and wd.winner_changes(m, score)
        snapshot = wd.snapshot_bracket(self.playoff_bracket) if unwind else None
        try:
            if unwind:
                wd.forget_walkovers(self.withdrawals, wd.unwind_downstream_walkovers(self.playoff_bracket, match_id))
            self.playoff_bracket.record_result(match_id, score, sets=sets)
        except Exception:
            if snapshot is not None:
                self.playoff_bracket = snapshot
            raise
        self.resolve_forfeits()

    def resolve_forfeits(self) -> list[Match]:
        """Create the walkovers owed by withdrawn entries, then re-check the finish."""
        if self.playoff_bracket is None:
            return []
        created = wd.resolve_bracket_forfeits(self.playoff_bracket, self.withdrawals)
        if self.winners() is not None:
            self._phase = self._phase_type.FINISHED
        return created

    def clear_playoff_result(self, match_id: str) -> None:
        """Revert a play-off match to unplayed (play-offs phase only)."""
        if self.playoff_bracket is None or self._phase != self._phase_type.PLAYOFFS:
            raise MatchClearBlocked("Play-off results can only be cleared while the play-offs are running")
        m = wd.bracket_match(self.playoff_bracket, match_id)
        if m is not None and m.walkover:
            raise MatchClearBlocked("This result is a walkover; clear the match that fed it instead")
        if not wd.has_forfeits(self.withdrawals):
            self.playoff_bracket.clear_result(match_id)
            return
        snapshot = wd.snapshot_bracket(self.playoff_bracket)
        try:
            wd.forget_walkovers(self.withdrawals, wd.unwind_downstream_walkovers(self.playoff_bracket, match_id))
            self.playoff_bracket.clear_result(match_id)
        except Exception:
            self.playoff_bracket = snapshot
            raise
        self.resolve_forfeits()

    # ------------------------------------------------------------------ #
    # Withdrawals (play-offs phase only; rounds use the remove endpoint)
    # ------------------------------------------------------------------ #

    def withdrawal_record_for(self, person_id: str) -> wd.WithdrawalRecord | None:
        """The withdrawal covering *person_id*, if any."""
        return next((r for r in self.withdrawals.values() if person_id in r.member_ids), None)

    def plan_withdrawal(self, person_id: str) -> wd.WithdrawalPlan:
        """Dry run of :meth:`withdraw`."""
        if self._phase == self._phase_type.FINISHED:
            raise WithdrawalBlocked("The tournament is finished")
        if self._phase != self._phase_type.PLAYOFFS or self.playoff_bracket is None:
            raise WithdrawalBlocked(f"Use remove player during the {self._rounds_name} rounds")
        if self.withdrawal_record_for(person_id) is not None:
            raise WithdrawalBlocked("This participant has already withdrawn")
        team = wd.find_bracket_entry(self.playoff_bracket, person_id, self.team_roster)
        if team is None:
            if any(p.id == person_id for p in self.players):
                raise WithdrawalBlocked("This participant is not in the play-offs")
            raise KeyError(f"Player {person_id} not found in tournament")
        return wd.plan_bracket_forfeit(self.playoff_bracket, team, self.withdrawals)

    def withdraw(
        self,
        person_id: str,
        *,
        template: wd.WalkoverTemplate | None = None,
        expected_kind: wd.WithdrawalKind | None = None,
        by: str | None = None,
        at: float | None = None,
    ) -> tuple[wd.WithdrawalRecord, list[Match]]:
        """Forfeit the play-off entry of *person_id*: its bracket matches become walkovers."""
        at = time.time() if at is None else at
        plan = self.plan_withdrawal(person_id)
        if expected_kind is not None and plan.kind != expected_kind:
            raise WithdrawalBlocked("The withdrawal outcome changed; review it again")
        if plan.blockers:
            raise WithdrawalBlocked("Settle the pending, disputed or under-review scores first")
        assert self.playoff_bracket is not None
        snapshot = wd.snapshot_bracket(self.playoff_bracket)
        try:
            record, created = wd.apply_bracket_forfeit(
                self.playoff_bracket,
                plan.entry,
                self.withdrawals,
                template,
                member_ids=wd.entry_member_ids(plan.entry, self.team_roster),
                by=by,
                at=at,
            )
        except Exception:
            self.playoff_bracket = snapshot
            self.withdrawals.pop(plan.entry_key, None)
            raise
        self.resolve_forfeits()
        return record, created

    def undo_block_reason(self, entry_key: str) -> str | None:
        """Play-off forfeits are never undone."""
        return "Play-off withdrawals cannot be undone" if entry_key in self.withdrawals else "No such withdrawal"

    def winners(self) -> list[list[Player]] | None:
        """All (equal) winners once everything is decided, else ``None``."""
        if self.playoff_bracket is not None:
            return bracket_winners(self.playoff_bracket)
        if self._phase == self._phase_type.FINISHED:
            lb = self.leaderboard()
            if lb:
                return [[self._player_map[lb[0]["player_id"]]]]
        return None

    def champion(self) -> list[Player] | None:
        """The single winner, or ``None`` while undecided or when several share the title."""
        winners = self.winners()
        return winners[0] if winners and len(winners) == 1 else None
