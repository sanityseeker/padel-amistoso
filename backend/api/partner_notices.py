"""
Messages of partner sign-up: push to a linked Hub profile, else email.

Call after the transaction that produced the notices. An address typed by somebody else is
never used: a partner who has not signed up gets nothing from the server.
"""

from __future__ import annotations

import logging

from fastapi import HTTPException

from ..email import is_valid_email, partner_text, render_partner_email, send_email_background
from .db import get_db
from .partner_store import PartnerNotice
from .push import send_push_to_profile
from .rate_limit import BoundedRateLimiter
from .schemas import EmailSettings

logger = logging.getLogger(__name__)

# Per recipient, so that naming and removing in a loop cannot fill somebody's inbox.
_notice_limiter = BoundedRateLimiter(max_attempts=5, window_seconds=3600, max_tracked_ips=4096)


def send_partner_notices(reg: dict, es: EmailSettings, notices: list[PartnerNotice]) -> None:
    """Send each notice to its player. Never raises; over the limit the message is skipped."""
    for notice in notices:
        try:
            _send(reg, es, notice)
        except Exception:  # noqa: BLE001 - a message must never fail the action that caused it
            logger.exception("Failed to send a partner message in lobby %s", reg["id"])


def _send(reg: dict, es: EmailSettings, notice: PartnerNotice) -> None:
    with get_db() as conn:
        row = conn.execute(
            """SELECT player_name, email, lang, profile_id, token FROM registrants
               WHERE registration_id = ? AND player_id = ?""",
            (reg["id"], notice.player_id),
        ).fetchone()
    if row is None:
        return
    key = f"{reg['id']}:{notice.player_id}"
    try:
        _notice_limiter.check(key, "limit")
    except HTTPException:
        return
    _notice_limiter.record(key)

    lang = row["lang"] or "en"
    pushed = bool(row["profile_id"]) and send_push_to_profile(
        row["profile_id"],
        title=reg["name"],
        body=partner_text(notice.kind, notice.other_name, lang),
        url=f"/register/{reg.get('alias') or reg['id']}",
        tag=f"{reg['id']}-partner",
    )
    email = row["email"] or ""
    if pushed or not is_valid_email(email):
        return
    subject, body = render_partner_email(
        kind=notice.kind,
        lobby_name=reg["name"],
        player_name=row["player_name"],
        other_name=notice.other_name,
        token=row["token"],
        lobby_alias=reg.get("alias"),
        lobby_id=reg["id"],
        reply_to=es.reply_to,
        lang=lang,
    )
    send_email_background(email, subject, body, sender_name=es.sender_name, reply_to=es.reply_to)
