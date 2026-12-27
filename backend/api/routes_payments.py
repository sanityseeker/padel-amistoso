"""
Player payment tracking routes (phase 1).

Four audiences share the same ``registrant_payments`` rows:

- **Editors** (JWT admin/organizer accounts): fee settings, the per-participant
  payments table, "mark paid" style status changes and reminder emails — on
  both registration lobbies and tournaments.
- **Players on the registration page** (passphrase / token, same auth as the
  ``player-answers`` route): "I've paid" self-report.
- **Player Hub profiles** (profile JWT): open payments (unpaid / reported /
  refund due) across every lobby and tournament linked to the profile, one
  entry in any status by key, and the same self-report.
- **Tournament players** (tournament player JWT from ``/{tid}/player-auth``):
  their *own* row only, the teammates they may also pay for (id and name) and
  the same self-report. The identity comes from the token alone; an admin JWT
  or a token of another tournament is never accepted.

Nothing here is ever reachable from ``/public`` endpoints, TV views or share
exports — see ``tests/test_payments.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth.deps import PlayerIdentity, ProfileIdentity, get_current_player, get_current_profile, get_current_user
from ..auth.models import User
from ..email import (
    is_configured as email_is_configured,
    is_valid_email,
    render_organizer_message_email,
    render_tournament_message_email,
)
from . import payments_store as store
from . import player_secret_store as _pss
from .db import get_db
from .organizer_alerts import notify_payment_reported
from .player_delivery import (
    DeliveryCounts,
    PlayerDelivery,
    any_channel_configured,
    clip_push,
    ensure_can_send,
    hub_lobby_url,
)
from .push import get_profile_subscriptions, is_push_available, send_push_to_profile
from .push_events import notify_lobby_payment_confirmed, notify_payment_confirmed
from .helpers import _require_editor_access
from .player_secret_store import lookup_registrant_by_passphrase, lookup_registrant_by_token
from .routes_crud import _get_email_settings as _get_tournament_email_settings
from .routes_registration import (
    _client_ip,
    _email_send_rate_limiter,
    _get_reg_email_settings,
    _get_registrants,
    _get_registration,
    _public_passphrase_rate_limiter,
    _require_registration_editor,
    _send_emails_bounded,
)
from .schemas import (
    HubPaymentOut,
    HubPaymentReportIn,
    PayableTeammateOut,
    PaymentInfoOut,
    PaymentPatchIn,
    PaymentRowOut,
    PaymentSettings,
    PaymentSettingsPatch,
    PaymentsListOut,
    PlayerPaymentAuthIn,
    PlayerPaymentReportIn,
    RemindUnpaidIn,
    RemindUnpaidOut,
)
from .state import _tournaments

router = APIRouter(tags=["payments"])


# ────────────────────────────────────────────────────────────────────────────
# Shared helpers
# ────────────────────────────────────────────────────────────────────────────


def _tournament_or_404(tid: str) -> dict:
    data = _tournaments.get(tid)
    if data is None:
        raise HTTPException(404, "Tournament not found")
    return data


def _tournament_participants(tid: str) -> list[store.Participant]:
    """Players of a tournament from ``player_secrets`` (lang included for reminder emails).

    Reads the table directly — the cached ``get_secrets_for_tournament`` is the
    fallback for tournaments whose secrets were never persisted (test doubles).
    """
    with get_db() as conn:
        rows = conn.execute(
            "SELECT player_id, player_name, email, token, lang FROM player_secrets WHERE tournament_id = ?",
            (tid,),
        ).fetchall()
    if rows:
        return [
            store.Participant(
                player_id=r["player_id"],
                player_name=r["player_name"] or "",
                email=r["email"] or "",
                token=r["token"] or "",
                lang=r["lang"] or "en",
            )
            for r in rows
        ]
    secrets = _pss.get_secrets_for_tournament(tid)
    return [
        store.Participant(
            player_id=pid,
            player_name=info.get("name", ""),
            email=info.get("email", "") or "",
            token=info.get("token", ""),
            lang=info.get("lang", "en"),
        )
        for pid, info in secrets.items()
    ]


def _registration_participants(reg_id: str) -> list[store.Participant]:
    """Registrants who owe the lobby fee: those passing the participant filter."""
    eligible = store.lobby_eligible_ids(reg_id)
    return [
        store.Participant(player_id=r["player_id"], player_name=r["player_name"] or "", email=r.get("email", "") or "")
        for r in _get_registrants(reg_id)
        if r["player_id"] in eligible
    ]


def _apply_settings_patch(current: PaymentSettings, req: PaymentSettingsPatch) -> PaymentSettings:
    merged = {**current.model_dump(), **req.model_dump(exclude_none=True)}
    if "due_at" in req.model_fields_set:
        merged["due_at"] = req.due_at or None  # an explicit null clears the date
    merged["currency"] = str(merged["currency"]).upper()
    return PaymentSettings(**merged)


def _resolve_registrant(reg_id: str, passphrase: str | None, token: str | None) -> dict:
    if passphrase and token:
        raise HTTPException(400, "Provide either passphrase or token, not both")
    if not passphrase and not token:
        raise HTTPException(400, "Provide passphrase or token")
    result = (
        lookup_registrant_by_passphrase(reg_id, passphrase) if passphrase else lookup_registrant_by_token(reg_id, token)  # type: ignore[arg-type]
    )
    if result is None:
        raise HTTPException(401, "Passphrase or token not found")
    return result


# ────────────────────────────────────────────────────────────────────────────
# Settings — registrations
# ────────────────────────────────────────────────────────────────────────────


@router.get("/api/registrations/{rid}/payment-settings", response_model=PaymentSettings)
def get_registration_payment_settings(rid: str, user: User = Depends(get_current_user)) -> PaymentSettings:
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    return store.get_registration_payment_settings(reg)


@router.patch("/api/registrations/{rid}/payment-settings", response_model=PaymentSettings)
async def update_registration_payment_settings(
    rid: str, req: PaymentSettingsPatch, user: User = Depends(get_current_user)
) -> PaymentSettings:
    """Partially update lobby fee settings (only supplied fields change)."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    updated = _apply_settings_patch(store.get_registration_payment_settings(reg), req)
    store.set_registration_payment_settings(reg["id"], updated)
    return updated


