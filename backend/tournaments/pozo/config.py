"""Settings of a Pozo event."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

Unit = Literal["games", "points"]
FirstRound = Literal["random", "rating"]

MAX_ROUNDS = 100
MIN_TIME_LIMIT = 15
MAX_TIME_LIMIT = 600
MAX_SHUFFLE_EVERY = 100


class PozoConfig(BaseModel):
    """What the organizer chooses.  Build with :meth:`checked`, which refuses values with a short message."""

    model_config = ConfigDict(frozen=True)

    def __setstate__(self, state: dict) -> None:
        """Fill fields added after a config was pickled with their defaults."""
        defaults = {name: f.default for name, f in type(self).model_fields.items() if not f.is_required()}
        # pydantic's own __setstate__ also restores __pydantic_private__/__pydantic_extra__;
        # without them the loaded config cannot be pickled again (the next save fails).
        super().__setstate__({**state, "__dict__": {**defaults, **state.get("__dict__", {})}})

    unit: Unit = "games"
    num_rounds: int = 8  # 0 = rolling
    time_limit_minutes: int | None = None
    shuffle_every: int = 1  # rounds a pair stays together; 0 = always

    @classmethod
    def checked(cls, *, unit: str, num_rounds: int, time_limit_minutes: int | None, shuffle_every: int) -> PozoConfig:
        """Validate and build.

        Raises:
            ValueError: A value is out of range.
        """
        if unit not in ("games", "points"):
            raise ValueError("Score in games or points")
        if not 0 <= num_rounds <= MAX_ROUNDS:
            raise ValueError("Rounds must be between 0 and 100")
        if time_limit_minutes is not None and not MIN_TIME_LIMIT <= time_limit_minutes <= MAX_TIME_LIMIT:
            raise ValueError("Total time must be between 15 and 600 minutes")
        if not 0 <= shuffle_every <= MAX_SHUFFLE_EVERY:
            raise ValueError("The partner interval must be between 0 and 100 rounds")
        return cls(unit=unit, num_rounds=num_rounds, time_limit_minutes=time_limit_minutes, shuffle_every=shuffle_every)


class PozoSettingsPatch(BaseModel):
    """A settings change: only the fields that were set apply (``time_limit_minutes=None`` removes the limit)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: Unit | None = None
    num_rounds: int | None = None
    time_limit_minutes: int | None = None
    shuffle_every: int | None = None
