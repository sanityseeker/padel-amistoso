"""
Web Push notification support.

Provides VAPID key management, push-subscription persistence, and a
non-blocking helper to dispatch push messages to subscribed players.

VAPID keys are auto-generated on first startup and stored in the SQLite
``meta`` table — no manual configuration needed.  Operators who prefer
explicit control can set ``AMISTOSO_VAPID_PRIVATE_KEY`` (PEM) and
``AMISTOSO_VAPID_PUBLIC_KEY`` (URL-safe base64 uncompressed point) in
the environment; these take precedence over auto-generated keys.

Design principles:
- Fire-and-forget delivery — push failures never block API responses.
- Stale subscriptions (expired/unsubscribed endpoints) are automatically
  removed when the push service returns 404/410.
- All public functions are safe to call even when push is not configured
  (e.g. ``cryptography`` missing); they degrade gracefully to no-ops.
"""

from __future__ import annotations

import base64
import json
import logging
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from ..tournaments import MexicanoLeague
from .db import get_db

if TYPE_CHECKING:
    from py_vapid import Vapid

logger = logging.getLogger(__name__)

# How long the push service keeps a message for a phone it cannot reach (asleep, no signal).
# Without a TTL the message is dropped at once. Four hours: "your match is ready" is useless later.
DEFAULT_TTL_SECONDS = 4 * 60 * 60
# League rounds last days, so their messages stay useful longer.
LEAGUE_TTL_SECONDS = 3 * 24 * 60 * 60


def push_ttl(data: dict) -> int:
    """Seconds a push for this tournament waits for a phone that cannot be reached."""
    return LEAGUE_TTL_SECONDS if isinstance(data.get("tournament"), MexicanoLeague) else DEFAULT_TTL_SECONDS


# ────────────────────────────────────────────────────────────────────────────
# VAPID key management
# ────────────────────────────────────────────────────────────────────────────

_vapid_private_pem: str | None = None
_vapid_public_b64: str | None = None

# A small thread-pool so ``pywebpush`` (which uses blocking ``requests``)
# never blocks the asyncio event loop.
_push_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="webpush")

# Claim ``sub`` must be a mailto: or https: URI.  Operators can override via
# ``AMISTOSO_VAPID_CONTACT`` env-var.
_vapid_claims_contact: str = "mailto:admin@example.com"


def shutdown_push() -> None:
    """Shut down the push thread pool without waiting for in-flight tasks."""
    _push_executor.shutdown(wait=False)