# ────────────────────────────────────────────────────────────────────────────
# Settings — tournaments
# ────────────────────────────────────────────────────────────────────────────


@router.get("/api/tournaments/{tid}/payment-settings", response_model=PaymentSettings)
def get_tournament_payment_settings(tid: str, user: User = Depends(get_current_user)) -> PaymentSettings:
    _require_editor_access(tid, user)
    return store.get_tournament_payment_settings(tid)


@router.patch("/api/tournaments/{tid}/payment-settings", response_model=PaymentSettings)
async def update_tournament_payment_settings(
    tid: str, req: PaymentSettingsPatch, user: User = Depends(get_current_user)
) -> PaymentSettings:
    _require_editor_access(tid, user)
    updated = _apply_settings_patch(store.get_tournament_payment_settings(tid), req)
    store.set_tournament_payment_settings(tid, updated)
    return updated


# ────────────────────────────────────────────────────────────────────────────
# Editor listings + status changes
# ────────────────────────────────────────────────────────────────────────────


@router.get("/api/registrations/{rid}/payments", response_model=PaymentsListOut)
def list_registration_payments(rid: str, user: User = Depends(get_current_user)) -> PaymentsListOut:
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    return store.build_listing(
        "registration",
        reg["id"],
        entity_name=reg["name"],
        participants=_registration_participants(reg["id"]),
        settings=store.get_registration_payment_settings(reg),
    )


