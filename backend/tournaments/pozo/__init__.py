"""Pozo: short matches on a ladder of courts.  Winners move one court up, losers one down.

The rules of a draw are in :mod:`.ladder`, on ids only.  This class holds the
matches and everything the organizer can change while the event runs.  Partners,
movement, rest counts and places are derived from ``rounds`` and ``rests``.

Errors: ``ValueError`` for a value that is not accepted, ``RuntimeError`` for an
action that the state of the event does not allow (as in the other engines).
"""

from __future__ import annotations

import math
import random
from collections.abc import Collection, Sequence
from typing import Any

from ...models import Court, Match, MatchStatus, Player, PozoPhase, reset_match_result
from .. import withdrawal as wd
from ..errors import MatchClearBlocked
from ..playoff import THIRD_PLACE_LABEL, SingleEliminationBracket
from ..playoff_start import Externals, PlayoffBracket, PlayoffPlan, SeedInfo
from ..rounds_playoffs import RoundsPlayoffMixin
from .config import FirstRound, PozoConfig, PozoSettingsPatch, Unit
from .ladder import (
    FirstDraw,
    LadderMatch,
    LadderRound,
    check_new_ladder,
    draw_round,
    is_shuffle_round,
    next_shuffle_round,
    places,
)
from .views import FinalPlace, Move, PathStep, PlayerRound, RecordOutcome, RoundInfo

__all__ = ["MAX_SCORE", "PozoConfig", "PozoSettingsPatch", "PozoTournament"]

MAX_SCORE = 99
PLAYOFF_COURTS = (1, 2, 4)


def _seats(round_: LadderRound) -> tuple[list[frozenset[str]], frozenset[str]]:
    """Who is on which court and who rests, whatever the partners."""
    return [frozenset(m.team1 + m.team2) for m in round_.courts], frozenset(round_.rests)


