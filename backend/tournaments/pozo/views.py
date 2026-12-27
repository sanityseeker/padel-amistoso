"""What the Pozo engine reports about rounds and results.  All of it is derived, none is stored."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

Move = Literal["up", "down", "stay", "new", "back"]


class PathStep(BaseModel):
    """One round of one entry, as the player's history shows it."""

    model_config = ConfigDict(frozen=True)

    round: int
    position: int | None = None  # None: rested
    result: Literal["win", "loss", "rest"] | None = None  # None: not scored yet
    partner: str | None = None
    partner_id: str | None = None
    score: tuple[int, int] | None = None  # own side first
    walkover: bool = False


class PlayerRound(BaseModel):
    """How one entry arrived on its court."""

    model_config = ConfigDict(frozen=True)

    position: int  # 1 = top court
    from_position: int | None = None
    move: Move | None = None  # None: first round
    partner_id: str | None = None
    new_partner: bool = False  # not the partner of this player's previous match


class RoundInfo(BaseModel):
    """One round: who came from where, and who rests."""

    model_config = ConfigDict(frozen=True)

    round_number: int = 0
    shuffled: bool = False
    next_round_shuffled: bool = False
    players: dict[str, PlayerRound] = {}
    resting: list[str] = []
    return_position: int | None = None  # the court the resting entries come back to


class RecordOutcome(BaseModel):
    """What a result changed."""

    model_config = ConfigDict(frozen=True)

    winner_changed: bool = False
    # The next round was drawn from the old winner and has no score yet.
    next_round_can_be_redrawn: bool = False


class FinalPlace(BaseModel):
    """One line of the result of a finished event: the entries that hold a place together."""

    model_config = ConfigDict(frozen=True)

    place: int
    player_ids: list[str]
    names: list[str]