def _generate_vapid_keys() -> tuple[str, str]:
    """Generate a fresh ECDSA P-256 key pair and return (private_pem, public_b64url)."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization

    private_key = ec.generate_private_key(ec.SECP256R1())
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_raw = private_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    public_b64 = base64.urlsafe_b64encode(public_raw).rstrip(b"=").decode()
    return private_pem, public_b64


def init_push() -> None:
    """Initialise VAPID keys — auto-generate and persist if needed.

    Called once from the application lifespan startup.  Safe to call
    multiple times (idempotent).
    """
    global _vapid_private_pem, _vapid_public_b64, _vapid_claims_contact

    import os

    # Allow operators to override via environment variables.
    env_private = os.environ.get("AMISTOSO_VAPID_PRIVATE_KEY", "").strip()
    env_public = os.environ.get("AMISTOSO_VAPID_PUBLIC_KEY", "").strip()
    env_contact = os.environ.get("AMISTOSO_VAPID_CONTACT", "").strip()

    if env_contact:
        _vapid_claims_contact = env_contact

    if env_private and env_public:
        _vapid_private_pem = env_private
        _vapid_public_b64 = env_public
        logger.info("Web Push: using VAPID keys from environment")
        return

    # Try to load from the meta table.
    try:
        with get_db() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'vapid_private_pem'").fetchone()
            if row:
                _vapid_private_pem = row[0] if isinstance(row[0], str) else row[0].decode()
                row2 = conn.execute("SELECT value FROM meta WHERE key = 'vapid_public_b64'").fetchone()
                _vapid_public_b64 = (row2[0] if isinstance(row2[0], str) else row2[0].decode()) if row2 else None
                if _vapid_private_pem and _vapid_public_b64:
                    logger.info("Web Push: loaded VAPID keys from database")
                    return
    except sqlite3.Error as exc:
        logger.warning("Could not read VAPID keys from DB: %s", exc)

    # Generate fresh keys and persist them.
    try:
        private_pem, public_b64 = _generate_vapid_keys()
    except Exception:
        logger.warning("Web Push: cryptography library unavailable — push disabled")
        return

    try:
        with get_db() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('vapid_private_pem', ?)",
                (private_pem,),
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('vapid_public_b64', ?)",
                (public_b64,),
            )
    except sqlite3.Error as exc:
        logger.warning("Could not persist VAPID keys: %s", exc)

    _vapid_private_pem = private_pem
    _vapid_public_b64 = public_b64
    logger.info("Web Push: generated and stored new VAPID key pair")


def get_vapid_public_key() -> str | None:
    """Return the VAPID public key as URL-safe base64, or ``None`` if push is not available."""
    return _vapid_public_b64


def is_push_available() -> bool:
    """Return ``True`` if VAPID keys are initialised and push can be sent."""
    return _vapid_private_pem is not None and _vapid_public_b64 is not None


# ────────────────────────────────────────────────────────────────────────────
# Push subscription storage
# ────────────────────────────────────────────────────────────────────────────


def save_subscription(tournament_id: str, player_id: str, subscription_info: dict) -> None:
    """Persist a push subscription for a player in a tournament.

    Args:
        tournament_id: Tournament ID.
        player_id: Player ID.
        subscription_info: The PushSubscription JSON object from the browser
            (``endpoint``, ``keys.p256dh``, ``keys.auth``).
    """
    endpoint = subscription_info.get("endpoint", "")
    payload = json.dumps(subscription_info)
    try:
        with get_db() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO push_subscriptions
                   (tournament_id, player_id, endpoint, subscription_json)
                   VALUES (?, ?, ?, ?)""",
                (tournament_id, player_id, endpoint, payload),
            )
    except sqlite3.Error as exc:
        logger.warning("Could not save push subscription for %s/%s: %s", tournament_id, player_id, exc)


def remove_subscription(tournament_id: str, player_id: str) -> None:
    """Remove a player's push subscription for a tournament."""
    try:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM push_subscriptions WHERE tournament_id = ? AND player_id = ?",
                (tournament_id, player_id),
            )
    except sqlite3.Error as exc:
        logger.warning("Could not remove push subscription for %s/%s: %s", tournament_id, player_id, exc)


