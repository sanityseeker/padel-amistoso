"""
In-memory tournament store with SQLite persistence.

Every route module imports from here to access the shared state.

The database path is controlled by the ``AMISTOSO_DATA_DIR`` (or legacy
``PADEL_DATA_DIR``) environment variable (see ``backend.config``).

    AMISTOSO_DATA_DIR=data/instance_a uv run uvicorn backend.api:app --port 8000
    AMISTOSO_DATA_DIR=data/instance_b uv run uvicorn backend.api:app --port 8001

Safety guarantees
-----------------
- Each tournament is an independent SQLite row; saving one never rewrites any
  other tournament's data.
- SQLite WAL mode allows concurrent reads while a write is in progress.
- An ``asyncio.Lock`` serialises concurrent write requests within the same
  process so no two coroutines can interleave a read-modify-save sequence.
- SQLite's own file locking prevents data corruption if two processes
  somehow target the same database (second writer will block, not corrupt).
"""

from __future__ import annotations

import asyncio
import contextvars
import io
import json
import logging
import pickle
import secrets
import sqlite3
from dataclasses import fields as dataclass_fields
from datetime import datetime, timezone

from ..models import GPPhase, Sport
from .db import get_db
from .leaderboard_cache import invalidate_mini_card_cache
from .player_secret_store import (
    delete_secrets_for_tournament,
    extract_history_stats,
    extract_partner_rival_stats,
    invalidate_secrets_cache,
    purge_expired_secrets,
    upsert_live_stats,
)
from .sse import notify_global, notify_tournament

# ContextVar set to True when a _save_tournament() call fails to persist.
# The CSRF/persist-warning middleware reads this to add an X-Persist-Warning
# header on the HTTP response, alerting the frontend without breaking the
# request/response flow.
persist_failed: contextvars.ContextVar[bool] = contextvars.ContextVar("persist_failed", default=False)

# ---------------------------------------------------------------------------
# Restricted unpickler — stdlib and all project (backend.*) modules are allowed;
# everything else is blocked.
# ---------------------------------------------------------------------------

# Modules whose every name is allowed (standard-library and trusted third-party).
_ALLOWED_PICKLE_MODULES: set[str] = {
    "builtins",
    "collections",
    "datetime",
    "enum",
    "uuid",
    "decimal",
    "fractions",
    "pathlib",
    "re",
    "copy_reg",
    "_collections",  # CPython internal alias used by pickle for defaultdict
    "pydantic.main",  # BaseModel base class used by project models
}


class _RestrictedUnpickler(pickle.Unpickler):
    """Unpickler that allows stdlib, pydantic.main, and all project (backend.*) modules."""

    def find_class(self, module: str, name: str) -> type:
        if module in _ALLOWED_PICKLE_MODULES or module == "backend" or module.startswith("backend."):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"Blocked attempt to unpickle {module}.{name}")


def _safe_loads(data: bytes) -> object:
    """Deserialise a pickle blob using the restricted unpickler."""
    return _RestrictedUnpickler(io.BytesIO(data)).load()


logger = logging.getLogger(__name__)

# ────────────────────────────────────────────────────────────────────────────
# Store
# ────────────────────────────────────────────────────────────────────────────

_tournaments: dict[str, dict] = {}
# Per-tournament version counters — bumped on every _save_tournament() call.
# The TV display polls /{tid}/version cheaply and reloads only on change.
_tournament_versions: dict[str, int] = {}

# Global version — incremented by any mutation.  Used by /api/version so the
# TV tournament picker can detect new/deleted tournaments without fetching the
# full list every tick.
_state_version: int = 0

# Per-tournament asyncio locks so concurrent writes to different tournaments
# don't block each other.  ID allocation uses a dedicated lightweight lock.
_tournament_locks: dict[str, asyncio.Lock] = {}
_id_allocation_lock: asyncio.Lock = asyncio.Lock()
_global_lock: asyncio.Lock = asyncio.Lock()


def get_tournament_lock(tid: str) -> asyncio.Lock:
    """Return the per-tournament lock, creating it lazily if needed."""
    lock = _tournament_locks.get(tid)
    if lock is None:
        lock = asyncio.Lock()
        _tournament_locks[tid] = lock
    return lock