@router.get("/api/tournaments/{tid}/payments", response_model=PaymentsListOut)
def list_tournament_payments(tid: str, user: User = Depends(get_current_user)) -> PaymentsListOut:
    _require_editor_access(tid, user)
    data = _tournament_or_404(tid)
    return store.build_listing(
        "tournament",
        tid,
        entity_name=data["name"],
        participants=_tournament_participants(tid),
    )


def _patch_payment(
    kind: store.EntityKind,
    entity_id: str,
    entity_name: str,
    participants: list[store.Participant],
    player_id: str,
    req: PaymentPatchIn,
    actor: str,
) -> PaymentRowOut:
    by_id = {p.player_id: p for p in participants}
    participant = by_id.get(player_id)
    if participant is None and store.effective_row(kind, entity_id, player_id) is None:
        raise HTTPException(404, "Player not found")
    settings = store.get_settings(kind, entity_id)
    # A tournament player whose fee sits in the shared lobby row updates that row (never a second one).
    target = store.resolve_target(kind, entity_id, player_id)
    row = store.set_status(
        target.kind,
        target.entity_id,
        player_id,
        status=req.status,
        actor=actor,
        player_name=participant.player_name if participant else None,
        email=participant.email if participant else None,
        amount_cents=req.amount_cents,
        method=req.method,
        note=req.note,
        settings=settings,
    )
    listing = store.build_listing(
        kind,
        entity_id,
        entity_name=entity_name,
        participants=participants,
        settings=settings,
    )
    for out in listing.rows:
        if out.player_id == player_id:
            return out
    # Unreachable in practice: the row was just written.
    return PaymentRowOut(
        id=row.id,
        player_id=player_id,
        player_name=row.player_name or "",
        status=row.status,
        amount_cents=row.amount_cents or settings.fee_cents,
        currency=row.currency or settings.currency,
        concept=store.make_concept(entity_name, row.player_name or ""),
    )


def _just_paid(before: store.PaymentRecord | None, after: PaymentRowOut) -> bool:
    """The organizer has just marked the fee as paid (not an edit of a row that already was)."""
    return after.status == "paid" and (before is None or before.status != "paid")


@router.patch("/api/registrations/{rid}/payments/{player_id}", response_model=PaymentRowOut)
async def patch_registration_payment(
    rid: str, player_id: str, req: PaymentPatchIn, user: User = Depends(get_current_user)
) -> PaymentRowOut:
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    before = store.effective_row("registration", reg["id"], player_id)
    out = _patch_payment(
        "registration",
        reg["id"],
        reg["name"],
        _registration_participants(reg["id"]),
        player_id,
        req,
        user.username,
    )
    if _just_paid(before, out):
        registrant = next((r for r in _get_registrants(reg["id"]) if r["player_id"] == player_id), None)
        if registrant and registrant.get("profile_id"):
            notify_lobby_payment_confirmed(
                reg["id"], reg["name"], registrant["profile_id"], registrant.get("lang") or "en"
            )
    return out


@router.patch("/api/tournaments/{tid}/payments/{player_id}", response_model=PaymentRowOut)
async def patch_tournament_payment(
    tid: str, player_id: str, req: PaymentPatchIn, user: User = Depends(get_current_user)
) -> PaymentRowOut:
    _require_editor_access(tid, user)
    data = _tournament_or_404(tid)
    before = store.effective_row("tournament", tid, player_id)
    out = _patch_payment(
        "tournament",
        tid,
        data["name"],
        _tournament_participants(tid),
        player_id,
        req,
        user.username,
    )
    if _just_paid(before, out):
        notify_payment_confirmed(tid, data, player_id)
    return out


# ────────────────────────────────────────────────────────────────────────────
# Reminders
# ────────────────────────────────────────────────────────────────────────────


def _pending_rows(listing: PaymentsListOut) -> list[PaymentRowOut]:
    return [r for r in listing.rows if r.status == "unpaid"]