def save_profile_subscription(profile_id: str, subscription_info: dict) -> None:
    """Persist a Player Hub subscription: this browser gets the alerts of every event of the profile.

    A browser has one endpoint, so signing in as someone else moves it to the new profile.
    """
    try:
        with get_db() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO profile_push_subscriptions (endpoint, profile_id, subscription_json)
                   VALUES (?, ?, ?)""",
                (subscription_info.get("endpoint", ""), profile_id, json.dumps(subscription_info)),
            )
    except sqlite3.Error as exc:
        logger.warning("Could not save push subscription for profile %s: %s", profile_id, exc)


def remove_profile_subscription(profile_id: str, endpoint: str) -> None:
    """Turn notifications off for one browser of a profile, its per-tournament subscriptions included."""
    try:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM profile_push_subscriptions WHERE profile_id = ? AND endpoint = ?",
                (profile_id, endpoint),
            )
            conn.execute(
                """DELETE FROM push_subscriptions WHERE endpoint = ? AND EXISTS (
                       SELECT 1 FROM player_secrets ps
                       WHERE ps.tournament_id = push_subscriptions.tournament_id
                         AND ps.player_id = push_subscriptions.player_id AND ps.profile_id = ?)""",
                (endpoint, profile_id),
            )
    except sqlite3.Error as exc:
        logger.warning("Could not remove push subscription for profile %s: %s", profile_id, exc)


def get_profile_subscriptions(profile_id: str) -> list[dict]:
    """Return the subscription of every browser on which the profile has notifications on."""
    try:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT subscription_json FROM profile_push_subscriptions WHERE profile_id = ?", (profile_id,)
            ).fetchall()
        return [json.loads(r[0]) for r in rows]
    except sqlite3.Error as exc:
        logger.warning("Could not load push subscriptions for profile %s: %s", profile_id, exc)
        return []


# Devices kept per organizer account; the oldest go when there are more.
MAX_ORGANIZER_DEVICES = 10


def save_organizer_subscription(username: str, subscription_info: dict, lang: str) -> None:
    """Persist one browser of an organizer. A browser has one endpoint: the last organizer takes it over."""
    try:
        with get_db() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO organizer_push_subscriptions (endpoint, username, subscription_json, lang)
                   VALUES (?, ?, ?, ?)""",
                (subscription_info.get("endpoint", ""), username, json.dumps(subscription_info), lang),
            )
            conn.execute(
                """DELETE FROM organizer_push_subscriptions WHERE username = ? AND endpoint NOT IN (
                       SELECT endpoint FROM organizer_push_subscriptions WHERE username = ?
                       ORDER BY created_at DESC, rowid DESC LIMIT ?)""",
                (username, username, MAX_ORGANIZER_DEVICES),
            )
    except sqlite3.Error as exc:
        logger.warning("Could not save organizer push subscription for %s: %s", username, exc)


def remove_organizer_subscription(username: str, endpoint: str) -> None:
    """Turn alerts off for one browser of an organizer. Rows of other organizers stay."""
    try:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM organizer_push_subscriptions WHERE username = ? AND endpoint = ?", (username, endpoint)
            )
    except sqlite3.Error as exc:
        logger.warning("Could not remove organizer push subscription for %s: %s", username, exc)