_TOURNAMENT_ID_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
_TOURNAMENT_ID_LEN = 8
_TOURNAMENT_ID_MAX_ATTEMPTS = 32


def _candidate_tournament_id() -> str:
    """Return a short candidate tournament ID (e.g. ``"tm_8k3w9q2h"``)."""
    suffix = "".join(secrets.choice(_TOURNAMENT_ID_ALPHABET) for _ in range(_TOURNAMENT_ID_LEN))
    return f"tm_{suffix}"


def _tournament_id_exists(tid: str) -> bool:
    """Return True if *tid* already exists in memory or persisted storage."""
    if tid in _tournaments:
        return True
    try:
        with get_db() as conn:
            row = conn.execute("SELECT 1 FROM tournaments WHERE id = ? LIMIT 1", (tid,)).fetchone()
            return row is not None
    except sqlite3.Error as exc:
        logger.warning("Could not check tournament ID collision for %s: %s", tid, exc)
        return False


def _next_id() -> str:
    """Return a short, globally unique tournament ID."""
    for _ in range(_TOURNAMENT_ID_MAX_ATTEMPTS):
        tid = _candidate_tournament_id()
        if not _tournament_id_exists(tid):
            return tid
    return _candidate_tournament_id()


async def allocate_tournament_id() -> str:
    """Allocate and return the next tournament ID with minimal lock scope."""
    async with _id_allocation_lock:
        return _next_id()


# ────────────────────────────────────────────────────────────────────────────
# Persistence — per-tournament granularity
# ────────────────────────────────────────────────────────────────────────────


def bump_tournament_version(tid: str) -> None:
    """Increment the version counter for a tournament without saving its blob.

    This is useful for metadata-only changes (e.g. player_secrets.profile_id)
    that should trigger an admin UI refresh via SSE/polling but don't modify
    the tournament data itself.
    """
    global _state_version
    _state_version += 1
    invalidate_mini_card_cache(("tournament", tid))

    version = _tournament_versions.get(tid, 0) + 1
    _tournament_versions[tid] = version

    try:
        with get_db() as conn:
            conn.execute("UPDATE tournaments SET version = ? WHERE id = ?", (version, tid))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not persist version bump for %s: %s", tid, exc)