RowFilter = Callable[[PaymentRowOut], bool]
"""Keeps a pending row of a reminder run; called last, only for a player who can be reached."""


def _outcome(counts: DeliveryCounts, unreachable: list[str]) -> RemindUnpaidOut:
    return RemindUnpaidOut(
        sent=counts.sent,
        pushed=counts.pushed,
        failed=counts.failed,
        skipped=len(unreachable),
        unreachable=unreachable,
    )


async def remind_lobby(reg: dict, req: RemindUnpaidIn | None = None, keep: RowFilter | None = None) -> RemindUnpaidOut:
    """Send the unpaid players of a lobby the amount, methods and concept.

    By email, and as a notification to Hub players who have them on.
    """
    reg_id = reg["id"]
    settings = store.get_registration_payment_settings(reg)
    registrants = {r["player_id"]: r for r in _get_registrants(reg_id)}
    listing = store.build_listing(
        "registration",
        reg_id,
        entity_name=reg["name"],
        participants=_registration_participants(reg_id),
        settings=settings,
    )
    es = _get_reg_email_settings(reg)
    mail_on = email_is_configured()
    counts = DeliveryCounts()
    jobs: list[tuple[str, str, str]] = []
    unreachable: list[str] = []
    for row in _pending_rows(listing):
        registrant = registrants.get(row.player_id)
        email = (registrant or {}).get("email") or row.email
        by_email = mail_on and bool(email) and is_valid_email(email)
        profile_id = (registrant or {}).get("profile_id")
        by_push = bool(profile_id) and is_push_available() and bool(get_profile_subscriptions(profile_id))
        if not registrant or not (by_email or by_push):
            unreachable.append(row.player_name)
            continue
        if keep and not keep(row):
            continue
        lang = registrant.get("lang") or "en"
        message = (req.message if req and req.message else None) or store.reminder_message(
            settings, concept=row.concept, entity_name=reg["name"], lang=lang
        )
        if by_push:
            send_push_to_profile(
                profile_id,
                title=reg["name"],
                body=clip_push(message),
                url=hub_lobby_url(reg_id),
                tag=f"{reg_id}-payment-reminder",
            )
            counts.pushed += 1
        if not by_email:
            continue
        subject, body = render_organizer_message_email(
            lobby_name=reg["name"],
            player_name=row.player_name,
            message=message,
            token=registrant["token"],
            lobby_alias=reg.get("alias"),
            lobby_id=reg_id,
            reply_to=es.reply_to,
            lang=lang,
        )
        if req and req.subject:
            subject = req.subject
        jobs.append((email, subject, body))
    if jobs:
        counts.sent, counts.failed = await _send_emails_bounded(jobs, es)
    return _outcome(counts, unreachable)


async def remind_tournament(
    tid: str, data: dict, req: RemindUnpaidIn | None = None, keep: RowFilter | None = None
) -> RemindUnpaidOut:
    """Send the unpaid players of a tournament a reminder, by its ``payment_reminder`` method."""
    settings = store.get_tournament_payment_settings(tid)
    participants = _tournament_participants(tid)
    by_id = {p.player_id: p for p in participants}
    listing = store.build_listing(
        "tournament",
        tid,
        entity_name=data["name"],
        participants=participants,
        settings=settings,
    )
    es = _get_tournament_email_settings(tid)
    ensure_can_send(es.methods.payment_reminder)
    delivery = PlayerDelivery(tid, data, es, es.methods.payment_reminder)
    unreachable: list[str] = []
    for row in _pending_rows(listing):
        info = by_id.get(row.player_id)
        email = (info.email if info else "") or row.email or ""
        if not info or not delivery.reachable(row.player_id, email):
            unreachable.append(row.player_name)
            continue
        if keep and not keep(row):
            continue
        lang = info.lang
        message = (req.message if req and req.message else None) or store.reminder_message(
            settings, concept=row.concept, entity_name=data["name"], lang=lang
        )
        await delivery.deliver(
            row.player_id,
            email,
            render_email=lambda info=info, row=row, message=message, lang=lang: render_tournament_message_email(
                tournament_name=data["name"],
                player_name=row.player_name,
                message=message,
                token=info.token,
                tournament_id=tid,
                tournament_alias=data.get("alias"),
                reply_to=es.reply_to,
                lang=lang,
            ),
            push_body=lambda message=message: message,
            tag=f"{tid}-payment-reminder",
            subject=req.subject if req and req.subject else None,
        )
    return _outcome(delivery.counts, unreachable)


