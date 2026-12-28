"""
Date, time and place of an event (a registration lobby or a tournament).

Times are stored as UTC text in the fixed form ``YYYY-MM-DDTHH:MM:SSZ`` (it sorts as
text), next to the IANA zone of the place where the event is played. Every date is
shown in that zone, whatever the reader's zone is. Pure module: no database.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel

from .. import config
from .schemas import EventDetailsIn

_STORED_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_MIN_YEAR = 2000
_MAX_YEAR = 2100

_WEEKDAYS: dict[str, tuple[str, ...]] = {
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
    "es": ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"),
    "ru": ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"),
}
_WEEKDAYS_SHORT: dict[str, tuple[str, ...]] = {
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    "es": ("lun", "mar", "mié", "jue", "vie", "sáb", "dom"),
    "ru": ("пн", "вт", "ср", "чт", "пт", "сб", "вс"),
}
# Russian dates take the genitive case: "10 октября".
_MONTHS: dict[str, tuple[str, ...]] = {
    "en": (
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ),
    "es": (
        "enero",
        "febrero",
        "marzo",
        "abril",
        "mayo",
        "junio",
        "julio",
        "agosto",
        "septiembre",
        "octubre",
        "noviembre",
        "diciembre",
    ),
    "ru": (
        "января",
        "февраля",
        "марта",
        "апреля",
        "мая",
        "июня",
        "июля",
        "августа",
        "сентября",
        "октября",
        "ноября",
        "декабря",
    ),
}
_MONTHS_SHORT: dict[str, tuple[str, ...]] = {
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "es": ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic"),
    "ru": ("янв.", "февр.", "мар.", "апр.", "мая", "июн.", "июл.", "авг.", "сент.", "окт.", "нояб.", "дек."),
}

_DETAIL_FIELDS = ("starts_at", "ends_at", "timezone", "location")


class EventDetails(BaseModel):
    """The stored form of an event's date, time and place."""

    starts_at: str | None = None
    ends_at: str | None = None
    timezone: str | None = None
    location: str | None = None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> EventDetails:
        """Read from a SQLite row or a ``_tournaments[tid]`` dict; missing keys give ``None``."""
        keys = set(row.keys())
        return cls(**{name: row[name] if name in keys else None for name in _DETAIL_FIELDS})


def get_zone(name: str) -> tzinfo:
    """Return the zone *name*, or raise 400."""
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        # A system without tzdata must still handle the default.
        if name == "UTC":
            return timezone.utc
        raise HTTPException(400, "Unknown time zone")


def normalize_time(value: datetime, tz_name: str) -> str:
    """Return *value* as stored UTC text. A value without an offset is wall clock in *tz_name*.

    A wall-clock time that the spring change skips, or that the autumn change repeats,
    takes zoneinfo's default (``fold=0``).
    """
    if not _MIN_YEAR <= value.year <= _MAX_YEAR:
        raise HTTPException(400, "The year must be between 2000 and 2100.")
    if value.tzinfo is None:
        value = value.replace(tzinfo=get_zone(tz_name))
    return value.astimezone(timezone.utc).strftime(_STORED_FORMAT)


def apply_event_patch(current: EventDetails, patch: EventDetailsIn) -> EventDetails:
    """Return *current* with the fields that *patch* carries. Absent keeps, ``null`` clears."""
    sent = patch.model_fields_set
    if patch.timezone:
        get_zone(patch.timezone)
    zone = patch.timezone or current.timezone or config.DEFAULT_TIMEZONE

    starts_at = current.starts_at
    ends_at = current.ends_at
    if "starts_at" in sent:
        starts_at = normalize_time(patch.starts_at, zone) if patch.starts_at else None
        if starts_at is None:
            ends_at = None
    if "ends_at" in sent:
        ends_at = normalize_time(patch.ends_at, zone) if patch.ends_at else None

    if ends_at is not None:
        if starts_at is None:
            raise HTTPException(400, "An end time needs a start time.")
        if ends_at <= starts_at:
            raise HTTPException(400, "The end must be after the start.")

    return EventDetails(
        starts_at=starts_at,
        ends_at=ends_at,
        timezone=zone if starts_at is not None else None,
        location=patch.location if "location" in sent else current.location,
    )


def _parse_stored(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, _STORED_FORMAT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def starts_datetime(details: EventDetails) -> datetime | None:
    """The start as an aware UTC datetime. ``None`` without one, or for a bad stored value."""
    return _parse_stored(details.starts_at)


def is_upcoming(details: EventDetails, now: datetime | None = None) -> bool:
    """True when the event has a start time that is still ahead."""
    start = starts_datetime(details)
    return start is not None and start > (now or datetime.now(timezone.utc))


def event_zone(details: EventDetails) -> tzinfo:
    """The zone of the event; UTC when the stored name is missing or bad. Never raises."""
    try:
        return get_zone(details.timezone or config.DEFAULT_TIMEZONE)
    except HTTPException:
        return timezone.utc


def _local_times(details: EventDetails) -> tuple[datetime, datetime | None] | None:
    start = starts_datetime(details)
    if start is None:
        return None
    zone = event_zone(details)
    end = _parse_stored(details.ends_at)
    return start.astimezone(zone), end.astimezone(zone) if end else None


def _format_day(day: datetime, lang: str, *, short: bool) -> str:
    lang = lang if lang in _MONTHS else "en"
    weekday = (_WEEKDAYS_SHORT if short else _WEEKDAYS)[lang][day.weekday()]
    month = (_MONTHS_SHORT if short else _MONTHS)[lang][day.month - 1]
    if lang == "es":
        date = f"{day.day} {month}" if short else f"{day.day} de {month} de"
        return f"{weekday} {date} {day.year}"
    if lang == "ru":
        return f"{weekday}, {day.day} {month} {day.year}"
    return f"{weekday} {day.day} {month} {day.year}"


def format_when(details: EventDetails, lang: str) -> str:
    """For example "Saturday 10 October 2026, 18:00–21:00", in the event's zone. "" without a start."""
    times = _local_times(details)
    if times is None:
        return ""
    start, end = times
    text = f"{_format_day(start, lang, short=False)}, {start:%H:%M}"
    if end is None:
        return text
    if end.date() == start.date():
        return f"{text}–{end:%H:%M}"
    return f"{text} – {_format_day(end, lang, short=False)}, {end:%H:%M}"


def format_when_short(details: EventDetails, lang: str) -> str:
    """For example "Sat 10 Oct 2026, 18:00", in the event's zone. "" without a start."""
    times = _local_times(details)
    if times is None:
        return ""
    start = times[0]
    return f"{_format_day(start, lang, short=True)}, {start:%H:%M}"
