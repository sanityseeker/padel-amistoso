"""
The calendar file (``.ics``, RFC 5545) of a dated event.

It holds only what the public page shows: the name, the time, the place and the page's
address. No player data, no description text.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import Response

from .. import email as email_mod
from .event_time import EventDetails, starts_datetime

_FOLD_OCTETS = 75
_ICS_TIME = "%Y%m%dT%H%M%SZ"


def public_base_url(request: Request) -> str:
    """``scheme://host`` as the visitor used it, behind a reverse proxy too."""
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    scheme = "http" if scheme == "http" else "https"
    host = _strip_controls(request.headers.get("host", "")).replace(" ", "")
    return f"{scheme}://{host}" if host else ""


def calendar_link(collection: str, entity_id: str) -> str:
    """Address of the calendar file for an email. "" when no site address is configured.

    *collection* is ``registrations`` or ``tournaments``.
    """
    base = email_mod._site_url()
    return f"{base}/api/{collection}/{quote(entity_id, safe='')}/calendar.ics" if base else ""


def _strip_controls(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cs"))


def _escape(text: str) -> str:
    """A TEXT value: control characters removed, ``\\``, ``;``, ``,`` and newline escaped."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    escaped = (_strip_controls(line).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,") for line in lines)
    return "\\n".join(escaped)


def _fold(line: str) -> str:
    """Split a content line at 75 octets, never inside a UTF-8 character."""
    parts: list[str] = []
    current = ""
    size = 0
    for char in line:
        width = len(char.encode())
        if size + width > _FOLD_OCTETS:
            parts.append(current)
            # The space that marks a continuation line counts.
            current, size = " ", 1
        current += char
        size += width
    parts.append(current)
    return "\r\n".join(parts)


def build_calendar(*, entity_id: str, name: str, details: EventDetails, url: str, now: datetime | None = None) -> str:
    """One VEVENT for a dated event. Raises 404 without a start time."""
    start = starts_datetime(details)
    if start is None:
        raise HTTPException(404, "This event has no date.")
    end = starts_datetime(details.model_copy(update={"starts_at": details.ends_at}))
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//amistoso//events//EN",
        "BEGIN:VEVENT",
        f"UID:{_escape(entity_id)}@amistoso",
        f"DTSTAMP:{(now or datetime.now(timezone.utc)).strftime(_ICS_TIME)}",
        f"DTSTART:{start.strftime(_ICS_TIME)}",
        f"DTEND:{end.strftime(_ICS_TIME)}" if end else "DURATION:PT2H",
        f"SUMMARY:{_escape(name)}",
    ]
    if details.location:
        lines.append(f"LOCATION:{_escape(details.location)}")
    if url:
        lines.append(f"URL:{_strip_controls(url)}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "".join(f"{_fold(line)}\r\n" for line in lines)


def calendar_response(
    request: Request, *, entity_id: str, name: str, details: EventDetails, page_path: str
) -> Response:
    """The ``.ics`` response. *page_path* is the public page; no user text goes into a header."""
    base = public_base_url(request)
    body = build_calendar(
        entity_id=entity_id, name=name, details=details, url=f"{base}{quote(page_path)}" if base else ""
    )
    return Response(
        content=body,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="event.ics"', "Cache-Control": "no-cache"},
    )