@router.post("/api/registrations/{rid}/payments/remind-unpaid", response_model=RemindUnpaidOut)
async def remind_unpaid_registration(
    rid: str,
    request: Request,
    req: RemindUnpaidIn | None = None,
    user: User = Depends(get_current_user),
) -> RemindUnpaidOut:
    """Remind every unpaid registrant. A player who reported the payment waits for the organizer."""
    if not (email_is_configured() or is_push_available()):
        raise HTTPException(400, "Email is not configured on this server")
    client_ip = _client_ip(request)
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    if store.get_registration_payment_settings(reg).fee_cents <= 0:
        raise HTTPException(400, "No fee configured for this lobby")
    return await remind_lobby(reg, req)


@router.post("/api/tournaments/{tid}/payments/remind-unpaid", response_model=RemindUnpaidOut)
async def remind_unpaid_tournament(
    tid: str,
    request: Request,
    req: RemindUnpaidIn | None = None,
    user: User = Depends(get_current_user),
) -> RemindUnpaidOut:
    if not any_channel_configured():
        raise HTTPException(400, "Email is not configured on this server")
    client_ip = _client_ip(request)
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    _require_editor_access(tid, user)
    data = _tournament_or_404(tid)
    if store.get_tournament_payment_settings(tid).fee_cents <= 0:
        raise HTTPException(400, "No fee configured for this tournament")
    return await remind_tournament(tid, data, req)


# ────────────────────────────────────────────────────────────────────────────
# Player self-report (registration page)
# ────────────────────────────────────────────────────────────────────────────


@router.post("/api/registrations/{rid}/player-payment-report", response_model=PaymentInfoOut)
async def player_payment_report(rid: str, req: PlayerPaymentReportIn, request: Request) -> PaymentInfoOut:
    """ "I've paid": ``unpaid`` -> ``reported``. Never downgrades a confirmed row."""
    client_ip = _client_ip(request)
    _public_passphrase_rate_limiter.check(client_ip, "Too many attempts — try again later")
    _public_passphrase_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    reg_id = reg["id"]
    settings = store.get_registration_payment_settings(reg)
    if settings.fee_cents <= 0:
        raise HTTPException(400, "No fee configured for this lobby")
    registrant = _resolve_registrant(reg_id, req.passphrase, req.token)
    email = next((r.get("email") for r in _get_registrants(reg_id) if r["player_id"] == registrant["player_id"]), "")
    _report(
        "registration",
        reg_id,
        store.Participant(
            player_id=registrant["player_id"], player_name=registrant["player_name"] or "", email=email or ""
        ),
        req,
    )
    info = store.player_payment_info(
        "registration",
        reg_id,
        entity_name=reg["name"],
        player_id=registrant["player_id"],
        player_name=registrant["player_name"],
        settings=settings,
    )
    if info is None:  # pragma: no cover — fee > 0 was checked above
        raise HTTPException(400, "No fee configured for this lobby")
    return info


@router.post("/api/registrations/{rid}/player-payment-teammates", response_model=list[PayableTeammateOut])
async def player_payment_teammates(rid: str, req: PlayerPaymentAuthIn, request: Request) -> list[PayableTeammateOut]:
    """Players of this lobby the caller may also report a payment for (same auth as the report)."""
    client_ip = _client_ip(request)
    _public_passphrase_rate_limiter.check(client_ip, "Too many attempts — try again later")
    _public_passphrase_rate_limiter.record(client_ip)
    reg = _get_registration(rid)
    registrant = _resolve_registrant(reg["id"], req.passphrase, req.token)
    return store.payable_teammates("registration", reg["id"], registrant["player_id"])