def has_organizer_subscription(username: str, endpoint: str) -> bool:
    """Return ``True`` when this browser gets the alerts of this organizer."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM organizer_push_subscriptions WHERE username = ? AND endpoint = ?", (username, endpoint)
        ).fetchone()
    return row is not None


def get_organizer_subscriptions(usernames: list[str]) -> list[tuple[str, dict, str]]:
    """Return ``(username, subscription_info, lang)`` for every browser of the given organizers."""
    if not usernames:
        return []
    marks = ",".join("?" * len(usernames))
    try:
        with get_db() as conn:
            rows = conn.execute(
                f"SELECT username, subscription_json, lang FROM organizer_push_subscriptions"  # noqa: S608
                f" WHERE username IN ({marks})",
                usernames,
            ).fetchall()
        return [(r[0], json.loads(r[1]), r[2]) for r in rows]
    except sqlite3.Error as exc:
        logger.warning("Could not load organizer push subscriptions: %s", exc)
        return []


def send_push_to_organizers(
    subs: list[tuple[str, dict, str]],
    *,
    title: str,
    body_in: Callable[[str], str],
    url: str,
    tag: str,
    ttl: int,
) -> None:
    """Queue one message per organizer browser, in the language of that browser."""
    for lang in sorted({lang for _, _, lang in subs}):
        _dispatch(
            [(username, sub) for username, sub, sub_lang in subs if sub_lang == lang],
            title=title,
            body=body_in(lang),
            url=url,
            tag=tag,
            ttl=ttl,
        )


def _remove_subscription_by_endpoint(endpoint: str) -> None:
    """Remove a stale subscription by endpoint URL (called when pushes fail with 404/410)."""
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
            conn.execute("DELETE FROM profile_push_subscriptions WHERE endpoint = ?", (endpoint,))
            conn.execute("DELETE FROM organizer_push_subscriptions WHERE endpoint = ?", (endpoint,))
    except sqlite3.Error as exc:
        logger.warning("Could not remove stale push subscription: %s", exc)


def get_subscriptions_for_tournament(tournament_id: str) -> list[tuple[str, dict]]:
    """Return ``[(player_id, subscription_info), ...]`` for all subscribers of a tournament.

    A player subscribes on the tournament's own page, or for all events in the Player Hub. A browser
    subscribed both ways is listed once.
    """
    try:
        with get_db() as conn:
            rows = conn.execute(
                """SELECT player_id, endpoint, subscription_json FROM push_subscriptions WHERE tournament_id = ?
                   UNION ALL
                   SELECT ps.player_id, pps.endpoint, pps.subscription_json
                   FROM player_secrets ps JOIN profile_push_subscriptions pps ON pps.profile_id = ps.profile_id
                   WHERE ps.tournament_id = ?""",
                (tournament_id, tournament_id),
            ).fetchall()
        unique = {(r[0], r[1]): r[2] for r in rows}
        return [(pid, json.loads(info)) for (pid, _endpoint), info in unique.items()]
    except sqlite3.Error as exc:
        logger.warning("Could not load push subscriptions for %s: %s", tournament_id, exc)
        return []


def subscribed_player_ids(tournament_id: str) -> set[str]:
    """Return the IDs of the players in a tournament who have notifications on."""
    return {pid for pid, _sub in get_subscriptions_for_tournament(tournament_id)}


def get_subscriptions_for_players(tournament_id: str, player_ids: set[str]) -> list[tuple[str, dict]]:
    """Return subscriptions only for the given player IDs in a tournament."""
    if not player_ids:
        return []
    return [(pid, sub) for pid, sub in get_subscriptions_for_tournament(tournament_id) if pid in player_ids]


def hub_player_ids(tournament_id: str) -> set[str]:
    """Return the players of a tournament who have a Player Hub account (ghost profiles have none)."""
    try:
        with get_db() as conn:
            rows = conn.execute(
                """SELECT ps.player_id FROM player_secrets ps JOIN player_profiles p ON p.id = ps.profile_id
                   WHERE ps.tournament_id = ? AND COALESCE(p.is_ghost, 0) = 0""",
                (tournament_id,),
            ).fetchall()
        return {r[0] for r in rows}
    except sqlite3.Error as exc:
        logger.warning("Could not load Hub players of %s: %s", tournament_id, exc)
        return set()


# ────────────────────────────────────────────────────────────────────────────
# Push sending
# ────────────────────────────────────────────────────────────────────────────


def _load_vapid_key(private_key: str) -> Vapid:
    """Build the signing key from PEM text, or from a base64 raw/DER key.

    ``webpush`` takes a string as a file path or a base64 key and rejects PEM text, so it
    must get a ``Vapid`` object. Escaped newlines (common in env files) are accepted.
    """
    from py_vapid import Vapid

    text = private_key.replace("\\n", "\n").strip()
    if text.startswith("-----BEGIN"):
        return Vapid.from_pem(text.encode())
    return Vapid.from_string(text)


def _do_send_push(subscription_info: dict, payload: str, ttl: int = DEFAULT_TTL_SECONDS) -> None:
    """Blocking push send — runs in the thread pool.

    Handles 404/410 (subscription expired) by removing the stale record.
    All other errors are logged and swallowed.
    """
    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        return

    try:
        webpush(
            subscription_info=subscription_info,
            data=payload,
            vapid_private_key=_load_vapid_key(_vapid_private_pem or ""),
            vapid_claims={"sub": _vapid_claims_contact},
            ttl=ttl,
            # Android holds back "normal" messages while the phone sleeps.
            headers={"Urgency": "high"},
        )
    except WebPushException as exc:
        # No truth test on the response: ``requests`` makes every 4xx/5xx response falsy.
        status_code = getattr(getattr(exc, "response", None), "status_code", 0)
        if status_code in (404, 410):
            endpoint = subscription_info.get("endpoint", "")
            _remove_subscription_by_endpoint(endpoint)
            logger.debug("Removed stale push subscription (HTTP %s): %s", status_code, endpoint[:80])
        else:
            logger.warning("Web Push failed: %s", exc)
    except Exception as exc:
        logger.warning("Web Push unexpected error: %s", exc)


def _dispatch(
    subs: list[tuple[str, dict]],
    *,
    title: str,
    body: str,
    url: str | None,
    tag: str,
    ttl: int,
    body_for: Callable[[str], str] | None = None,
    url_for: Callable[[str], str] | None = None,
) -> None:
    """Queue one message per subscription; ``body_for`` and ``url_for`` get the player's id."""
    for pid, sub_info in subs:
        payload = json.dumps(
            {
                "title": title,
                "body": body_for(pid) if body_for else body,
                "url": (url_for(pid) if url_for else url) or "/",
                "tag": tag,
            }
        )
        _push_executor.submit(_do_send_push, sub_info, payload, ttl)