def _save_tournament(tid: str) -> bool:
    """Persist a single tournament row to SQLite (upsert).

    Only the named tournament is written; all other rows are untouched.
    Returns ``True`` on success.  On failure the error is logged, the
    ``persist_failed`` context-var is set to ``True`` (surfaced as an
    ``X-Persist-Warning`` response header by middleware), and ``False`` is
    returned.
    """
    global _state_version
    _state_version += 1
    invalidate_mini_card_cache(("tournament", tid))

    version = _tournament_versions.get(tid, 0) + 1
    _tournament_versions[tid] = version

    data = _tournaments[tid]
    persisted = True
    previous_club_id: str | None = None
    try:
        blob = pickle.dumps(data["tournament"], protocol=pickle.HIGHEST_PROTOCOL)
        tv_raw = json.dumps(data["tv_settings"]) if data.get("tv_settings") else None
        email_raw = json.dumps(data["email_settings"]) if data.get("email_settings") else None
        announcements_raw = json.dumps(data["announcements"]) if data.get("announcements") else None
        with get_db() as conn:
            previous = conn.execute("SELECT club_id FROM tournaments WHERE id = ?", (tid,)).fetchone()
            previous_club_id = previous["club_id"] if previous else None
            conn.execute(
                """
                INSERT INTO tournaments
                    (id, name, type, owner, public, alias, tv_settings, tournament_blob, version, sport, assign_courts, email_settings, community_id, created_at, season_id, club_id, announcements, starts_at, ends_at, timezone, location)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name            = excluded.name,
                    public          = excluded.public,
                    alias           = excluded.alias,
                    tv_settings     = excluded.tv_settings,
                    tournament_blob = excluded.tournament_blob,
                    version         = excluded.version,
                    sport           = excluded.sport,
                    assign_courts   = excluded.assign_courts,
                    email_settings  = excluded.email_settings,
                    community_id    = excluded.community_id,
                    created_at      = excluded.created_at,
                    season_id       = excluded.season_id,
                    club_id         = excluded.club_id,
                    announcements   = excluded.announcements,
                    starts_at       = excluded.starts_at,
                    ends_at         = excluded.ends_at,
                    timezone        = excluded.timezone,
                    location        = excluded.location
                """,
                (
                    tid,
                    data["name"],
                    data["type"],
                    data.get("owner", ""),
                    int(data.get("public", True)),
                    data.get("alias"),
                    tv_raw,
                    blob,
                    version,
                    data.get("sport", Sport.PADEL),
                    int(data.get("assign_courts", True)),
                    email_raw,
                    data.get("community_id", "open"),
                    data.get("created_at") or datetime.now(timezone.utc).isoformat(),
                    data.get("season_id"),
                    data.get("club_id"),
                    announcements_raw,
                    data.get("starts_at"),
                    data.get("ends_at"),
                    data.get("timezone"),
                    data.get("location"),
                ),
            )
    except (sqlite3.Error, pickle.PicklingError, OSError) as exc:
        logger.warning("Could not save tournament %s: %s", tid, exc)
        persist_failed.set(True)
        persisted = False

    if persisted and previous_club_id != data.get("club_id"):
        # Moving a tournament between clubs moves its matches between the
        # clubs' rating chains: replay both.
        from .club_elo import recompute_club_elo  # noqa: PLC0415 — club_elo imports this module

        for club_id in {previous_club_id, data.get("club_id")} - {None}:
            recompute_club_elo(club_id)

    # Purge player secrets once the tournament enters the finished phase so
    # that old passphrases / QR tokens cannot be confused with new ones.
    tournament = data.get("tournament")
    if tournament is not None and str(getattr(tournament, "phase", "")) == GPPhase.FINISHED:
        delete_secrets_for_tournament(
            tid,
            entity_name=data.get("name", ""),
            player_stats=extract_history_stats(data),
            sport=data.get("sport", Sport.PADEL),
            partner_rival_stats=extract_partner_rival_stats(data),
            club_id=data.get("club_id"),
            community_id=data.get("community_id", "open"),
        )

    # Push SSE notifications so connected clients learn about the change
    # immediately instead of waiting for their next poll cycle.
    notify_tournament(tid)
    notify_global()
    return persisted


async def save_tournament(tid: str) -> bool:
    """Persist a tournament without blocking the event loop.

    Runs :func:`_save_tournament` (pickle + SQLite upsert) in a worker thread
    so slow writes don't stall SSE streams and concurrent requests.  Callers
    must hold the per-tournament lock across the ``await`` so no other
    coroutine mutates the tournament while it is being pickled.

    ``asyncio.to_thread`` executes in a *copy* of the current context, so the
    ``persist_failed`` context-var set inside the thread never reaches the
    response middleware — re-set it here from the return value.
    """
    persisted = await asyncio.to_thread(_save_tournament, tid)
    if not persisted:
        persist_failed.set(True)
    return persisted


async def update_live_stats(tid: str) -> None:
    """Run :func:`maybe_update_live_stats` in a worker thread (SQLite write)."""
    await asyncio.to_thread(maybe_update_live_stats, tid)


def maybe_update_live_stats(tid: str) -> None:
    """Snapshot in-progress stats to Player Hub after every score recording.

    Calls :func:`upsert_live_stats` to write or update the
    ``player_history`` rows with ``finished_at = ''`` so that players see
    real-time match updates in the Hub stats card — not just at round
    boundaries.

    Safe to call after every score recording.  Skips silently if the
    tournament is already finished (final stats are handled by
    :func:`delete_secrets_for_tournament`).
    """
    data = _tournaments.get(tid)
    if data is None:
        return
    tournament = data.get("tournament")
    if tournament is None:
        return
    phase = str(getattr(tournament, "phase", ""))
    if phase == GPPhase.FINISHED:
        return

    upsert_live_stats(tid, data)


