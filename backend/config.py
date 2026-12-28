"""
Centralised configuration for the backend.

The data directory is read from the ``AMISTOSO_DATA_DIR`` (or legacy
``PADEL_DATA_DIR``) environment variable.  Falls back to a ``data/`` folder
at the repository root when not set:

    AMISTOSO_DATA_DIR=data/instance_a uv run uvicorn backend.api:app --port 8000
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo

_DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"

DATA_DIR: Path = Path(os.environ.get("AMISTOSO_DATA_DIR", os.environ.get("PADEL_DATA_DIR", _DEFAULT_DATA_DIR)))


def _optional_env(name: str) -> str | None:
    """Return optional env var value, treating empty/None/null as unset."""
    raw = os.environ.get(name)
    if raw is None:
        return None
    value = raw.strip()
    if not value or value.lower() in {"none", "null"}:
        return None
    return value


def _smtp_port(name: str = "AMISTOSO_SMTP_PORT") -> int:
    """Return SMTP port with a safe default when env value is invalid/unset."""
    raw = _optional_env(name)
    if raw is None:
        return 587
    try:
        return int(raw)
    except ValueError:
        return 587


def _smtp_use_tls(name: str) -> bool:
    """Return the STARTTLS flag. Unset or ``None`` means on; only an explicit false value turns it off."""
    raw = _optional_env(name)
    if raw is None:
        return True
    return raw.lower() not in ("0", "false", "no", "off")


# ────────────────────────────────────────────────────────────────────────────
# Email / SMTP — all optional.  When AMISTOSO_SMTP_HOST is unset, email
# features are silently disabled.
# ────────────────────────────────────────────────────────────────────────────
SMTP_HOST: str | None = _optional_env("AMISTOSO_SMTP_HOST")
SMTP_PORT: int = _smtp_port()
SMTP_USER: str | None = _optional_env("AMISTOSO_SMTP_USER")
SMTP_PASS: str | None = _optional_env("AMISTOSO_SMTP_PASS")
SMTP_FROM: str | None = _optional_env("AMISTOSO_FROM_EMAIL")
SMTP_USE_TLS: bool = _smtp_use_tls("AMISTOSO_SMTP_USE_TLS")
SITE_URL: str | None = _optional_env("AMISTOSO_SITE_URL")


def _float_env(name: str, default: float) -> float:
    raw = _optional_env(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


# Resend HTTP API — optional primary email transport. When set, the SMTP
# settings above become the backup: emails go through SMTP only when Resend
# fails for a provider-side reason (quota, rate limit, auth, outage).
# RESEND_FROM_EMAIL defaults to AMISTOSO_FROM_EMAIL; set it when the backup
# (for example Gmail) needs a different From address than your Resend domain.
RESEND_API_KEY: str | None = _optional_env("AMISTOSO_RESEND_API_KEY")
RESEND_FROM: str | None = _optional_env("AMISTOSO_RESEND_FROM_EMAIL")
# Seconds a failing transport is skipped: after a quota error / after any other provider error.
EMAIL_QUOTA_COOLDOWN_S: float = _float_env("AMISTOSO_EMAIL_QUOTA_COOLDOWN_S", 3600.0)
EMAIL_ERROR_COOLDOWN_S: float = _float_env("AMISTOSO_EMAIL_ERROR_COOLDOWN_S", 300.0)
EMAIL_TIMEOUT_S: float = _float_env("AMISTOSO_EMAIL_TIMEOUT_S", 20.0)


# ────────────────────────────────────────────────────────────────────────────
# Demo instance — a second process with its own AMISTOSO_DATA_DIR that hands
# out throwaway sandbox accounts.  AMISTOSO_DEMO_INSTANCE turns this process
# into the demo instance; AMISTOSO_DEMO_URL is set on the *core* instance so
# its login dialog can link to the demo one.  Consumers must read these via
# the module (``config.DEMO_INSTANCE``) so tests can monkeypatch them.
# ────────────────────────────────────────────────────────────────────────────
# Creating tournaments and lobbies: attempts per client IP per minute before a 429. The isolated browser
# tests raise it, since every test there comes from the same IP.
CREATE_RATE_LIMIT: int = int(_float_env("AMISTOSO_CREATE_RATE_LIMIT", 20))

DEMO_INSTANCE: bool = os.environ.get("AMISTOSO_DEMO_INSTANCE", "").lower() in ("1", "true", "yes")
DEMO_URL: str | None = _optional_env("AMISTOSO_DEMO_URL")
DEMO_TTL_DAYS: float = _float_env("AMISTOSO_DEMO_TTL_DAYS", 3.0)
DEMO_PURGE_INTERVAL_HOURS: float = _float_env("AMISTOSO_DEMO_PURGE_INTERVAL_HOURS", 1.0)


def _default_timezone() -> str:
    """Zone for event times from API callers that send none. An invalid value falls back to UTC."""
    name = _optional_env("AMISTOSO_TIMEZONE")
    if name is None:
        return "UTC"
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        logging.getLogger(__name__).warning("AMISTOSO_TIMEZONE %r is not a time zone, using UTC", name)
        return "UTC"
    return name


DEFAULT_TIMEZONE: str = _default_timezone()