def send_push_to_players(
    tournament_id: str,
    player_ids: set[str],
    title: str,
    body: str,
    url: str | None = None,
    tag: str | None = None,
    ttl: int = DEFAULT_TTL_SECONDS,
    body_for: Callable[[str], str] | None = None,
    url_for: Callable[[str], str] | None = None,
) -> None:
    """Send a push notification to specific players in a tournament.

    Non-blocking — dispatches to the thread pool and returns immediately.
    Safe to call from sync code (``_save_tournament`` path).

    Args:
        tournament_id: Tournament ID.
        player_ids: Set of player IDs to notify.
        title: Notification title.
        body: Notification body text.
        url: Optional URL to open when the notification is clicked.
        tag: Optional tag to collapse repeated notifications.
        ttl: Seconds the push service keeps the message for an unreachable device.
        body_for: Optional text per player id, used instead of *body*.
        url_for: Optional URL per player id, used instead of *url*.
    """
    if not is_push_available() or not player_ids:
        return
    _dispatch(
        get_subscriptions_for_players(tournament_id, player_ids),
        title=title,
        body=body,
        url=url,
        tag=tag or f"{tournament_id}-update",
        ttl=ttl,
        body_for=body_for,
        url_for=url_for,
    )


def send_push_to_tournament(
    tournament_id: str,
    title: str,
    body: str,
    url: str | None = None,
    tag: str | None = None,
    ttl: int = DEFAULT_TTL_SECONDS,
    body_for: Callable[[str], str] | None = None,
    url_for: Callable[[str], str] | None = None,
) -> None:
    """Send a push notification to ALL subscribers of a tournament.

    Non-blocking — dispatches to the thread pool.
    """
    if not is_push_available():
        return
    _dispatch(
        get_subscriptions_for_tournament(tournament_id),
        title=title,
        body=body,
        url=url,
        tag=tag or f"{tournament_id}-update",
        ttl=ttl,
        body_for=body_for,
        url_for=url_for,
    )


def send_push_to_profile(
    profile_id: str, title: str, body: str, url: str, tag: str, ttl: int = LEAGUE_TTL_SECONDS
) -> bool:
    """Push to every browser of a Hub profile. ``False`` when the profile has notifications off.

    For news of a registration lobby: it has no tournament to subscribe to.
    """
    if not is_push_available():
        return False
    subs = [(profile_id, sub) for sub in get_profile_subscriptions(profile_id)]
    _dispatch(subs, title=title, body=body, url=url, tag=tag, ttl=ttl)
    return bool(subs)


# ────────────────────────────────────────────────────────────────────────────
# Test helpers
# ────────────────────────────────────────────────────────────────────────────


def _clear_push_state() -> None:
    """Reset module-level state — for tests only."""
    global _vapid_private_pem, _vapid_public_b64
    _vapid_private_pem = None
    _vapid_public_b64 = None