def get_tournament_data(tid: str) -> dict | None:
    """Return the full data dict for a tournament, loading from DB if not in memory.

    Used for history backfills when a player creates a profile after a tournament
    has already finished (and its player_secrets have been purged).

    Args:
        tid: Tournament ID (legacy like ``"t5"`` or UUIDv7).

    Returns:
        The same dict structure as ``_tournaments[tid]``, or ``None`` if the
        tournament does not exist or its blob cannot be deserialised.
    """
    if tid in _tournaments:
        return _tournaments[tid]
    try:
        with get_db() as conn:
            row = conn.execute(
                """SELECT id, name, type, owner, public, alias, tv_settings,
                          tournament_blob, version, sport, community_id, created_at, season_id, club_id,
                          announcements, starts_at, ends_at, timezone, location
                   FROM tournaments WHERE id = ?""",
                (tid,),
            ).fetchone()
        if row is None:
            return None
        tournament = _safe_loads(row["tournament_blob"])
        return {
            "name": row["name"],
            "type": row["type"],
            "owner": row["owner"],
            "public": bool(row["public"]),
            "alias": row["alias"],
            "tv_settings": json.loads(row["tv_settings"]) if row["tv_settings"] else None,
            "tournament": tournament,
            "sport": row["sport"] or Sport.PADEL,
            "community_id": row["community_id"] if "community_id" in row.keys() else "open",
            "created_at": row["created_at"] if "created_at" in row.keys() else "",
            "season_id": row["season_id"] if "season_id" in row.keys() else None,
            "club_id": row["club_id"] if "club_id" in row.keys() else None,
            "announcements": _announcements_of(row),
            "starts_at": row["starts_at"],
            "ends_at": row["ends_at"],
            "timezone": row["timezone"],
            "location": row["location"],
        }
    except (sqlite3.Error, pickle.UnpicklingError) as exc:
        logger.warning("Could not load tournament %s for backfill: %s", tid, exc)
        return None


def walk_tournament[T](tournament: object, wanted: type[T]) -> list[T]:
    """Every instance of *wanted* in the object graph of a tournament, each one once.

    Walks containers, dataclass fields and ``__dict__`` attributes; does not look inside a match of
    the wanted type.
    """
    found: list[T] = []
    visited: set[int] = set()

    def _walk(obj: object) -> None:
        oid = id(obj)
        if oid in visited:
            return
        visited.add(oid)

        if isinstance(obj, wanted):
            found.append(obj)
            return

        if isinstance(obj, dict):
            for v in obj.values():
                _walk(v)
            return

        if isinstance(obj, (list, tuple, set, frozenset)):
            for item in obj:
                _walk(item)
            return

        # Dataclass or regular object — inspect known fields first, then __dict__.
        try:
            for f in dataclass_fields(obj):  # type: ignore[arg-type]
                _walk(getattr(obj, f.name, None))
        except TypeError:
            pass
        obj_dict = getattr(obj, "__dict__", None)
        if isinstance(obj_dict, dict):
            for v in obj_dict.values():
                _walk(v)

    _walk(tournament)
    return found


def persist_tournament_blob(tid: str) -> bool:
    """Write the tournament object alone, with none of the side effects of :func:`_save_tournament`.

    For edits that change no result: saving a finished tournament the usual way stamps its history
    rows as finished now. Returns ``False`` when the write failed.
    """
    try:
        blob = pickle.dumps(_tournaments[tid]["tournament"], protocol=pickle.HIGHEST_PROTOCOL)
        with get_db() as conn:
            conn.execute("UPDATE tournaments SET tournament_blob = ? WHERE id = ?", (blob, tid))
    except (sqlite3.Error, pickle.PicklingError, OSError) as exc:
        logger.warning("Could not save tournament %s: %s", tid, exc)
        return False
    return True