# ────────────────────────────────────────────────────────────────────────────
# Tournament player (player JWT)
# ────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TournamentPlayerContext:
    """The tournament's state data and the participant the player token belongs to."""

    data: dict[str, Any]
    me: store.Participant


def _tournament_player(tid: str, player: PlayerIdentity | None) -> TournamentPlayerContext:
    """Tournament data and participant of the token's player; the body never names the player."""
    if not isinstance(player, PlayerIdentity):
        raise HTTPException(401, "Player authentication required")
    if player.tournament_id != tid:
        raise HTTPException(403, "Token is for a different tournament")
    data = _tournament_or_404(tid)
    me = next((p for p in _tournament_participants(tid) if p.player_id == player.player_id), None)
    if me is None:
        raise HTTPException(404, "Player not found in this tournament")
    return TournamentPlayerContext(data=data, me=me)


def _report(
    kind: store.EntityKind,
    entity_id: str,
    reporter: store.Participant,
    req: PlayerPaymentReportIn | HubPaymentReportIn | None,
) -> None:
    """Shared "I've paid" write for the registration page, the tournament page and the Hub.

    Unpaid (or missing) -> reported for the reporter and, with ``also_for``, for each selected
    teammate in one transaction; a confirmed row is never downgraded. 400 when there is no fee or
    a selected player is not payable (not in the event, already settled, withdrawn or removed).
    """
    if (
        store.get_settings(kind, entity_id).fee_cents <= 0
        and store.effective_row(kind, entity_id, reporter.player_id) is None
    ):
        raise HTTPException(400, "No fee configured")
    # Only players whose row changes to "reported" are announced to the organizers: a second click is silent.
    open_ids = [
        pid
        for pid in dict.fromkeys([reporter.player_id, *(req.also_for if req else [])])
        if (row := store.effective_row(kind, entity_id, pid)) is None or row.status == "unpaid"
    ]
    if req and req.also_for:
        try:
            store.report_payment_for_players(
                kind,
                entity_id,
                reporter,
                reference=req.reference,
                method=req.method,
                also_for=req.also_for,
            )
        except store.PayForOthersError as exc:
            raise HTTPException(400, str(exc)) from exc
    else:
        store.report_payment(
            kind,
            entity_id,
            reporter.player_id,
            player_name=reporter.player_name,
            email=reporter.email or None,
            reference=req.reference if req else None,
            method=req.method if req else None,
        )
    rows = [store.effective_row(kind, entity_id, pid) for pid in open_ids]
    notify_payment_reported(kind, entity_id, [r.player_name or "" for r in rows if r and r.status == "reported"])


def _own_tournament_payment(tid: str, ctx: TournamentPlayerContext) -> PaymentInfoOut | None:
    return store.player_payment_info(
        "tournament",
        tid,
        entity_name=ctx.data["name"],
        player_id=ctx.me.player_id,
        player_name=ctx.me.player_name,
    )


@router.get("/api/tournaments/{tid}/player/payment", response_model=PaymentInfoOut | None)
def tournament_player_payment(
    tid: str, player: PlayerIdentity | None = Depends(get_current_player)
) -> PaymentInfoOut | None:
    """The signed-in player's own payment (any status); ``null`` when no fee and no row."""
    return _own_tournament_payment(tid, _tournament_player(tid, player))


@router.get("/api/tournaments/{tid}/player/payment/teammates", response_model=list[PayableTeammateOut])
def tournament_player_payment_teammates(
    tid: str, player: PlayerIdentity | None = Depends(get_current_player)
) -> list[PayableTeammateOut]:
    """Other players the caller may also pay for: id and name only, withdrawn and removed players left out."""
    ctx = _tournament_player(tid, player)
    return store.payable_teammates("tournament", tid, ctx.me.player_id)