class PozoTournament(RoundsPlayoffMixin):
    """A Pozo event.

    Args:
        players: The entries: players, or fixed teams as composite players (the caller
            then fills ``team_roster`` and ``team_member_names``).
        courts: Top court first.
        team_mode: Fixed teams or 1 v 1; partners never change.
        unit: What a score counts.
        num_rounds: Rounds to play; 0 = no limit.
        time_limit_minutes: Total time after which the end is offered.
        shuffle_every: Rounds a pair stays together (0 = always); forced to 0 in team mode.
        seed: Seed of every draw; random when not given.
        first_round: How round 1 fills the courts: at random, or strongest on the top court.
        starting_pairs: Ids of players who are partners in round 1; the others get a random
            partner.  Later rounds treat them as any pair.  Not with ``team_mode``.
        ratings: Strength by entry id, for ``first_round="rating"``.

    Raises:
        ValueError: Too few entries for two courts, a repeated entry, a value out of range
            or starting pairs that do not fit the entries.
    """

    _phase_type = PozoPhase
    _rounds_name = "Pozo"

    # Also the value of events saved before this existed.
    first_draw: FirstDraw = FirstDraw()

    def __init__(
        self,
        players: list[Player],
        courts: list[Court],
        *,
        team_mode: bool = False,
        unit: Unit = "games",
        num_rounds: int = 8,
        time_limit_minutes: int | None = None,
        shuffle_every: int = 1,
        seed: int | None = None,
        first_round: FirstRound = "random",
        starting_pairs: Sequence[Sequence[str]] = (),
        ratings: dict[str, float] | None = None,
    ):
        self.config = PozoConfig.checked(
            unit=unit,
            num_rounds=num_rounds,
            time_limit_minutes=time_limit_minutes,
            shuffle_every=0 if team_mode else shuffle_every,
        )
        if len({p.id for p in players}) != len(players):
            raise ValueError("A player is listed twice")
        check_new_ladder(len(players), len(courts), team_mode)
        self._check_starting_pairs(starting_pairs, {p.id for p in players}, team_mode)
        self.first_draw = FirstDraw(
            pairs=tuple(tuple(pair) for pair in starting_pairs),
            by_rating=first_round == "rating",
            ratings=ratings or {},
        )

        self.players = list(players)
        self.courts = list(courts)
        self.team_mode = team_mode
        self.team_roster: dict[str, list[str]] = {}
        self.team_member_names: dict[str, list[str]] = {}
        self.seed = random.randrange(2**31) if seed is None else seed
        self.started_at: float | None = None

        self.rounds: list[list[Match]] = []  # index in a round = ladder position, 0 = top court
        self.rests: list[list[Player]] = []  # per round, longest wait first
        self.shuffled: list[bool] = []

        self.playoff_bracket: PlayoffBracket | None = None
        self.withdrawals: dict[str, wd.WithdrawalRecord] = {}
        self._phase = PozoPhase.ROUNDS
        self._rounds_ended = False
        self._player_map: dict[str, Player] = {p.id: p for p in players}
        self._removed_players: list[Player] = []

    @staticmethod
    def _check_starting_pairs(pairs: Sequence[Sequence[str]], ids: Collection[str], team_mode: bool) -> None:
        if pairs and team_mode:
            raise ValueError("Starting pairs need individual entry")
        if any(len(pair) != 2 for pair in pairs):
            raise ValueError("A starting pair needs two players")
        paired = [pid for pair in pairs for pid in pair]
        if len(set(paired)) != len(paired):
            raise ValueError("A player can be in only one starting pair")
        if not set(paired) <= set(ids):
            raise ValueError("A starting pair has a player who is not in the event")

    # ------------------------------------------------------------------ #
    # Queries
    # ------------------------------------------------------------------ #

    @property
    def unit(self) -> Unit:
        return self.config.unit

    @property
    def num_rounds(self) -> int:
        return self.config.num_rounds

    @property
    def time_limit_minutes(self) -> int | None:
        return self.config.time_limit_minutes

    @property
    def shuffle_every(self) -> int:
        return self.config.shuffle_every

    @property
    def first_round(self) -> FirstRound:
        return "rating" if self.first_draw.by_rating else "random"

    @property
    def current_round(self) -> int:
        return len(self.rounds)

    @property
    def phase(self) -> PozoPhase:
        return self._phase

    @property
    def rounds_ended(self) -> bool:
        return self._rounds_ended

    @property
    def is_finished(self) -> bool:
        """The app never ends an event by itself: only the organizer or a decided play-off."""
        if self._phase == PozoPhase.PLAYOFFS:
            return self.winners() is not None
        return self._phase == PozoPhase.FINISHED

    def current_round_matches(self) -> list[Match]:
        return self.rounds[-1] if self.rounds else []

    def pending_matches(self) -> list[Match]:
        return [m for m in self.current_round_matches() if m.status != MatchStatus.COMPLETED]

    def all_matches(self) -> list[Match]:
        """The ladder matches of all rounds."""
        return [m for matches in self.rounds for m in matches]

    def is_ladder_match(self, match: Match) -> bool:
        """Whether *match* is a ladder match (by id), not a play-off match."""
        return any(m.id == match.id for m in self.all_matches())

    def resting(self) -> list[Player]:
        """Who does not play the current round: the drawn rests, then those who joined since."""
        if not self.rounds:
            return []
        playing = {p.id for m in self.rounds[-1] for p in m.team1 + m.team2}
        drawn = [p.id for p in self.rests[-1]]
        late = [p.id for p in self.players if p.id not in playing and p.id not in drawn]
        active = {p.id for p in self.players}
        return [self._player_map[pid] for pid in drawn + late if pid in active]

    def leaderboard(self, *, current_courts: bool = True) -> list[dict]:
        """The table after the last complete round, best first; those who left come last.

        A row has ``rank`` (the court the last result leads to decides it; partners share
        one; ``None`` when removed), ``position`` and ``court`` and ``path``.  While a round
        is open, ``position`` is where the entry plays now; else it is the court the last
        result leads to.  It is ``None`` while resting.  Wins, points and the path include
        the running round.

        Args:
            current_courts: ``False`` keeps the running round out of ``position``, for
                readers who must not see the schedule.
        """
        complete = self._complete_rounds()
        active = [p.id for p in self.players]
        table = places(self._ladder_rounds(complete), active)
        listed = {row.id for row in table}
        order = [(row.id, row.place, row.position) for row in table]
        order += [(p.id, None, None) for p in self._removed_players if p.id not in listed]
        playing: dict[str, int] = {}
        if current_courts and self.pending_matches():
            playing = self._positions(self.current_round)
            order = [(pid, place, playing.get(pid)) for pid, place, _ in order]

        board: list[dict] = []
        for pid, place, position in order:
            path = self._path(pid)
            wins = sum(step.result == "win" for step in path)
            losses = sum(step.result == "loss" for step in path)
            removed = pid not in active
            board.append(
                {
                    "rank": None if removed else place,
                    "player": self._player_map[pid].name,
                    "player_id": pid,
                    "wins": wins,
                    "losses": losses,
                    "draws": 0,
                    "matches_played": wins + losses,
                    # The score of a walkover is only a marker.
                    "total_points": sum(step.score[0] for step in path if step.score and not step.walkover),
                    "removed": removed,
                    "position": None if removed else position,
                    "court": None if removed or position is None else self._court_name(position, bool(playing)),
                    "path": [step.model_dump() for step in path],
                }
            )
        return board

    def path(self, player_id: str) -> list[PathStep]:
        """One entry's rounds: where it played or that it rested."""
        return self._path(player_id)

    def ranks_through_round(self, number: int) -> dict[str, int]:
        """Place of every entry still in, after the first *number* rounds (all of them complete)."""
        table = places(self._ladder_rounds(number), [p.id for p in self.players])
        return {row.id: row.place for row in table if row.place is not None}

    def round_info(self, number: int | None = None) -> RoundInfo:
        """Courts, movement, partners and rests of a round (default: the current one).

        Raises:
            KeyError: The round was not drawn.
        """
        number = self.current_round if number is None else number
        if not self.rounds and number == 0:
            return RoundInfo()
        if not 1 <= number <= self.current_round:
            raise KeyError(f"Round {number} not found")
        matches = self.rounds[number - 1]
        before = self._positions(number - 1)
        rested_before = {p.id for p in self.rests[number - 2]} if number > 1 else set()
        partners_before: dict[str, str] = {}
        for earlier in self.rounds[: number - 1]:
            partners_before.update(self._partners(earlier))
        partners = self._partners(matches)

        players: dict[str, PlayerRound] = {}
        for position, match in enumerate(matches, start=1):
            for player in match.team1 + match.team2:
                pid = player.id
                origin = before.get(pid)
                move: Move | None
                if number == 1:
                    move = None
                elif origin is None:
                    move = "back" if pid in rested_before else "new"
                else:
                    move = "up" if position < origin else "down" if position > origin else "stay"
                partner = partners.get(pid)
                players[pid] = PlayerRound(
                    position=position,
                    from_position=origin,
                    move=move,
                    partner_id=partner,
                    new_partner=bool(partner and pid in partners_before and partners_before[pid] != partner),
                )

        latest = number == self.current_round
        resting = self.resting() if latest else self.rests[number - 1]
        return RoundInfo(
            round_number=number,
            shuffled=self.shuffled[number - 1],
            next_round_shuffled=self.next_round_shuffled() if latest else self.shuffled[number],
            players=players,
            resting=[p.id for p in resting],
            return_position=len(matches),
        )

    def next_round_shuffled(self) -> bool:
        """Whether the round that can be drawn next changes partners."""
        if self.team_mode or self._phase != PozoPhase.ROUNDS or self._rounds_ended or self._rounds_used_up():
            return False
        return is_shuffle_round(self.shuffled, self.shuffle_every)

    def upcoming_shuffle_round(self) -> int | None:
        """The next round that will change partners, for the screens; ``None`` when none will."""
        if self.team_mode or self._phase != PozoPhase.ROUNDS or self._rounds_ended:
            return None
        number = next_shuffle_round(self.shuffled, self.shuffle_every)
        if number is None or 0 < self.num_rounds < number:
            return None
        return number

    # ------------------------------------------------------------------ #
    # Time
    # ------------------------------------------------------------------ #

    def start_clock(self, now: float) -> None:
        """Start the total time, if it does not run yet (first start of the round timer)."""
        if self.started_at is None:
            self.started_at = now

    def time_left_seconds(self, now: float) -> int | None:
        """Seconds of the total time that are left; ``None`` without a limit or before the start."""
        if self.time_limit_minutes is None or self.started_at is None:
            return None
        return max(0, math.ceil(self.time_limit_minutes * 60 - (now - self.started_at)))

    def end_due(self, now: float) -> bool:
        """Whether the rounds or the time are used up, so that the end is the main action."""
        return bool(self.rounds) and (self._rounds_used_up() or self.time_left_seconds(now) == 0)

    # ------------------------------------------------------------------ #
    # Rounds
    # ------------------------------------------------------------------ #

    def generate_next_round(self, *, now: float | None = None) -> list[Match]:
        """Draw the next round.

        Args:
            now: Pass the time when there is no round timer: round 1 then starts the total time.

        Raises:
            RuntimeError: The rounds are over, or the current one is not settled.
            ValueError: Not enough players for a match.
        """
        self._check_rounds_open()
        if self._rounds_used_up():
            raise RuntimeError("All rounds have been played")
        self._check_round_settled()
        drawn = self._draw(len(self.rounds))
        if not self.rounds and now is not None:
            self.start_clock(now)
        return self._append(*drawn)

    def redraw_due(self) -> bool:
        """Whether a corrected winner no longer matches the latest round, which can still be redrawn.

        Derived, not stored: draw that round again for the players and courts it was drawn
        for, and compare who is on which court.  Later changes of the roster, the courts or
        the partner interval therefore do not count.
        """
        if self.current_round < 2 or not self.can_undo_round():
            return False
        before = self._ladder_rounds(self.current_round - 1)
        if any(match.winner is None for match in before[-1].courts):
            return False
        stored = self._ladder_rounds(self.current_round)[-1]
        drawn_for = {pid for m in stored.courts for pid in m.team1 + m.team2} | set(stored.rests)
        drawn = draw_round(
            before,
            [p.id for p in self.players + self._removed_players if p.id in drawn_for],
            len(stored.courts),
            team_mode=self.team_mode,
            shuffle_every=self.shuffle_every,
            seed=self.seed,
        )
        return _seats(drawn) != _seats(stored)

    def can_undo_round(self) -> bool:
        """Whether the latest round has no result, walkover or score in review."""
        return (
            self._phase == PozoPhase.ROUNDS
            and not self._rounds_ended
            and bool(self.rounds)
            and not any(
                m.status == MatchStatus.COMPLETED or m.score is not None or m.walkover or m.format_review
                for m in self.rounds[-1]
            )
        )

    def undo_round(self) -> None:
        """Remove the latest round.  Drawing again gives the same round while nothing else changed.

        Raises:
            RuntimeError: No round, or it already has a result.
        """
        self._check_undo()
        self._pop()
        if not self.rounds:
            self.started_at = None

    def redraw_round(self) -> list[Match]:
        """Draw the latest round again, after a correction.  A failed draw changes nothing.

        Raises:
            RuntimeError: As :meth:`undo_round`.
            ValueError: Not enough players for a match.
        """
        self._check_undo()
        drawn = self._draw(len(self.rounds) - 1)
        self._pop()
        return self._append(*drawn)

    # ------------------------------------------------------------------ #
    # Results
    # ------------------------------------------------------------------ #

    @staticmethod
    def check_score(score: tuple[int, int]) -> None:
        """Refuse a score that no ladder match can end with.

        Raises:
            ValueError: A level score, or a number out of range.
        """
        if any(type(side) is not int or not 0 <= side <= MAX_SCORE for side in score):
            raise ValueError("Scores must be whole numbers from 0 to 99")
        if score[0] == score[1]:
            raise ValueError("A match cannot end level. Play a golden point.")

    def record_result(self, match_id: str, score: tuple[int, int]) -> RecordOutcome:
        """Record or correct the score of a ladder match.  It replaces a walkover.

        Raises:
            KeyError: Not a ladder match.
            ValueError: A level score, or a number out of range.
            RuntimeError: The winner of the last round after the play-offs started.
        """
        self.check_score(score)
        return self._set_result(match_id, (score[0], score[1]), walkover=False)

    def store_pending_score(self, match_id: str, score: tuple[int, int]) -> None:
        """Keep a score that waits for the other side: nobody moves until it is recorded.

        Raises:
            KeyError: Not a ladder match.
            ValueError: A level score, or a number out of range.
        """
        _, match = self._find(match_id)
        self.check_score(score)
        match.score = (score[0], score[1])
        match.status = MatchStatus.IN_PROGRESS

    def record_walkover(self, match_id: str, winner: int) -> RecordOutcome:
        """One side did not finish: team *winner* (1 or 2) moves up.  Never rated."""
        if winner not in (1, 2):
            raise ValueError("The winner must be team 1 or team 2")
        return self._set_result(match_id, (1, 0) if winner == 1 else (0, 1), walkover=True)

    def clear_result(self, match_id: str) -> None:
        """Make a match of the latest round unplayed again.

        Raises:
            KeyError: Not a ladder match.
            MatchClearBlocked: An earlier round, or the rounds are over.
        """
        if self._phase != PozoPhase.ROUNDS or self._rounds_ended:
            raise MatchClearBlocked("Results can only be cleared while the Pozo rounds are running")
        index, match = self._find(match_id)
        if index != len(self.rounds) - 1:
            raise MatchClearBlocked("Only matches of the latest round can be cleared")
        reset_match_result(match)

    # ------------------------------------------------------------------ #
    # Changes while the event runs
    # ------------------------------------------------------------------ #

    def update_settings(self, patch: PozoSettingsPatch) -> None:
        """Change settings; a new partner interval applies from the next draw.

        A new ``unit`` counts for the whole event, also for the scores already entered.

        Raises:
            ValueError: A value out of range or not allowed now.
            RuntimeError: The rounds are over.
        """
        if self._phase != PozoPhase.ROUNDS:
            raise RuntimeError("Settings can only change during the rounds")
        changes = {
            name: value
            for name, value in patch.model_dump(exclude_unset=True).items()
            if value is not None or name == "time_limit_minutes"
        }
        config = PozoConfig.checked(**{**self.config.model_dump(), **changes})
        if "num_rounds" in changes and 0 < config.num_rounds < self.current_round:
            raise ValueError("Rounds cannot be fewer than the rounds already drawn")
        if self.team_mode and config.shuffle_every:
            raise ValueError("Partners cannot change with fixed teams")
        self.config = config

    def update_courts(self, courts: list[Court]) -> None:
        """Replace the courts, top court first; applies from the next draw."""
        if not courts:
            raise ValueError("At least one court is needed")
        self.courts = list(courts)

    def add_player(self, player: Player) -> None:
        """Add a late entry: it waits with the resting players and starts on the bottom court."""
        if self._phase == PozoPhase.PLAYOFFS:
            raise RuntimeError("Players cannot join after the play-offs start")
        if self._phase == PozoPhase.FINISHED:
            raise RuntimeError("Cannot add players to a finished tournament")
        if player.id in self._player_map:
            raise ValueError(f"Player {player.id} is already in this tournament")
        self.players.append(player)
        self._player_map[player.id] = player

    def remove_player(self, player_id: str) -> None:
        """Take an entry out of the next draws; its results stay.

        Raises:
            KeyError: Unknown player.
            RuntimeError: The player has a match to play, or the rounds are over.
        """
        if self._phase == PozoPhase.PLAYOFFS:
            raise RuntimeError("Use withdrawal during play-offs")
        if self._phase == PozoPhase.FINISHED:
            raise RuntimeError("Cannot remove players from a finished tournament")
        player = next((p for p in self.players if p.id == player_id), None)
        if player is None:
            raise KeyError(f"Player {player_id} not found in tournament")
        if any(player in m.team1 + m.team2 for m in self.pending_matches()):
            raise RuntimeError("Enter the result of this player's match first")
        self._removed_players.append(player)
        self.players = [p for p in self.players if p.id != player_id]

    # ------------------------------------------------------------------ #
    # End of the rounds
    # ------------------------------------------------------------------ #

    def end_rounds(self) -> None:
        """Close the rounds; finish or start play-offs after this."""
        if self._phase == PozoPhase.PLAYOFFS:
            raise RuntimeError("Play-offs already started")
        if self._phase == PozoPhase.FINISHED:
            raise RuntimeError("The tournament is finished")
        if not self.rounds:
            raise RuntimeError("Draw a round first")
        self._check_round_settled()
        self._rounds_ended = True

    def undo_end_rounds(self) -> None:
        if self._phase == PozoPhase.PLAYOFFS:
            raise RuntimeError("Cannot undo: play-offs already started")
        if self._phase == PozoPhase.FINISHED:
            raise RuntimeError("Cannot undo: tournament already finished")
        if not self._rounds_ended:
            raise RuntimeError("The Pozo rounds have not been ended")
        self._rounds_ended = False

    def finish_without_playoffs(self) -> None:
        self.end_rounds()
        self._phase = PozoPhase.FINISHED

    def winners(self) -> list[list[Player]] | None:
        """Without play-offs: everyone on place 1 (the partners who share it), else the bracket's winners."""
        if self.playoff_bracket is None and self._phase == PozoPhase.FINISHED:
            first = [self._player_map[row["player_id"]] for row in self.leaderboard() if row["rank"] == 1]
            return [first] if first else None
        return super().winners()

    def final_places(self) -> list[FinalPlace]:
        """The result of a finished event, best first; empty before that.

        After play-offs their entries come first, by how far they came, then everyone else
        in the order of the ladder table, one line per place.  Without play-offs the lines
        are the places of the table, so the two partners on place 1 are champions together.
        """
        if not self.is_finished:
            return []
        lines: list[FinalPlace] = []
        placed: set[str] = set()
        for place, team in self._playoff_places():
            placed.update(p.id for p in team)
            lines.append(FinalPlace(place=place, player_ids=[p.id for p in team], names=[p.name for p in team]))

        groups: dict[int, list[str]] = {}
        for row in self.leaderboard():
            if row["rank"] is not None and row["player_id"] not in placed:
                groups.setdefault(row["rank"], []).append(row["player_id"])
        below = len(lines)
        for number, (rank, ids) in enumerate(groups.items(), start=1):
            names = [self._player_map[pid].name for pid in ids]
            lines.append(FinalPlace(place=below + number if placed else rank, player_ids=ids, names=names))
        return lines

    def _playoff_places(self) -> list[tuple[int, list[Player]]]:
        """``(place, team)`` of every play-off entry; teams beaten in the same round share a place."""
        bracket = self.playoff_bracket
        if bracket is None:
            return []

        def key(team: list[Player]) -> tuple[str, ...]:
            return tuple(p.id for p in team)

        # Smaller is better: champions, then by how late the defeat came.
        order: dict[tuple[str, ...], tuple[int, ...]] = {key(team): (0,) for team in self.winners() or []}
        if isinstance(bracket, SingleEliminationBracket):
            third = bracket.third_place_match
            for match in bracket.matches:
                if match is not third and match.loser_team:
                    order.setdefault(key(match.loser_team), (1, -match.round_number))
            if third is not None and third.winner_team and third.loser_team:
                # Both lost a semi-final: the match only ranks the two within that round,
                # so the loser of the final stays above them.
                for rank, team in enumerate((third.winner_team, third.loser_team)):
                    order[key(team)] = (*order[key(team)][:2], rank)
        teams = bracket.original_teams
        ranked = sorted(teams, key=lambda team: order.get(key(team), (2,)))
        scores = [order.get(key(team), (2,)) for team in ranked]
        return [(1 + scores.index(score), team) for score, team in zip(scores, ranked)]

    # ------------------------------------------------------------------ #
    # Play-offs (the rest is in RoundsPlayoffMixin)
    # ------------------------------------------------------------------ #

    def seed_info(self) -> dict[str, SeedInfo]:
        """The place only: the points that keep the seeding in table order mean nothing to read."""
        return {row["player_id"]: SeedInfo(rank=row["rank"]) for row in self.leaderboard()}

    def _assign_courts_to_pending_playoff_matches(self, pending: list[Match]) -> None:
        """The final gets the top court: the match for 3rd place takes the next one."""
        super()._assign_courts_to_pending_playoff_matches(
            sorted(pending, key=lambda match: match.round_label == THIRD_PLACE_LABEL)
        )

    def playoff_court_choices(self) -> list[int]:
        """How many top courts can go to the play-offs: 1 (final), 2 or 4."""
        if not self.rounds:
            return []
        in_play = min(len(self.rounds[-1]), len(self.courts))
        entries = len(self._playoff_entries())
        return [c for c in PLAYOFF_COURTS if c <= in_play and 2 * c <= entries]

    def playoff_teams(self, courts: int | None = None) -> list[list[str]]:
        """The play-off entries of the first *courts* courts (default: all), best seed first.

        Individuals keep the pairs of the last round.  A player whose partner left gets
        the longest resting player, else the lowest of the table.

        Raises:
            ValueError: That many courts do not fit.
        """
        teams = self._playoff_entries()
        if courts is None:
            return teams
        if courts not in self.playoff_court_choices():
            raise ValueError("These play-offs do not fit the courts in play")
        return teams[: 2 * courts]

    def is_playoff_selection(self, ids: list[str], pairs: list[list[str]] | None = None) -> bool:
        """Whether *ids* are exactly the play-off entries of the first 1, 2 or 4 courts now.

        A start is confirmed on teams the organizer read; a score corrected since then must
        not send others into the bracket.  *pairs*, when given, must be the current ones too.
        """
        for courts in self.playoff_court_choices():
            teams = self.playoff_teams(courts)
            if sorted(ids) == sorted(pid for team in teams for pid in team):
                return pairs is None or {frozenset(p) for p in pairs} == {frozenset(team) for team in teams}
        return False

    def plan_playoffs(
        self,
        advancing_player_ids: list[str] | None = None,
        extra_players: Externals = None,
        **options: Any,
    ) -> PlayoffPlan:
        """As the mixin, but with the engine's pairs, one knockout bracket and no external participants."""
        # The result of a Pozo is read off one knockout bracket with one winner.
        if (
            options.get("double_elimination")
            or options.get("espejo")
            or options.get("espejo_split")
            or options.get("num_winners", 1) != 1
        ):
            raise ValueError("A Pozo play-off is a single knockout with one winner")
        if extra_players or options.get("oro_extra_players") or options.get("plata_extra_players"):
            raise ValueError("A Pozo play-off has no external participants")
        chosen = set(advancing_player_ids or [])
        if chosen and not self.team_mode and options.get("playoff_teams") is None:
            teams = [team for team in self._playoff_entries() if chosen.issuperset(team)]
            # Another selection (not whole pairs) is paired in table order by the mixin.
            if {pid for team in teams for pid in team} == chosen:
                options["playoff_teams"] = teams
                # Keep the table order: a substitute must not move a pair down the seeding.
                if options.get("seed_order") is None:
                    options["seed_order"] = teams
        return super().plan_playoffs(advancing_player_ids, **options)

    def _rounds_are_over(self) -> bool:
        return self._rounds_ended

    def _playoff_points(self) -> dict[str, float]:
        """Entries minus place, so that the seeding keeps the order of the table."""
        count = len(self.players)
        return {row["player_id"]: 0.0 if row["removed"] else float(count - row["rank"]) for row in self.leaderboard()}

    def _register_external(self, player: Player, score: float) -> None:
        raise ValueError("A Pozo play-off has no external participants")

    def _playoff_entries(self) -> list[list[str]]:
        rows = [row for row in self.leaderboard() if not row["removed"]]
        played = [row["player_id"] for row in rows if row["position"] is not None]
        if self.team_mode:
            return [[pid] for pid in played]
        complete = self._complete_rounds()
        partners = self._partners(self.rounds[complete - 1]) if complete else {}
        active = {row["player_id"] for row in rows}
        # Who takes the place of a partner who left: resting players, then the bottom of the table.
        donors = [row["player_id"] for row in rows if row["position"] is None] + played[::-1]

        teams: list[list[str]] = []
        used: set[str] = set()
        for pid in played:
            if pid in used:
                continue
            used.add(pid)
            mate = partners.get(pid)
            if mate not in active or mate in used:
                mate = next((other for other in donors if other not in used), None)
            if mate is None:
                break
            used.add(mate)
            teams.append([pid, mate])
        return teams

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    def _court_name(self, position: int, running: bool) -> str:
        """The name of the court at *position*: of the running round, else of the next draw."""
        if not running and position <= len(self.courts):
            return self.courts[position - 1].name
        court = self.rounds[-1][position - 1].court
        return court.name if court else str(position)

    def _complete_rounds(self) -> int:
        """Rounds with every result: only the latest one can be open."""
        return len(self.rounds) - 1 if self.pending_matches() else len(self.rounds)

    def _rounds_used_up(self) -> bool:
        return 0 < self.num_rounds <= self.current_round

    def _check_rounds_open(self) -> None:
        if self._phase == PozoPhase.PLAYOFFS:
            raise RuntimeError("Play-offs already started")
        if self._phase == PozoPhase.FINISHED:
            raise RuntimeError("The tournament is finished")
        if self._rounds_ended:
            raise RuntimeError("The Pozo rounds have ended")

    def _check_round_settled(self) -> None:
        pending = len(self.pending_matches())
        if pending:
            raise RuntimeError("1 match still to play" if pending == 1 else f"{pending} matches still to play")
        if any(m.disputed for m in self.current_round_matches()):
            raise RuntimeError("Settle the disputed score first")

    def _check_undo(self) -> None:
        self._check_rounds_open()
        if not self.rounds:
            raise RuntimeError("There is no round to undo")
        if not self.can_undo_round():
            raise RuntimeError("A round with a result cannot be undone")

    def _draw(self, after: int) -> tuple[list[Match], list[Player], bool]:
        """The round that follows the first *after* rounds, not yet stored."""
        drawn = draw_round(
            self._ladder_rounds(after),
            [p.id for p in self.players],
            len(self.courts),
            team_mode=self.team_mode,
            shuffle_every=self.shuffle_every,
            seed=self.seed,
            first=self.first_draw,
        )
        matches = [
            Match(
                team1=[self._player_map[pid] for pid in court.team1],
                team2=[self._player_map[pid] for pid in court.team2],
                court=self.courts[k],
                round_number=after + 1,
                round_label=f"Round {after + 1}",
            )
            for k, court in enumerate(drawn.courts)
        ]
        return matches, [self._player_map[pid] for pid in drawn.rests], drawn.shuffled

    def _append(self, matches: list[Match], rests: list[Player], shuffled: bool) -> list[Match]:
        self.rounds.append(matches)
        self.rests.append(rests)
        self.shuffled.append(shuffled)
        return matches

    def _pop(self) -> None:
        self.rounds.pop()
        self.rests.pop()
        self.shuffled.pop()

    def _ladder_rounds(self, count: int) -> list[LadderRound]:
        return [
            LadderRound(
                courts=tuple(
                    LadderMatch(
                        team1=tuple(p.id for p in m.team1),
                        team2=tuple(p.id for p in m.team2),
                        winner=self._winner(m),
                    )
                    for m in matches
                ),
                rests=tuple(p.id for p in rests),
                shuffled=shuffled,
            )
            for matches, rests, shuffled in zip(self.rounds[:count], self.rests, self.shuffled)
        ]

    @staticmethod
    def _winner(match: Match) -> int | None:
        if match.status != MatchStatus.COMPLETED or match.score is None:
            return None
        return 1 if match.score[0] > match.score[1] else 2

    def _find(self, match_id: str) -> tuple[int, Match]:
        for index, matches in enumerate(self.rounds):
            for match in matches:
                if match.id == match_id:
                    return index, match
        raise KeyError(f"Match {match_id} not found")

    def _set_result(self, match_id: str, score: tuple[int, int], *, walkover: bool) -> RecordOutcome:
        index, match = self._find(match_id)
        old = self._winner(match)
        changed = old is not None and old != (1 if score[0] > score[1] else 2)
        if changed and self.playoff_bracket is not None and index == len(self.rounds) - 1:
            raise RuntimeError("The winner of the last round cannot change after the play-offs start")
        match.score = score
        match.walkover = walkover
        match.status = MatchStatus.COMPLETED
        redraw = changed and index == len(self.rounds) - 2 and self.can_undo_round()
        return RecordOutcome(winner_changed=changed, next_round_can_be_redrawn=redraw)

    def _positions(self, number: int) -> dict[str, int]:
        """Court position of everyone who played round *number* (empty for round 0)."""
        if number < 1:
            return {}
        return {p.id: k for k, m in enumerate(self.rounds[number - 1], start=1) for p in m.team1 + m.team2}

    @staticmethod
    def _partners(matches: list[Match]) -> dict[str, str]:
        """Partner of each player in *matches* (empty for single entries)."""
        partners: dict[str, str] = {}
        for match in matches:
            for team in (match.team1, match.team2):
                if len(team) == 2:
                    partners[team[0].id], partners[team[1].id] = team[1].id, team[0].id
        return partners

    def _path(self, player_id: str) -> list[PathStep]:
        steps: list[PathStep] = []
        for number, (matches, rests) in enumerate(zip(self.rounds, self.rests), start=1):
            if any(p.id == player_id for p in rests):
                steps.append(PathStep(round=number, result="rest"))
                continue
            for position, match in enumerate(matches, start=1):
                for side, team in enumerate((match.team1, match.team2)):
                    if not any(p.id == player_id for p in team):
                        continue
                    winner = self._winner(match)
                    partner = next((p for p in team if p.id != player_id), None)
                    steps.append(
                        PathStep(
                            round=number,
                            position=position,
                            result=None if winner is None else "win" if winner == side + 1 else "loss",
                            partner=partner.name if partner else None,
                            partner_id=partner.id if partner else None,
                            # A pending score is not a result yet.
                            score=None if winner is None else (match.score[side], match.score[1 - side]),
                            walkover=match.walkover,
                        )
                    )
        return steps
