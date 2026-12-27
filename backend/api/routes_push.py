"""
Push notification API routes.

Endpoints for managing push subscriptions and exposing the VAPID public key
to the frontend.  All subscription endpoints require player authentication.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth.deps import PlayerIdentity, ProfileIdentity, get_current_player, get_current_profile
from .push import (
    get_vapid_public_key,
    is_push_available,
    remove_profile_subscription,
    remove_subscription,
    save_profile_subscription,
    save_subscription,
)

router = APIRouter(prefix="/api/tournaments", tags=["push"])
profile_router = APIRouter(prefix="/api/player-profile/push", tags=["push"])


# ────────────────────────────────────────────────────────────────────────────
# Schemas
# ────────────────────────────────────────────────────────────────────────────


class PushSubscriptionKeys(BaseModel):
    """The encryption keys from a PushSubscription."""

    p256dh: str = Field(max_length=256)
    auth: str = Field(max_length=256)


class PushSubscriptionRequest(BaseModel):
    """A browser PushSubscription object, as serialized by ``JSON.stringify()``."""

    # The server POSTs to this URL, so a plain-http (or internal plain-http) address is refused.
    endpoint: str = Field(max_length=2048, pattern=r"^https://")
    keys: PushSubscriptionKeys


class PushUnsubscribeRequest(BaseModel):
    """The browser whose notifications go off."""

    endpoint: str


# ────────────────────────────────────────────────────────────────────────────
# Routes
# ────────────────────────────────────────────────────────────────────────────


@router.get("/{tid}/push/vapid-key")
async def get_vapid_key(tid: str) -> dict:
    """Return the VAPID public key for this server (needed by the browser to subscribe).

    Does not require authentication — the public key is not secret.
    """
    key = get_vapid_public_key()
    if not key:
        raise HTTPException(503, "Push notifications are not available")
    return {"public_key": key}


@router.post("/{tid}/push/subscribe")
async def subscribe_push(
    tid: str,
    req: PushSubscriptionRequest,
    player: PlayerIdentity = Depends(get_current_player),
) -> dict:
    """Register a push subscription for the authenticated player.

    The browser calls this after ``PushManager.subscribe()`` succeeds.
    """
    if player is None or player.tournament_id != tid:
        raise HTTPException(403, "Player authentication required")
    if not is_push_available():
        raise HTTPException(503, "Push notifications are not available")

    save_subscription(
        tournament_id=tid,
        player_id=player.player_id,
        subscription_info=req.model_dump(),
    )
    return {"ok": True}


@router.post("/{tid}/push/unsubscribe")
async def unsubscribe_push(
    tid: str,
    player: PlayerIdentity = Depends(get_current_player),
) -> dict:
    """Remove the push subscription for the authenticated player."""
    if player is None or player.tournament_id != tid:
        raise HTTPException(403, "Player authentication required")

    remove_subscription(tournament_id=tid, player_id=player.player_id)
    return {"ok": True}


# ────────────────────────────────────────────────────────────────────────────
# Player Hub: one switch for every event of the profile, per browser
# ────────────────────────────────────────────────────────────────────────────


@profile_router.get("/vapid-key")
async def get_hub_vapid_key() -> dict:
    """Return the VAPID public key (not secret), as the tournament route does."""
    key = get_vapid_public_key()
    if not key:
        raise HTTPException(503, "Push notifications are not available")
    return {"public_key": key}


@profile_router.post("/subscribe")
def subscribe_profile_push(
    req: PushSubscriptionRequest, identity: ProfileIdentity | None = Depends(get_current_profile)
) -> dict:
    """Turn notifications on in this browser for every event of the profile, future ones included."""
    if identity is None:
        raise HTTPException(401, "Profile authentication required")
    if not is_push_available():
        raise HTTPException(503, "Push notifications are not available")
    save_profile_subscription(identity.profile_id, req.model_dump())
    return {"ok": True}


@profile_router.post("/unsubscribe")
def unsubscribe_profile_push(
    req: PushUnsubscribeRequest, identity: ProfileIdentity | None = Depends(get_current_profile)
) -> dict:
    """Turn notifications off in this browser, for the single tournaments it subscribed to as well."""
    if identity is None:
        raise HTTPException(401, "Profile authentication required")
    remove_profile_subscription(identity.profile_id, req.endpoint)
    return {"ok": True}
