"""Starting play-offs and editing their seeding: the parts every tournament format shares.

Group + Play-off, Mexicano (and League) build a :class:`PlayoffPlan` first and apply it
afterwards, so a preview changes nothing and a failed start leaves the tournament untouched.
Every format with a bracket can reorder its entries until the first result (:class:`SeedingMixin`).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Literal, NamedTuple

from ..models import Court, Match, Player
from . import withdrawal as wd
from .errors import SeedingBlocked
from .playoff import (
    DoubleEliminationBracket,
    EspejoParallelBracket,
    SingleEliminationBracket,
    bracket_matches,
    bracket_sides,
    bracket_winners,
    entry_key,
    reseed_bracket,
    validate_num_winners,
)

PlayoffBracket = SingleEliminationBracket | DoubleEliminationBracket | EspejoParallelBracket
SeedLock = Literal["not_started", "finished", "withdrawal", "score", "legacy"]


class ExternalEntry(NamedTuple):
    """Someone who enters the play-offs without playing the earlier stage."""

    name: str
    # On the scale of the earlier stage: group wins, or Mexicano / League points.
    score: float = 0
    # Client-side id, so teams and seed orders can name the participant before it exists.
    placeholder_id: str | None = None


Externals = list[ExternalEntry] | list[tuple[str, float]] | None


@dataclass
class PlayoffPlan:
    """A complete play-off start that has not been applied to the tournament."""

    bracket: PlayoffBracket
    double_elimination: bool = False
    # External participants: player id -> score, and player id -> the client's placeholder id.
    external_scores: dict[str, float] = field(default_factory=dict)
    placeholders: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SeedInfo:
    """What a participant is seeded by; the fields depend on the format."""

    group: str | None = None
    group_rank: int | None = None
    wins: int | None = None
    # Mexicano / League: place and points in the table.
    rank: int | None = None
    points: float | None = None
    # Direct play-off: the strength the bracket was seeded with.
    strength: float | None = None


def apply_order(teams: list[list[Player]], order: list[list[str]]) -> list[list[Player]]:
    """Return *teams* in the given order, which must name every entry exactly once."""
    by_key = {entry_key(team): team for team in teams}
    keys = [frozenset(ids) for ids in order]
    if len(keys) != len(teams) or set(keys) != set(by_key) or any(len(k) != len(i) for k, i in zip(keys, order)):
        raise ValueError("The seeding must list every play-off entry exactly once")
    return [by_key[k] for k in keys]


def compose_teams(playoff_teams: list[list[str]], players: dict[str, Player]) -> list[list[Player]]:
    """Turn hand-made teams (player ids) into bracket entries.

    Raises:
        KeyError: Unknown player.
        ValueError: An empty team, or a player in two teams.
    """
    seen: set[str] = set()
    for member_ids in playoff_teams:
        if not member_ids:
            raise ValueError("A play-off team cannot be empty")
        for pid in member_ids:
            if pid not in players:
                raise KeyError(f"Player {pid} not found in tournament")
            if pid in seen:
                raise ValueError(f"{players[pid].name} is in more than one play-off team")
            seen.add(pid)
    return [[players[pid] for pid in member_ids] for member_ids in playoff_teams]


def build_bracket(
    teams: list[list[Player]],
    *,
    double_elimination: bool = False,
    espejo: bool = False,
    num_winners: int = 1,
    third_place: bool = False,
    courts: list[Court] | None = None,
) -> PlayoffBracket:
    """Build the bracket of the chosen format from seeded *teams* (``ValueError`` on an invalid option)."""
    if num_winners != 1 and (espejo or double_elimination):
        raise ValueError("Multiple winners are only supported for single-elimination brackets")
    if third_place and double_elimination and not espejo:
        raise ValueError("A 3rd-place match is not supported for double elimination")
    if num_winners != 1 or third_place:
        validate_num_winners(len(teams), num_winners, third_place)
    if espejo:
        return EspejoParallelBracket(teams, third_place=third_place)
    if double_elimination:
        return DoubleEliminationBracket(teams, courts=courts)
    return SingleEliminationBracket(teams, num_winners=num_winners, third_place=third_place)


def check_split_options(
    *,
    advancing_player_ids: list[str] | None,
    extra_players: Externals,
    playoff_teams: list[list[str]] | None,
    double_elimination: bool | None,
    num_winners: int,
    seed_order: list[list[str]] | None,
) -> None:
    """Refuse single-bracket options in an Oro / Plata split."""
    if advancing_player_ids is not None:
        raise RuntimeError("advancing_player_ids cannot be combined with the Oro/Plata split; use oro/plata lists")
    if extra_players:
        raise RuntimeError("Use per-bracket external participants (Oro / Plata) in the split")
    if playoff_teams is not None:
        raise RuntimeError("Pre-composed playoff teams are not supported in the Oro/Plata split")
    if double_elimination:
        raise ValueError("Double elimination is not supported in the Oro/Plata split")
    if num_winners != 1:
        raise ValueError("Multiple winners are not supported in the Oro/Plata split")
    if seed_order is not None:
        raise ValueError("Use one seeding per bracket (Oro / Plata) in the split")


def check_split_side(label: str, teams: list[list[Player]], third_place: bool) -> None:
    """Validate the Oro or Plata half of a split."""
    if len(teams) < 2:
        raise RuntimeError(f"{label} bracket needs at least 2 teams (got {len(teams)})")
    if third_place:
        try:
            validate_num_winners(len(teams), 1, True)
        except ValueError as exc:
            raise ValueError(f"{label} bracket: {exc}") from exc


def check_split_players(oro_ids: list[str], plata_ids: list[str]) -> None:
    """Every player is in one of the two brackets, once."""
    if len(set(oro_ids)) != len(oro_ids) or len(set(plata_ids)) != len(plata_ids):
        raise RuntimeError("Oro/Plata player IDs must be unique")
    if set(oro_ids) & set(plata_ids):
        raise RuntimeError("A player cannot be in both the Oro and Plata brackets")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _line_up(m: Match) -> frozenset[frozenset[str]]:
    return frozenset((entry_key(m.team1), entry_key(m.team2)))


class SeedingMixin:
    """Read and edit the seeding of a tournament's bracket until its first result."""

    # Seed score of each external participant (player id -> score).  Replaced, never mutated.
    playoff_externals: dict[str, float] = {}
    withdrawals: dict[str, wd.WithdrawalRecord]

    # ── What a format provides ───────────────────────────────────────────────

    def _seeding_bracket(self) -> PlayoffBracket | None:
        return self.playoff_bracket  # type: ignore[attr-defined]

    def _install_bracket(self, bracket: PlayoffBracket) -> None:
        """Put a new bracket in place and assign its courts."""
        raise NotImplementedError

    def _standings_rows(self) -> list[dict]:
        """The table the play-offs are seeded from."""
        return []

    def seed_info(self) -> dict[str, SeedInfo]:
        """Earlier result of every participant; someone who is missing here is external."""
        raise NotImplementedError

    # ── Shared ───────────────────────────────────────────────────────────────

    def standings_token(self) -> str:
        """Digest of the standings, to notice that a seeding was made from older ones."""
        return _digest(json.dumps(self._standings_rows(), sort_keys=True, default=str))

    def seeding_lock_reason(self) -> SeedLock | None:
        """Why the play-off seeding cannot be edited now, or ``None`` while it can.

        It stays editable until the first play-off score.  Automatic byes have
        no score and matches go on court by themselves, so neither locks it.
        """
        bracket = self._seeding_bracket()
        if bracket is None:
            return "not_started"
        if bracket_winners(bracket) is not None:
            return "finished"
        if getattr(bracket, "super_final_enabled", False):
            return "legacy"
        if wd.has_forfeits(self.withdrawals):
            return "withdrawal"
        if any(m.score is not None or m.walkover or m.format_review for m in bracket_matches(bracket)):
            return "score"
        return None

    def seeding_revision(self) -> str:
        """Changes with every rebuilt bracket (its match ids are new)."""
        bracket = self._seeding_bracket()
        return _digest(",".join(m.id for m in bracket_matches(bracket))) if bracket is not None else ""

    def reseed_playoffs(self, sides: dict[str, list[list[str]]], expected_revision: str) -> list[Match]:
        """Reorder the bracket entries before the first play-off result.

        Args:
            sides: New order per bracket: ``main``, or ``oro`` and ``plata``
                for a split.  Entries are member-id lists, best seed first.
            expected_revision: :meth:`seeding_revision` the order was made from.

        Returns:
            Matches ready to play whose two entries did not face each other before.

        Raises:
            SeedingBlocked: A result exists, or the seeding changed meanwhile.
            ValueError: The order does not name every entry exactly once.
        """
        bracket = self._seeding_bracket()
        if bracket is None or self.seeding_lock_reason() is not None:
            raise SeedingBlocked("The seeding can only be changed before the first play-off result")
        if expected_revision != self.seeding_revision():
            raise SeedingBlocked("The seeding was changed in the meantime; review it again")
        current = {name: side.original_teams for name, side in bracket_sides(bracket).items()}
        if set(sides) != set(current):
            raise ValueError("The seeding must cover every play-off bracket")
        new_sides = {name: apply_order(teams, sides[name]) for name, teams in current.items()}
        if all([entry_key(t) for t in new_sides[n]] == [entry_key(t) for t in current[n]] for n in current):
            return []
        before = {_line_up(m) for m in bracket_matches(bracket) if m.team1 and m.team2}
        rebuilt = reseed_bracket(bracket, new_sides)
        self._install_bracket(rebuilt)
        return [m for m in rebuilt.pending_matches() if _line_up(m) not in before]
