"""
Open Graph tags for the links organizers send in chats: sign-up, tournament and club pages.

The tags go into the public HTML shell, which anyone with the link can read without running the
app. They carry only what the page itself shows to such a visitor: name, date, place, club name
and logo, sport, and the club's public description. Never players, counts, join codes, owners,
emails, notes, organizer texts, payment data or tokens. Every value is escaped.
"""

from __future__ import annotations

import asyncio
import html
import unicodedata
from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel

from .. import config
from ..models import Sport
from .db import get_db
from .event_time import EventDetails, format_when_short
from .routes_clubs import resolve_club_for_scope
from .state import _tournaments

PreviewKind = Literal["register", "tv", "club"]

_SITE_NAME = "Torneos Amistosos"
_DEFAULT_IMAGE = "/icon-512.png"
_CLUB_TEXT_MAX = 200
_LANGUAGES = ("en", "es", "ru")
_SPORT_NAMES: dict[str, dict[str, str]] = {
    Sport.PADEL: {"en": "Padel", "es": "Pádel", "ru": "Падел"},
    Sport.TENNIS: {"en": "Tennis", "es": "Tenis", "ru": "Теннис"},
}


class LinkPreview(BaseModel):
    """What a link preview may show."""

    title: str
    details: EventDetails | None = None
    club: str | None = None
    # A fixed description (the club page); without it one is built from date, place and club.
    text: str | None = None
    sport: str | None = None
    image_path: str = _DEFAULT_IMAGE
    listed: bool = True


def preview_language(accept_language: str | None) -> str:
    """The first of es, ru or en that the ``Accept-Language`` header asks for; else en."""
    choices: list[tuple[float, int, str]] = []
    for position, part in enumerate((accept_language or "").split(",")):
        tag, _, params = part.partition(";")
        language = tag.strip().lower().split("-")[0]
        quality = 1.0
        if params.strip().startswith("q="):
            try:
                quality = float(params.strip()[2:])
            except ValueError:
                quality = 0.0
        if language in _LANGUAGES and quality > 0:
            choices.append((-quality, position, language))
    return min(choices)[2] if choices else "en"


def _clean(text: str) -> str:
    """One line without control characters."""
    return "".join(c for c in " ".join(text.split()) if unicodedata.category(c) not in ("Cc", "Cs"))


def _meta(attribute: str, key: str, value: str) -> str:
    """The only place a tag is built: *value* is always cleaned and escaped."""
    return f'<meta {attribute}="{key}" content="{html.escape(_clean(value), quote=True)}">'


def _branding(community_id: str, club_id: str | None) -> tuple[str | None, str]:
    """Club name and preview image of an event."""
    club = resolve_club_for_scope(community_id, club_id)
    if club is None:
        return None, _DEFAULT_IMAGE
    return club.name, f"/api/clubs/{club.id}/logo" if club.has_logo else _DEFAULT_IMAGE


def _register_preview(slug: str) -> LinkPreview | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM registrations WHERE id = ?", (slug,)).fetchone()
        if row is None:
            row = conn.execute("SELECT * FROM registrations WHERE alias = ?", (slug,)).fetchone()
    if row is None:
        return None
    reg = dict(row)
    club, image = _branding(reg.get("community_id") or "open", reg.get("club_id"))
    return LinkPreview(
        title=reg["name"],
        details=EventDetails.from_row(reg),
        club=club,
        sport=reg.get("sport"),
        image_path=image,
        listed=bool(reg.get("listed")) and not reg.get("archived"),
    )


def _club_preview(slug: str) -> LinkPreview | None:
    if config.DEMO_INSTANCE:
        return None
    with get_db() as conn:
        row = conn.execute("SELECT * FROM clubs WHERE slug = ?", (slug.lower(),)).fetchone()
    if row is None:
        return None
    club = dict(row)
    _name, image = _branding(club["community_id"], club["id"])
    description = _clean(club.get("description") or "")
    if len(description) > _CLUB_TEXT_MAX:
        description = description[: _CLUB_TEXT_MAX - 1].rstrip() + "…"
    return LinkPreview(title=club["name"], text=description, image_path=image)


async def find_preview(kind: PreviewKind, slug: str) -> LinkPreview | None:
    """The preview of the page ``/<kind>/<slug>``, or ``None`` when there is no such event or club."""
    if kind == "register":
        return await asyncio.to_thread(_register_preview, slug)
    if kind == "club":
        return await asyncio.to_thread(_club_preview, slug)
    # Tournaments live in memory: read them here, on the event loop. Alias first, as the page does.
    data = next((d for d in _tournaments.values() if d.get("alias") == slug), None) or _tournaments.get(slug)
    if data is None:
        return None
    name = data["name"]
    details = EventDetails.from_row(data)
    sport = data.get("sport")
    listed = bool(data.get("public", True))
    club, image = await asyncio.to_thread(_branding, data.get("community_id") or "open", data.get("club_id"))
    return LinkPreview(title=name, details=details, club=club, sport=sport, image_path=image, listed=listed)


def _description(preview: LinkPreview, lang: str) -> str:
    if preview.text is not None:
        return preview.text
    parts = []
    if preview.details is not None:
        parts = [format_when_short(preview.details, lang), preview.details.location]
    parts.append(preview.club)
    joined = " · ".join(part for part in parts if part)
    return joined or _SPORT_NAMES.get(preview.sport or "", {}).get(lang, "")


def head_tags(preview: LinkPreview, *, base_url: str, path: str, lang: str) -> str:
    """The tags for the shell's ``<head>``. *path* carries no query: it can hold a player token."""
    description = _description(preview, lang)
    tags = [
        _meta("property", "og:title", preview.title),
        _meta("property", "og:description", description) if description else "",
        _meta("property", "og:type", "website"),
        _meta("property", "og:site_name", _SITE_NAME),
        _meta("property", "og:url", base_url + quote(path)) if base_url else "",
        _meta("property", "og:image", base_url + preview.image_path),
        _meta("name", "twitter:card", "summary"),
        "" if preview.listed else _meta("name", "robots", "noindex"),
    ]
    return "".join(tags)
