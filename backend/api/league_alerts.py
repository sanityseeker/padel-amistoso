"""Organizer alerts for Mexicano League availability flags.

A player's "can't play" flag reaches the organizers in three ways: the
workspace (``/mex/status`` lists the flags and the affected matches; the SSE
version bump refreshes it), a push alert (``organizer_alerts``, with its own
switch) and, always, this email to the tournament owner and every co-editor.  Email uses the shared transport
(Resend first, SMTP backup) and never fails the request that triggered it.
"""

from __future__ import annotations

import logging

from ..email import is_valid_email, render_league_unavailable_email, send_email_background
from .organizer_alerts import tournament_organizers

logger = logging.getLogger(__name__)


def organizer_emails(tid: str, data: dict) -> list[str]:
    """Email addresses of the owner and the co-editors of *tid* (deduplicated, valid only)."""
    seen: dict[str, None] = {}
    for user in tournament_organizers(tid, data):
        email = (user.email or "").strip()
        if email and is_valid_email(email):
            seen.setdefault(email.lower(), None)
    return list(seen)


def email_organizers_unavailable(
    tid: str,
    data: dict,
    *,
    player_name: str,
    round_number: int,
    note: str,
    affected_matches: int,
) -> int:
    """Email the organizers that *player_name* can't play *round_number*.

    Sends in the background.  Never raises: any failure is logged.

    Returns:
        The number of emails scheduled.
    """
    try:
        recipients = organizer_emails(tid, data)
        if not recipients:
            return 0
        subject, body = render_league_unavailable_email(
            tournament_name=data.get("name", "Tournament"),
            player_name=player_name,
            round_number=round_number,
            note=note,
            tournament_id=tid,
            affected_matches=affected_matches,
        )
        for to in recipients:
            send_email_background(to, subject, body, sender_name=data.get("name", ""))
        return len(recipients)
    except Exception:  # noqa: BLE001 - an alert email must never fail the flag request
        logger.exception("Failed to email organizers about an unavailability flag in %s", tid)
        return 0
