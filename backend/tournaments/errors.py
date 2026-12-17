"""Shared tournament-engine exceptions."""

from __future__ import annotations


class MatchClearBlocked(ValueError):
    """Raised when a match result cannot be cleared because later state depends on it."""


class WithdrawalBlocked(ValueError):
    """Raised when a participant cannot be withdrawn (or a withdrawal cannot be undone) right now."""


class SeedingBlocked(ValueError):
    """Raised when the play-off seeding can no longer (or not from this stale view) be edited."""
