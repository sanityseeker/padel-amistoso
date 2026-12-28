"""Organizer alert settings and the push subscription of an organizer's browser."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from ..auth.deps import get_current_user
from ..auth.models import User
from .organizer_alerts import OrganizerAlertSettings, get_settings, save_settings
from .push import (
    get_vapid_public_key,
    has_organizer_subscription,
    is_push_available,
    remove_organizer_subscription,
    save_organizer_subscription,
)
from .routes_push import PushSubscriptionRequest, PushUnsubscribeRequest
from .schemas import EmailLang

router = APIRouter(prefix="/api/organizer/alerts", tags=["organizer-alerts"])


class OrganizerAlertsOut(BaseModel):
    push_available: bool
    alerts: OrganizerAlertSettings


class OrganizerAlertsPatch(BaseModel):
    """Only the switches to change."""

    model_config = ConfigDict(extra="forbid")

    score_disputed: bool | None = None
    signup: bool | None = None
    signup_cancelled: bool | None = None
    payment_reported: bool | None = None
    league_unavailable: bool | None = None


class OrganizerSubscribeRequest(PushSubscriptionRequest):
    lang: EmailLang = "en"


def _out(username: str) -> OrganizerAlertsOut:
    return OrganizerAlertsOut(push_available=is_push_available(), alerts=get_settings(username))


@router.get("", response_model=OrganizerAlertsOut)
def get_alerts(user: User = Depends(get_current_user)) -> OrganizerAlertsOut:
    return _out(user.username)


@router.patch("", response_model=OrganizerAlertsOut)
def update_alerts(req: OrganizerAlertsPatch, user: User = Depends(get_current_user)) -> OrganizerAlertsOut:
    save_settings(user.username, req.model_dump(exclude_none=True))
    return _out(user.username)


@router.get("/vapid-key")
def get_vapid_key(user: User = Depends(get_current_user)) -> dict:
    key = get_vapid_public_key()
    if not key:
        raise HTTPException(503, "Push notifications are not available")
    return {"public_key": key}


@router.post("/subscribe")
def subscribe(req: OrganizerSubscribeRequest, user: User = Depends(get_current_user)) -> dict:
    """This browser gets the alerts of the signed-in organizer."""
    if not is_push_available():
        raise HTTPException(503, "Push notifications are not available")
    save_organizer_subscription(user.username, req.model_dump(exclude={"lang"}), req.lang)
    return {"ok": True}


@router.post("/unsubscribe")
def unsubscribe(req: PushUnsubscribeRequest, user: User = Depends(get_current_user)) -> dict:
    remove_organizer_subscription(user.username, req.endpoint)
    return {"ok": True}


@router.post("/device")
def device(req: PushUnsubscribeRequest, user: User = Depends(get_current_user)) -> dict:
    """Whether this browser gets the alerts of the signed-in organizer."""
    return {"on": has_organizer_subscription(user.username, req.endpoint)}
