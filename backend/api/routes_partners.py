"""
Partner sign-up routes: players name, confirm, decline and remove a partner; organizers pair.

A player proves who they are with the entry token only, never the passphrase: a token cannot be
guessed, so these routes are no second place to try passphrases. The acting player is always the
token's player; the body never names who acts.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth.deps import get_current_user
from ..auth.models import User
from .db import get_db
from .partner_store import PartnerNotice, answer_request, name_partner, partner_state, remove_partner, set_pair
from .player_secret_store import lookup_registrant_by_token
from .rate_limit import BoundedRateLimiter
from .routes_registration import (
    _client_ip,
    _get_assigned_player_ids,
    _get_registration,
    _get_registration_lock,
    _parse_tids,
    _require_registration_editor,
    _send_notices,
    partner_errors,
)
from .schemas import PartnerAnswerIn, PartnerAuthIn, PartnerNameIn, PartnerStateOut, SetPartnerRequest

router = APIRouter(prefix="/api/registrations", tags=["partners"])

# Its own limiter: the page polls, which must not use up the passphrase logins of a shared IP.
_partner_rate_limiter = BoundedRateLimiter(max_attempts=120, window_seconds=60, max_tracked_ips=4096)

_Action = Callable[[sqlite3.Connection, str, str], list[PartnerNotice]]


def _player(rid: str, token: str, request: Request) -> tuple[dict, str]:
    """The lobby (switch on) and the player id behind *token*."""
    client_ip = _client_ip(request)
    _partner_rate_limiter.check(client_ip, "Too many requests — try again later")
    _partner_rate_limiter.record(client_ip)
    reg = _get_registration(rid)
    entry = lookup_registrant_by_token(reg["id"], token)
    if entry is None:
        raise HTTPException(401, "Passphrase or token not found")
    if not reg.get("partner_signup"):
        raise HTTPException(400, "Partner sign-up is off")
    return reg, entry["player_id"]


async def _change(rid: str, token: str, request: Request, action: _Action) -> PartnerStateOut:
    """Run one player action under the lobby lock, then send its messages."""
    reg_id = _get_registration(rid)["id"]
    async with _get_registration_lock(reg_id):
        reg, player_id = _player(reg_id, token, request)
        if not reg["open"] or reg.get("archived"):
            raise HTTPException(400, "Registration is closed")
        if player_id in _get_assigned_player_ids(_parse_tids(reg.get("converted_to_tids"))):
            raise HTTPException(400, "You have already been assigned to a tournament")
        with get_db() as conn, partner_errors():
            notices = action(conn, reg_id, player_id)
            state = partner_state(conn, reg_id, player_id)
    _send_notices(reg, notices)
    return state


@router.post("/{rid}/player-partner/status", response_model=PartnerStateOut)
async def partner_status(rid: str, req: PartnerAuthIn, request: Request) -> PartnerStateOut:
    """The player's own choice and the requests for them. Works in a closed lobby too."""
    reg, player_id = _player(rid, req.token, request)
    with get_db() as conn, partner_errors():
        return partner_state(conn, reg["id"], player_id)


@router.put("/{rid}/player-partner", response_model=PartnerStateOut)
async def set_partner_name(rid: str, req: PartnerNameIn, request: Request) -> PartnerStateOut:
    def action(conn: sqlite3.Connection, reg_id: str, player_id: str) -> list[PartnerNotice]:
        return name_partner(conn, reg_id, player_id, req.partner_name)

    return await _change(rid, req.token, request, action)


@router.post("/{rid}/player-partner/answer", response_model=PartnerStateOut)
async def answer_partner_request(rid: str, req: PartnerAnswerIn, request: Request) -> PartnerStateOut:
    def action(conn: sqlite3.Connection, reg_id: str, player_id: str) -> list[PartnerNotice]:
        return answer_request(conn, reg_id, player_id, req.player_id, req.accept)

    return await _change(rid, req.token, request, action)


@router.post("/{rid}/player-partner/remove", response_model=PartnerStateOut)
async def remove_own_partner(rid: str, req: PartnerAuthIn, request: Request) -> PartnerStateOut:
    return await _change(rid, req.token, request, remove_partner)


@router.put("/{rid}/registrant/{player_id}/partner")
async def set_registrant_partner(
    rid: str, player_id: str, req: SetPartnerRequest, user: User = Depends(get_current_user)
) -> dict:
    """The organizer pairs two players, or ends a pair. No messages."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]
    async with _get_registration_lock(reg_id):
        if not _get_registration(reg_id).get("partner_signup"):
            raise HTTPException(400, "Partner sign-up is off")
        if req.partner_id == player_id:
            raise HTTPException(400, "Choose another player.")
        with get_db() as conn, partner_errors():
            set_pair(conn, reg_id, player_id, req.partner_id)
    return {"ok": True}