def rename_player_in_tournament(tid: str, player_id: str, new_name: str) -> bool:
    """Update the ``name`` of every ``Player`` instance with *player_id* in a tournament.

    Walks the tournament object graph recursively (containers, dataclass
    fields, ``__dict__`` attributes) and mutates the ``name`` attribute on
    every matching :class:`backend.models.Player` object found.  Because
    Python stores objects by reference, a single mutation propagates to all
    ``Match.team1`` / ``team2`` / ``Group.players`` / bracket slots that
    share the same instance.

    The tournament is saved to SQLite only when at least one rename occurred.

    Args:
        tid: Tournament ID.
        player_id: The player whose name should change.
        new_name: New display name.

    Returns:
        ``True`` if the rename was applied and the tournament saved; ``False``
        if the tournament does not exist or the player was not found.
    """
    # Import here to avoid a circular import at module load time.
    from ..models import Player  # noqa: PLC0415

    if tid not in _tournaments:
        return False

    tournament = _tournaments[tid].get("tournament")
    if tournament is None:
        return False

    renamed = 0
    for player in walk_tournament(tournament, Player):
        if player.id == player_id and player.name != new_name:
            player.name = new_name
            renamed += 1

    if renamed:
        _save_tournament(tid)
        logger.debug("Renamed player %s → %r in %d object(s) for tournament %s", player_id, new_name, renamed, tid)
        return True
    return False


def _delete_tournament(tid: str) -> None:
    """Remove a tournament row from SQLite.

    Errors are logged but never raised.  Also clears the co-editor cache
    and player-secrets cache so stale entries don't accumulate.
    """
    global _state_version
    _state_version += 1
    _tournament_versions.pop(tid, None)
    _tournament_locks.pop(tid, None)

    from .db import invalidate_co_editor_cache  # noqa: PLC0415

    invalidate_co_editor_cache(tid)
    invalidate_secrets_cache(tid)

    try:
        with get_db() as conn:
            conn.execute("DELETE FROM tournament_shares WHERE tournament_id = ?", (tid,))
            conn.execute("DELETE FROM player_secrets WHERE tournament_id = ?", (tid,))
            conn.execute("DELETE FROM tournaments WHERE id = ?", (tid,))
    except sqlite3.Error as exc:
        logger.warning("Could not delete tournament %s: %s", tid, exc)

    # Push SSE notification so the picker / admin panel learns immediately.
    notify_global()


def _announcements_of(row: sqlite3.Row) -> list[dict]:
    """Decode the ``announcements`` JSON column (missing, empty or corrupt -> no announcements)."""
    raw = row["announcements"] if "announcements" in row.keys() else None
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return items if isinstance(items, list) else []


def _load_state() -> None:
    """Restore all tournaments from SQLite on startup.

    Rows whose BLOB cannot be deserialised (e.g. after a schema-breaking code
    change) are skipped with a warning rather than crashing the server.
    """
    try:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT id, name, type, owner, public, alias, tv_settings, tournament_blob, version, sport, assign_courts, email_settings, community_id, created_at, season_id, club_id, announcements, starts_at, ends_at, timezone, location FROM tournaments"
            ).fetchall()
    except sqlite3.Error as exc:  # noqa: BLE001
        logger.warning("Could not load state (starting fresh): %s", exc)
        return

    for row in rows:
        tid = row["id"]
        try:
            tournament = _safe_loads(row["tournament_blob"])
        except (pickle.UnpicklingError, ImportError, AttributeError, ModuleNotFoundError) as exc:
            logger.warning("Could not deserialise tournament %s, skipping: %s", tid, exc)
            continue

        _tournaments[tid] = {
            "name": row["name"],
            "type": row["type"],
            "owner": row["owner"],
            "public": bool(row["public"]),
            "alias": row["alias"],
            "tv_settings": json.loads(row["tv_settings"]) if row["tv_settings"] else None,
            "tournament": tournament,
            "sport": row["sport"] if "sport" in row.keys() else Sport.PADEL,
            "assign_courts": bool(row["assign_courts"]) if "assign_courts" in row.keys() else True,
            "email_settings": json.loads(row["email_settings"])
            if "email_settings" in row.keys() and row["email_settings"]
            else None,
            "community_id": row["community_id"] if "community_id" in row.keys() else "open",
            "created_at": row["created_at"] if "created_at" in row.keys() else "",
            "season_id": row["season_id"] if "season_id" in row.keys() else None,
            "club_id": row["club_id"] if "club_id" in row.keys() else None,
            "announcements": _announcements_of(row),
            "starts_at": row["starts_at"],
            "ends_at": row["ends_at"],
            "timezone": row["timezone"],
            "location": row["location"],
        }
        _tournament_versions[tid] = row["version"]

    logger.info("Loaded %d tournament(s) from SQLite", len(_tournaments))
    purge_expired_secrets()