@router.post("/api/tournaments/{tid}/player/payment/report", response_model=PaymentInfoOut)
def tournament_player_payment_report(
    tid: str,
    req: HubPaymentReportIn | None = None,
    player: PlayerIdentity | None = Depends(get_current_player),
) -> PaymentInfoOut:
    """ "I've paid" from the tournament page: ``unpaid`` -> ``reported``, never downgrades a confirmed row.

    No IP rate limiter: the tournament player token already authenticates the caller, and the
    passphrase limiter would lock out players sharing one venue Wi-Fi address.
    """
    ctx = _tournament_player(tid, player)
    _report("tournament", tid, ctx.me, req)
    info = _own_tournament_payment(tid, ctx)
    if info is None:  # pragma: no cover - the fee check above guarantees a row or a fee
        raise HTTPException(400, "No fee configured")
    return info


# ────────────────────────────────────────────────────────────────────────────
# Player Hub
# ────────────────────────────────────────────────────────────────────────────


@router.get("/api/player-profile/payments", response_model=list[HubPaymentOut])
def hub_list_payments(identity: ProfileIdentity | None = Depends(get_current_profile)) -> list[HubPaymentOut]:
    """Open payments (unpaid / reported / refund due) across the profile's lobbies and tournaments."""
    if identity is None:
        raise HTTPException(401, "Profile authentication required")
    return store.hub_payments_for_profile(identity.profile_id)


def _owned_hub_entry(identity: ProfileIdentity | None, key: str) -> tuple[store.EntityKind, str, str, dict]:
    if identity is None:
        raise HTTPException(401, "Profile authentication required")
    parsed = store.parse_hub_key(key)
    if parsed is None:
        raise HTTPException(400, "Invalid payment key")
    kind, entity_id, player_id = parsed
    owned = next(
        (
            p
            for p in store.profile_participations(identity.profile_id)
            if p["kind"] == kind and p["entity_id"] == entity_id and p["player_id"] == player_id
        ),
        None,
    )
    if owned is None:
        raise HTTPException(404, "Payment not found")
    return kind, entity_id, player_id, owned


@router.get("/api/player-profile/payments/{key}", response_model=HubPaymentOut)
def hub_get_payment(key: str, identity: ProfileIdentity | None = Depends(get_current_profile)) -> HubPaymentOut:
    """One of the profile's own payments in any status (paid, waived, refunded included)."""
    kind, entity_id, player_id, owned = _owned_hub_entry(identity, key)
    item = store.hub_payment_for({"kind": kind, **owned})
    if item is None:
        raise HTTPException(404, "Payment not found")
    return item


@router.get("/api/player-profile/payments/{key}/teammates", response_model=list[PayableTeammateOut])
def hub_payment_teammates(
    key: str, identity: ProfileIdentity | None = Depends(get_current_profile)
) -> list[PayableTeammateOut]:
    """Other players of the same event the profile may also report a payment for."""
    kind, entity_id, player_id, _owned = _owned_hub_entry(identity, key)
    return store.payable_teammates(kind, entity_id, player_id)


@router.post("/api/player-profile/payments/{key}/report", response_model=list[HubPaymentOut])
async def hub_report_payment(
    key: str,
    req: HubPaymentReportIn | None = None,
    identity: ProfileIdentity | None = Depends(get_current_profile),
) -> list[HubPaymentOut]:
    """Self-report from the Hub; the key must belong to one of the profile's own entries."""
    kind, entity_id, player_id, owned = _owned_hub_entry(identity, key)
    assert identity is not None
    reporter = store.Participant(
        player_id=player_id, player_name=owned.get("player_name") or "", email=owned.get("email") or ""
    )
    _report(kind, entity_id, reporter, req)
    return store.hub_payments_for_profile(identity.profile_id)
