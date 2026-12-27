"""Club management routes.

A Club is an optional upgrade layer on top of a Community.  It adds
branding (logo), player tiers with base ELO values, and seasons for
grouping tournaments.  The underlying Community continues to handle
ELO scoping and tournament/registration assignment unchanged.
"""

from __future__ import annotations

import asyncio
import io
import json
import secrets
import re
import threading

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from PIL import Image
from pydantic import BaseModel, Field, field_validator

from ..auth.deps import get_current_user, get_current_user_optional, require_not_demo, require_profile_or_user
from ..auth.models import User, UserRole
from ..auth.security import (
    create_profile_email_verify_token,
    create_profile_token,
    decode_access_token,
    decode_profile_token,
)
from ..auth.store import user_store
from .. import config
from ..config import DATA_DIR
from ..email import (
    is_valid_email,
    render_club_announcement_email,
    render_club_lobby_invite_email,
    render_player_space_welcome,
    send_email_background,
)
from .db import (
    add_club_co_editor,
    get_club_co_editors,
    get_db,
    get_shared_club_ids,
    remove_club_co_editor,
)
from .club_elo import deferred_club_elo, recompute_club_elo, start_tournament_from_club_ratings
from .community_elo import replay_community
from .event_time import EventDetails, is_upcoming
from .elo_store import (
    _profile_player_ids,
    get_profile_elo,
    get_profile_recent_elo_logs,
    log_manual_elo_adjustment,
    refresh_profile_elo,
)
from .player_merge import (
    materialize_participants,
    normalize_name,
    reassign_profile_data,
)
from .leaderboard_cache import (
    _SYNC_VERSION_CACHE,
    club_sync_version as _club_sync_version,
    etag_for,
    get_cached_leaderboard_rows,
    get_mini_card_cached,
    invalidate_cards_after_scope_change,
    invalidate_leaderboard_cache,
)
from .player_card import match_entry_from_log
from .rating_scope import RatingScope, ScopeStats, resolve_scope, scope_stats
from .routes_communities import DEFAULT_COMMUNITY_ID
from .elo_recalc import flush_elo_recalculation, mark_elo_dirty
from .routes_admin_players import hub_merge_preview, merge_hub_profiles
from .schemas import (
    AddCollaboratorRequest,
    CollaboratorListResponse,
    EmailLang,
    HubMergePreview,
    HubMergeRequest,
    HubMergeResult,
)
from ..tournaments.player_secrets import generate_passphrase

router = APIRouter(prefix="/api/clubs", tags=["clubs"])

# Serializes the participant-sync section of ``list_club_players`` across the
# request threadpool: the sync creates ghost profiles, and two concurrent
# first-hits for the same club would otherwise both pass the version check
# and double-create them.
_CLUB_PLAYERS_SYNC_LOCK = threading.Lock()

_LOGOS_DIR = DATA_DIR / "logos"
_MAX_LOGO_BYTES = 5 * 1024 * 1024  # 5 MB
_LOGO_MAX_PX = 256  # max width/height after resizing

# Leaderboard / sync caches now live in ``leaderboard_cache`` and are
# re-exported above for backward-compatible imports (tests, etc.).

_ID_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
_ID_LEN = 8


def _generate_id(prefix: str) -> str:
    """Return a short random ID like ``cl_8k3w9q2h``."""
    suffix = "".join(secrets.choice(_ID_ALPHABET) for _ in range(_ID_LEN))
    return f"{prefix}_{suffix}"


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


def _require_non_blank(value: str) -> str:
    """Reject names that are empty or whitespace-only after trimming."""
    if value is None or not value.strip():
        raise ValueError("must not be blank")
    return value


class ClubCreate(BaseModel):
    """Request body for creating a club from an existing community."""

    community_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        return _require_non_blank(v)


class ClubUpdate(BaseModel):
    """Request body for updating club details."""

    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        return _require_non_blank(v)


class ClubOut(BaseModel):
    """Public representation of a club."""

    id: str
    community_id: str
    name: str
    has_logo: bool = False
    # ``None`` for viewers who may not edit the club (see ``GET /api/clubs/{id}``).
    created_by: str | None = None
    created_at: str
    shared: bool = False
    email_settings: dict | None = None
    slug: str | None = None
    description: str | None = None
    pinned_tournament_ids: list[str] = []


class ClubLandingUpdate(BaseModel):
    """Update the landing-page customisation fields for a club."""

    description: str | None = Field(default=None, max_length=500)
    pinned_tournament_ids: list[str] | None = Field(default=None, max_length=50)


class ClubEmailSettings(BaseModel):
    """Email settings for a club."""

    reply_to: str | None = Field(default=None, max_length=255)
    sender_name: str | None = Field(default=None, max_length=100)


class ClubPlayerAdd(BaseModel):
    """Request body for manually adding a player profile to a club."""

    profile_id: str | None = Field(default=None, min_length=1, max_length=64)
    past_player_id: str | None = Field(default=None, min_length=1, max_length=64)


class TierCreate(BaseModel):
    """Request body for creating a player tier."""

    name: str = Field(min_length=1, max_length=50)
    sport: str = Field(pattern=r"^(padel|tennis)$")
    base_elo: float = Field(default=1000, ge=0, le=3000)
    position: int = Field(default=0, ge=0)


class TierUpdate(BaseModel):
    """Request body for updating a tier."""

    name: str | None = Field(default=None, min_length=1, max_length=50)
    base_elo: float | None = Field(default=None, ge=0, le=3000)
    position: int | None = Field(default=None, ge=0)


class TierOut(BaseModel):
    """Public representation of a club tier."""

    id: str
    club_id: str
    name: str
    sport: str
    base_elo: float
    position: int


class PlayerEloUpdate(BaseModel):
    """Request body for manually setting a player's ELO within a club's community."""

    elo: float = Field(ge=0, le=4000)
    sport: str = Field(default="padel", pattern=r"^(padel|tennis)$")


class PlayerTierAssign(BaseModel):
    """Request body for assigning a tier to a player in a specific sport within a club's community.

    Tiers are per-sport: a player can hold different tiers for padel and tennis.
    Assignment only affects the row for the given sport.
    """

    sport: str = Field(pattern=r"^(padel|tennis)$")
    tier_id: str | None = Field(default=None, max_length=64)
    apply_base_elo: bool = False


class ClubPlayerOut(BaseModel):
    """A player entry in a club's player list."""

    profile_id: str
    name: str
    email: str | None = None
    has_hub_profile: bool = True
    elo_padel: float | None = None
    elo_tennis: float | None = None
    matches_padel: int = 0
    matches_tennis: int = 0
    tier_id_padel: str | None = None
    tier_name_padel: str | None = None
    tier_id_tennis: str | None = None
    tier_name_tennis: str | None = None
    hidden_padel: bool = False
    hidden_tennis: bool = False


class SportVisibilityUpdate(BaseModel):
    """Request body for per-sport visibility of a player in a club."""

    sport: str = Field(pattern=r"^(padel|tennis)$")
    hidden: bool


class BulkOperationFailure(BaseModel):
    """Failure detail for a profile that could not be messaged."""

    profile_id: str
    reason: str


class BulkOperationResponse(BaseModel):
    """Summary of a bulk messaging operation."""

    requested: int
    sent: int
    failed: list[BulkOperationFailure]


class BulkLobbyInviteRequest(BaseModel):
    """Request body for inviting players to a registration lobby."""

    profile_ids: list[str] = Field(min_length=1, max_length=200)
    registration_id: str = Field(min_length=1, max_length=64)


class BulkAnnounceRequest(BaseModel):
    """Request body for sending a free-form announcement to club players."""

    profile_ids: list[str] = Field(min_length=1, max_length=200)
    subject: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=4000)


class BulkTierAssign(BaseModel):
    """Request body for giving several club players the same tier in one sport."""

    profile_ids: list[str] = Field(min_length=1, max_length=500)
    sport: str = Field(pattern=r"^(padel|tennis)$")
    tier_id: str | None = Field(default=None, max_length=64)
    apply_base_elo: bool = False


class BulkTierResponse(BaseModel):
    """Summary of a bulk tier assignment."""

    requested: int
    updated: int
    failed: list[BulkOperationFailure]


class ClubPlayerCandidateOut(BaseModel):
    """Candidate returned by club player search."""

    name: str
    profile_id: str | None = None
    past_player_id: str | None = None
    has_hub_profile: bool = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_club(club_id: str) -> dict:
    """Load a club row or raise 404."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM clubs WHERE id = ?", (club_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Club not found")
    return dict(row)


def _require_club_admin(club: dict, user: User) -> None:
    """Raise 403 unless *user* created the club or is a global admin."""
    if club["created_by"] != user.username and user.role != "admin":
        raise HTTPException(403, "Only the club creator or an admin may perform this action")


def _require_club_editor(club: dict, user: User) -> None:
    """Raise 403 unless *user* is the club owner, a co-editor, or a global admin."""
    if user.role == UserRole.ADMIN:
        return
    if club["created_by"] == user.username:
        return
    co_editors = get_club_co_editors(club["id"])
    if user.username not in co_editors:
        raise HTTPException(403, "You do not have editing access to this club")


def is_club_editor(club: dict, user: User | None) -> bool:
    """:func:`_require_club_editor` as a yes/no answer (``None`` is no)."""
    if user is None or user.disabled:
        return False
    try:
        _require_club_editor(club, user)
    except HTTPException:
        return False
    return True


def _bearer_user(creds: HTTPAuthorizationCredentials | None) -> User | None:
    """The organizer account behind a bearer token (``None`` for a Hub profile or no token)."""
    if creds is None:
        return None
    username = decode_access_token(creds.credentials)
    return user_store.get(username) if username else None


def is_visible_club_member(club_id: str, profile_id: str) -> bool:
    """A profile is a member of a club while it has a visible (not hidden) roster row there.

    The same rule as the Hub's own club list (``_get_player_clubs``): the
    roster fills itself from participation, and removing a player from the
    club hides every row (a single hidden sport keeps the other one visible).
    Callers sync the roster first (:func:`ensure_club_roster_synced`).
    """
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM profile_club_elo WHERE club_id = ? AND profile_id = ? AND hidden = 0 LIMIT 1",
            (club_id, profile_id),
        ).fetchone()
    return row is not None


def may_open_club_cards(
    club: dict, creds: HTTPAuthorizationCredentials | None, card_profile_id: str | None = None
) -> bool:
    """Whether the bearer may see this club's ratings: its boards, season boards and player cards.

    Allowed: a Hub profile that is a visible member of the club, or an
    organizer account that may edit the club (:func:`_require_club_editor`:
    the club's creator, a co-editor, or a global admin; a community's creator
    is not one by that alone).  One exception, for a single card only: a Hub
    profile may always open its own card (*card_profile_id*), even after
    being removed from the club.  Anyone else, a signed-in profile of another
    club or an organizer of another club included, is not.
    """
    if creds is None:
        return False
    profile_id = decode_profile_token(creds.credentials)
    if profile_id is not None:
        if card_profile_id is not None and profile_id == card_profile_id:
            return True
        ensure_club_roster_synced(club["id"])
        return is_visible_club_member(club["id"], profile_id)
    return is_club_editor(club, _bearer_user(creds))


def require_club_card_access(
    club: dict, creds: HTTPAuthorizationCredentials | None, card_profile_id: str | None = None
) -> None:
    """403 unless :func:`may_open_club_cards` allows the bearer (boards pass no *card_profile_id*)."""
    if not may_open_club_cards(club, creds, card_profile_id):
        raise HTTPException(403, "Only club members and the club's organizers can see this")


def _clubs_played_and_visible(profile_id: str) -> list[str]:
    """Clubs where *profile_id* took part in a tournament of the club and is still a visible member.

    Participation is a linked entry (``player_secrets`` / ``player_history``)
    in a tournament with that ``club_id``.  A roster row an editor added by
    hand (``POST /players``, a tier or rating edit) is not participation, so
    it never counts here.
    """
    with get_db() as conn:
        played = [
            r["club_id"]
            for r in conn.execute(
                """SELECT DISTINCT t.club_id FROM tournaments t
                     JOIN (SELECT tournament_id FROM player_secrets WHERE profile_id = ?
                           UNION
                           SELECT entity_id FROM player_history WHERE profile_id = ? AND entity_type = 'tournament'
                          ) lp ON lp.tournament_id = t.id
                    WHERE t.club_id IS NOT NULL""",
                (profile_id, profile_id),
            ).fetchall()
        ]
    out: list[str] = []
    for club_id in played:
        ensure_club_roster_synced(club_id)
        if is_visible_club_member(club_id, profile_id):
            out.append(club_id)
    return out


def viewer_can_see_unlisted(creds: HTTPAuthorizationCredentials | None, profile_id: str) -> bool:
    """Whether the bearer sees *profile_id*'s matches of unlisted events in every scope.

    True for the player's own Hub profile, for a global admin, and for an
    organizer who may edit (:func:`_require_club_editor`) at least one club
    where the player has played (a tournament of that club) and is still a
    visible member (:func:`_clubs_played_and_visible`).  A player an editor
    only added to the roster by hand does not count, so adding someone to a
    club never reveals their unlisted events elsewhere.  Everyone else gets
    the normal rule: unlisted events count in the numbers, their rows stay
    hidden.
    """
    if creds is None:
        return False
    viewer_profile = decode_profile_token(creds.credentials)
    if viewer_profile is not None:
        return viewer_profile == profile_id
    user = _bearer_user(creds)
    if user is None or user.disabled:
        return False
    if user.role == UserRole.ADMIN:
        return True
    return any(is_club_editor(_get_club(club_id), user) for club_id in _clubs_played_and_visible(profile_id))


_card_bearer = HTTPBearer(auto_error=False)


def _safe_json_loads(raw: str | None, default):
    """json.loads with graceful fallback for malformed/legacy data."""
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def _pin_key(kind: str, entity_id: str) -> str:
    """Return a stable, namespaced pin key for a club item."""
    prefix = "reg" if kind == "registration" else "tn"
    return f"{prefix}:{entity_id}"


def _valid_pinnable_ids_for_club(club_id: str) -> set[str]:
    """Return the set of tournament/registration IDs that may be pinned by ``club_id``."""
    from .state import _tournaments  # noqa: PLC0415

    valid: set[str] = set()
    for tid, data in list(_tournaments.items()):
        if data.get("club_id") != club_id:
            continue
        # Keep raw IDs for backward compatibility with older frontends,
        # and include namespaced keys to avoid collisions with registrations.
        valid.add(tid)
        valid.add(_pin_key("tournament", tid))
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id FROM registrations WHERE club_id = ? AND archived = 0",
            (club_id,),
        ).fetchall()
    for r in rows:
        rid = r["id"]
        valid.add(rid)
        valid.add(_pin_key("registration", rid))
    return valid


def _build_club_out(r: dict, *, shared: bool = False) -> ClubOut:
    """Build a ClubOut from a DB row dict."""
    logo_exists = (_LOGOS_DIR / f"{r['id']}.png").exists() if r.get("logo_path") else False
    email_settings = _safe_json_loads(r.get("email_settings"), None)
    if not isinstance(email_settings, dict):
        email_settings = None
    raw_pinned = _safe_json_loads(r.get("pinned_tournament_ids"), [])
    pinned_ids: list[str] = [pid for pid in raw_pinned if isinstance(pid, str)] if isinstance(raw_pinned, list) else []
    return ClubOut(
        id=r["id"],
        community_id=r["community_id"],
        name=r["name"],
        has_logo=logo_exists,
        created_by=r["created_by"],
        created_at=r["created_at"],
        shared=shared,
        email_settings=email_settings,
        slug=r.get("slug"),
        description=r.get("description"),
        pinned_tournament_ids=pinned_ids,
    )


def _load_player_profile(profile_id: str) -> dict | None:
    """Load a player profile by ID, or None if it does not exist."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM player_profiles WHERE id = ?", (profile_id,)).fetchone()
    return dict(row) if row is not None else None


def _invite_hub_login_token(profile: dict) -> str | None:
    """Mint a short-lived Player Hub auto-login token for invite emails.

    Only emitted for non-ghost profiles; ghost profiles have no Hub session
    to resume, so the recipient registers normally.
    """
    if profile.get("is_ghost"):
        return None
    profile_id = profile.get("id")
    if not profile_id:
        return None
    return create_profile_token(profile_id, expires_delta=timedelta(days=7))


def _find_community_participant(conn, community_id: str, past_player_id: str) -> dict | None:
    """Return latest known participant row for a community + player_id."""
    row = conn.execute(
        """
        SELECT player_id, player_name, seen_at
        FROM (
            SELECT ps.player_id, ps.player_name,
                   COALESCE(ps.finished_at, datetime('now')) AS seen_at
            FROM player_secrets ps
            JOIN tournaments t ON t.id = ps.tournament_id
            WHERE t.community_id = ?
              AND ps.player_id = ?
            UNION ALL
            SELECT ph.player_id, ph.player_name,
                   COALESCE(ph.finished_at, datetime('now')) AS seen_at
            FROM player_history ph
            JOIN tournaments t ON t.id = ph.entity_id
            WHERE ph.entity_type = 'tournament'
              AND t.community_id = ?
              AND ph.player_id = ?
        ) u
        ORDER BY seen_at DESC
        LIMIT 1
        """,
        (community_id, past_player_id, community_id, past_player_id),
    ).fetchone()
    return dict(row) if row is not None else None


def _upsert_default_club_player_rows(
    conn,
    profile_id: str,
    club_id: str,
    community_id: str,
    *,
    is_ghost_insert: bool = False,
) -> None:
    """Ensure both sport rows exist in ``profile_club_elo`` for a profile + club.

    New rows inherit values from ``profile_community_elo`` when available,
    otherwise they default to 1000 ELO and 0 matches.

    Args:
        is_ghost_insert: When True the newly inserted row is created with
            ``hidden = 1`` so ghost profiles are hidden from the main roster
            by default.  The ``hidden`` flag is never touched on conflict
            (an organiser who explicitly un-hid a row keeps it visible).
    """
    hidden_on_insert = 1 if is_ghost_insert else 0
    for sport in ("padel", "tennis"):
        community_row = conn.execute(
            """
            SELECT elo, matches
            FROM profile_community_elo
            WHERE profile_id = ? AND community_id = ? AND sport = ?
            """,
            (profile_id, community_id, sport),
        ).fetchone()
        elo = float(community_row["elo"]) if community_row is not None else 1000.0
        matches = int(community_row["matches"]) if community_row is not None else 0
        conn.execute(
            """
            INSERT INTO profile_club_elo (profile_id, club_id, sport, elo, matches, hidden)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (profile_id, club_id, sport) DO UPDATE SET
                elo = CASE WHEN matches = 0 AND excluded.matches > 0 THEN excluded.elo ELSE elo END,
                matches = CASE WHEN matches = 0 AND excluded.matches > 0 THEN excluded.matches ELSE matches END
            """,
            (profile_id, club_id, sport, elo, matches, hidden_on_insert),
        )


def _sync_club_players_from_community(conn, club_id: str, community_id: str) -> list[tuple[str, str]]:
    """Backfill club player rows from participants in this club's tournaments.

    Automatic addition is scoped to tournaments where ``t.club_id = club_id``
    (i.e. actual club events), not the broader community.  Hub-profile
    discovery / search across the whole community is handled separately by
    ``search_club_player_candidates``.

    Returns:
        List of ``(profile_id, player_id)`` tuples for ghost profiles that need
        an ELO rebuild (either newly created or missing community ELO).
    """
    # 1) Profiles already linked through tournament participation in this club.
    linked_profile_rows = conn.execute(
        """
        SELECT DISTINCT profile_id
        FROM (
            SELECT ps.profile_id AS profile_id
            FROM player_secrets ps
            JOIN tournaments t ON t.id = ps.tournament_id
            WHERE t.club_id = ?
              AND ps.profile_id IS NOT NULL
              AND ps.profile_id != ''
            UNION
            SELECT ph.profile_id AS profile_id
            FROM player_history ph
            JOIN tournaments t ON t.id = ph.entity_id
            WHERE ph.entity_type = 'tournament'
              AND t.club_id = ?
              AND ph.profile_id IS NOT NULL
              AND ph.profile_id != ''
        ) u
        """,
        (club_id, club_id),
    ).fetchall()
    for row in linked_profile_rows:
        _upsert_default_club_player_rows(conn, row["profile_id"], club_id, community_id)

    # 2) Unlinked historical participants in this club's tournaments become
    # ghost profiles and are added (hidden by default).
    unlinked_player_ids = conn.execute(
        """
        SELECT DISTINCT player_id
        FROM (
            SELECT ps.player_id AS player_id
            FROM player_secrets ps
            JOIN tournaments t ON t.id = ps.tournament_id
            WHERE t.club_id = ?
              AND (ps.profile_id IS NULL OR ps.profile_id = '')
            UNION
            SELECT ph.player_id AS player_id
            FROM player_history ph
            JOIN tournaments t ON t.id = ph.entity_id
            WHERE ph.entity_type = 'tournament'
              AND t.club_id = ?
              AND (ph.profile_id IS NULL OR ph.profile_id = '')
        ) u
        """,
        (club_id, club_id),
    ).fetchall()

    needs_elo_transfer: list[tuple[str, str]] = []
    for row in unlinked_player_ids:
        player_id = row["player_id"]
        ghost_id = f"ghost_{player_id}"
        profile, newly_created = _get_or_create_ghost_profile_for_club_participant(conn, community_id, player_id)
        if profile is None:
            continue
        _upsert_default_club_player_rows(conn, profile["id"], club_id, community_id, is_ghost_insert=True)
        if newly_created:
            needs_elo_transfer.append((ghost_id, player_id))
        else:
            # For existing ghost profiles, check if community ELO is still missing/default.
            elo_row = conn.execute(
                "SELECT matches FROM profile_community_elo WHERE profile_id = ? AND community_id = ? AND sport = 'padel'",
                (ghost_id, community_id),
            ).fetchone()
            if elo_row is None or elo_row["matches"] == 0:
                needs_elo_transfer.append((ghost_id, player_id))

    return needs_elo_transfer


def _get_or_create_ghost_profile_for_club_participant(
    conn, community_id: str, past_player_id: str
) -> tuple[dict | None, bool]:
    """Get/create a ghost profile for a prior participant in this community.

    Returns:
        A tuple of (profile_dict_or_None, newly_created).  ``newly_created`` is
        True when the profile row was inserted during this call (first time seen).
    """
    participant = _find_community_participant(conn, community_id, past_player_id)
    if participant is None:
        return None, False

    ghost_id = f"ghost_{past_player_id}"
    profile = conn.execute("SELECT * FROM player_profiles WHERE id = ?", (ghost_id,)).fetchone()
    newly_created = profile is None
    if profile is None:
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO player_profiles (id, passphrase, name, email, contact, created_at, is_ghost)
            VALUES (?, ?, ?, '', '', ?, 1)
            """,
            (ghost_id, secrets.token_hex(16), participant["player_name"], now),
        )
        profile = conn.execute("SELECT * FROM player_profiles WHERE id = ?", (ghost_id,)).fetchone()

    conn.execute(
        """
        UPDATE player_secrets
        SET profile_id = ?
        WHERE player_id = ?
          AND profile_id IS NULL
          AND tournament_id IN (SELECT id FROM tournaments WHERE community_id = ?)
        """,
        (ghost_id, past_player_id, community_id),
    )
    conn.execute(
        """
        UPDATE player_history
        SET profile_id = ?
        WHERE entity_type = 'tournament'
          AND player_id = ?
          AND profile_id IS NULL
          AND entity_id IN (SELECT id FROM tournaments WHERE community_id = ?)
        """,
        (ghost_id, past_player_id, community_id),
    )
    return dict(profile) if profile is not None else None, newly_created


def _club_invite_settings(club: dict) -> tuple[str, str]:
    """Return ``(reply_to, sender_name)`` for club email sends."""
    parsed = _safe_json_loads(club.get("email_settings"), {})
    settings: dict = parsed if isinstance(parsed, dict) else {}
    reply_to = settings.get("reply_to") or ""
    sender_name = settings.get("sender_name") or club["name"]
    return reply_to, sender_name


def _load_registration(registration_id: str) -> dict | None:
    """Return the registration row as a dict, or None if not found."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM registrations WHERE id = ?", (registration_id,)).fetchone()
    return dict(row) if row else None


def _player_in_club(profile_id: str, club_id: str) -> bool:
    """Return whether a profile is visible (not hidden) in the given club."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM profile_club_elo WHERE profile_id = ? AND club_id = ? AND hidden = 0 LIMIT 1",
            (profile_id, club_id),
        ).fetchone()
    return row is not None


def _player_in_community(profile_id: str, community_id: str) -> bool:
    """Return whether a profile has ELO rows in the given community."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM profile_community_elo WHERE profile_id = ? AND community_id = ? LIMIT 1",
            (profile_id, community_id),
        ).fetchone()
    return row is not None


def get_club_for_community(community_id: str) -> ClubOut | None:
    """Return the first club associated with a community, or None.

    When multiple clubs exist in a community, returns the oldest by creation
    date.  Prefer explicit ``club_id``-based lookups in new code.
    """
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM clubs WHERE community_id = ? ORDER BY created_at ASC LIMIT 1",
            (community_id,),
        ).fetchone()
    if row is None:
        return None
    return _build_club_out(dict(row))


def get_club_by_id(club_id: str) -> ClubOut | None:
    """Return a club by id, or None if it does not exist."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM clubs WHERE id = ?", (club_id,)).fetchone()
    if row is None:
        return None
    return _build_club_out(dict(row))


def resolve_club_for_scope(community_id: str, club_id: str | None) -> ClubOut | None:
    """Return the club for a tournament/registration scope.

    Prefers an explicit ``club_id`` when set and valid for the given
    ``community_id``; falls back to the first club in the community for
    legacy rows that have no ``club_id``.  An explicit ``club_id`` that
    points to a different community is ignored (treated as legacy data).
    """
    if club_id:
        club = get_club_by_id(club_id)
        if club is not None and club.community_id == community_id:
            return club
    return get_club_for_community(community_id)


def get_club_logo_url(community_id: str, club_id: str | None = None) -> str | None:
    """Return the logo URL for the scope's club, or None.

    If ``club_id`` is provided and resolves to a club with a logo, that club
    is used; otherwise falls back to the first club in the community.
    """
    club = resolve_club_for_scope(community_id, club_id)
    if club is None or not club.has_logo:
        return None
    return f"/api/clubs/{club.id}/logo"


# ---------------------------------------------------------------------------
# Public club lookup (no auth required)
# ---------------------------------------------------------------------------


@router.get("/by-community/{community_id}")
def get_club_by_community(community_id: str) -> dict:
    """Return minimal club info for a community. Public — used by TV/register."""
    club = get_club_for_community(community_id)
    if club is None:
        raise HTTPException(404, "No club for this community")
    return {
        "id": club.id,
        "name": club.name,
        "has_logo": club.has_logo,
        "logo_url": f"/api/clubs/{club.id}/logo" if club.has_logo else None,
    }


# ---------------------------------------------------------------------------
# Slug management + public landing-page endpoints (subdomain routing)
# ---------------------------------------------------------------------------

_SLUG_RE = re.compile(r"^[a-z0-9-]{2,30}$")
_RESERVED_SLUGS: frozenset[str] = frozenset(
    {"admin", "tv", "player", "register", "api", "www", "app", "mail", "ftp", "static", "assets", "demo"}
)


class ClubSlugUpdate(BaseModel):
    """Request body for setting a club's subdomain slug.

    Pass ``slug=null`` (or omit and send ``{}``) to clear the slug.
    """

    slug: str | None = Field(default=None, max_length=30)


def _validate_slug(raw: str | None) -> str | None:
    """Normalize, validate, and reserved-check a slug. Returns None for empty."""
    if raw is None:
        return None
    candidate = raw.strip().lower()
    if not candidate:
        return None
    if not _SLUG_RE.match(candidate):
        raise HTTPException(400, "Slug must be 2-30 chars, lowercase letters, digits, and hyphens only")
    if candidate in _RESERVED_SLUGS:
        raise HTTPException(400, f"Slug '{candidate}' is reserved")
    return candidate


@router.patch("/{club_id}/slug", response_model=ClubOut)
async def set_club_slug(club_id: str, req: ClubSlugUpdate, user: User = Depends(get_current_user)) -> ClubOut:
    """Set or clear the public subdomain slug for a club."""
    if config.DEMO_INSTANCE:
        raise HTTPException(403, "Not available in demo mode")
    club = _get_club(club_id)
    _require_club_editor(club, user)
    new_slug = _validate_slug(req.slug)
    with get_db() as conn:
        if new_slug is not None:
            existing = conn.execute("SELECT id FROM clubs WHERE slug = ? AND id != ?", (new_slug, club_id)).fetchone()
            if existing is not None:
                raise HTTPException(409, f"Slug '{new_slug}' is already taken")
        conn.execute("UPDATE clubs SET slug = ? WHERE id = ?", (new_slug, club_id))
    club["slug"] = new_slug
    return _build_club_out(club)


@router.get("/by-slug/{slug}", response_model=None)
def get_club_by_slug(slug: str, request: Request, response: Response) -> dict | Response:
    """Public — resolve a slug to its club's minimal public info."""
    if config.DEMO_INSTANCE:
        raise HTTPException(404, "Club not found")
    candidate = (slug or "").strip().lower()
    if not candidate or candidate in _RESERVED_SLUGS:
        raise HTTPException(404, "Club not found")
    with get_db() as conn:
        row = conn.execute("SELECT * FROM clubs WHERE slug = ?", (candidate,)).fetchone()
    if row is None:
        raise HTTPException(404, "Club not found")
    club = _build_club_out(dict(row))
    payload = {
        "club_id": club.id,
        "community_id": club.community_id,
        "name": club.name,
        "slug": club.slug,
        "has_logo": club.has_logo,
        "logo_url": f"/api/clubs/{club.id}/logo" if club.has_logo else None,
        "description": club.description,
        "pinned_tournament_ids": club.pinned_tournament_ids,
    }
    tag = etag_for(payload)
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={"ETag": tag, "Cache-Control": "public, max-age=60"})
    response.headers["ETag"] = tag
    response.headers["Cache-Control"] = "public, max-age=60"
    return payload


def _tournament_public_status(data: dict) -> str:
    """Map a tournament's phase and start time to a public-landing status string.

    An unfinished tournament whose start time is still ahead is ``upcoming``.
    """
    from ..models import GPPhase, MexPhase, POPhase  # noqa: PLC0415

    t_obj = data.get("tournament")
    phase = getattr(t_obj, "phase", None)
    if phase in (GPPhase.FINISHED, MexPhase.FINISHED, POPhase.FINISHED):
        return "finished"
    if phase == GPPhase.SETUP or is_upcoming(EventDetails.from_row(data)):
        return "upcoming"
    return "in_progress"


def _schedule_key(item: dict) -> tuple[int, str]:
    """Order of unpinned public events: running, then dated ahead (soonest first), then the rest, then finished.

    Used with a stable sort, so equal keys keep the order they came in.
    """
    if item["status"] == "finished":
        return (3, "")
    if item["status"] == "in_progress":
        return (0, "")
    if is_upcoming(EventDetails.from_row(item)):
        return (1, item["starts_at"])
    return (2, "")


_PUBLIC_EVENTS_CACHE_CONTROL = "public, max-age=15"


def _pinned_order_for_club(club_row: dict | None) -> dict[str, int]:
    """Map every pin key (prefixed and raw) of a club to its stored index."""
    if not club_row:
        return {}
    raw_pinned = _safe_json_loads(club_row.get("pinned_tournament_ids"), [])
    if not isinstance(raw_pinned, list):
        return {}
    order: dict[str, int] = {}
    for idx, pid in enumerate(raw_pinned):
        if isinstance(pid, str) and pid not in order:
            order[pid] = idx
    return order


async def build_public_event_items(club_id: str | None, club_row: dict | None = None) -> list[dict]:
    """Shared builder for the public event directories (club page + /events).

    Returns one item per public tournament and per open, listed, non-archived
    lobby. Scoped to ``club_id`` when given, platform-wide otherwise.
    Exposure is identical to the anonymous ``GET /api/tournaments`` and
    ``GET /api/registrations/public`` lists: tournaments with ``public=False``
    and lobbies that are closed, unlisted or archived are never returned, and
    no registrant names, join codes, owners or emails leave the server.

    Each item has: ``id``, ``pin_key``, ``name``, ``alias``, ``status``
    (``in_progress`` / ``open_registration`` / ``upcoming`` / ``finished``),
    ``kind`` (``tournament`` / ``registration``), ``sport``, ``type``,
    ``league`` (a Mexicano League; its ``type`` is ``mexicano``),
    ``pinned``, ``club_id``, ``club_name``, ``club_logo_url``,
    ``community_id``, ``community_name``, ``registrant_count``,
    ``join_code_required``, ``starts_at``, ``ends_at``, ``timezone``,
    ``location``, ``max_players`` and ``full``. Pinned items come first, in the
    order stored in the club's ``pinned_tournament_ids``; the others follow
    :func:`_schedule_key`.
    """
    from .helpers import get_scope_branding, is_league  # noqa: PLC0415
    from .routes_registration import _get_registrant_counts, is_full  # noqa: PLC0415
    from .state import _tournaments  # noqa: PLC0415

    pinned_order = _pinned_order_for_club(club_row) if club_id else {}
    branding_cache: dict[tuple[str, str | None], dict[str, str | None]] = {}

    def _branding(community_id: str, item_club_id: str | None) -> dict[str, str | None]:
        return get_scope_branding(community_id or "open", item_club_id, branding_cache)

    def _pin_index(pin_key: str, raw_id: str) -> int | None:
        if pin_key in pinned_order:
            return pinned_order[pin_key]
        return pinned_order.get(raw_id)

    # The live-tournament scan stays on the event loop: iterating the shared
    # _tournaments dict from a thread could race a concurrent create/delete.
    out: list[tuple[int | None, dict]] = []
    for tid, data in list(_tournaments.items()):
        if club_id is not None and data.get("club_id") != club_id:
            continue
        if not data.get("public", True):
            continue
        t_obj = data.get("tournament")
        pin_key = _pin_key("tournament", tid)
        branding = _branding(data.get("community_id", "open"), data.get("club_id"))
        pin_idx = _pin_index(pin_key, tid)
        out.append(
            (
                pin_idx,
                {
                    "id": tid,
                    "pin_key": pin_key,
                    "name": data.get("name", ""),
                    "alias": data.get("alias"),
                    "status": _tournament_public_status(data),
                    "kind": "tournament",
                    "sport": data.get("sport", "padel"),
                    "type": data.get("type", "group_playoff"),
                    "league": is_league(t_obj),
                    "pinned": pin_idx is not None,
                    "club_id": data.get("club_id"),
                    "club_name": branding["club_name"],
                    "club_logo_url": branding["club_logo_url"],
                    "community_id": data.get("community_id", "open"),
                    "community_name": branding["community_name"],
                    "registrant_count": None,
                    "join_code_required": False,
                    "max_players": None,
                    "full": False,
                    **EventDetails.from_row(data).model_dump(),
                },
            )
        )

    def _fetch_reg_rows() -> list:
        sql = (
            "SELECT id, name, alias, sport, club_id, community_id, join_code, max_players, "
            "starts_at, ends_at, timezone, location FROM registrations "
            "WHERE open = 1 AND archived = 0 AND listed = 1"
        )
        params: tuple = ()
        if club_id is not None:
            sql += " AND club_id = ?"
            params = (club_id,)
        sql += " ORDER BY created_at DESC"
        with get_db() as conn:
            rows = conn.execute(sql, params).fetchall()
        counts = _get_registrant_counts([r["id"] for r in rows])
        return [(dict(r), counts.get(r["id"], 0)) for r in rows]

    reg_rows = await asyncio.to_thread(_fetch_reg_rows)
    for r, count in reg_rows:
        pin_key = _pin_key("registration", r["id"])
        branding = _branding(r.get("community_id") or "open", r.get("club_id"))
        pin_idx = _pin_index(pin_key, r["id"])
        out.append(
            (
                pin_idx,
                {
                    "id": r["id"],
                    "pin_key": pin_key,
                    "name": r["name"],
                    "alias": r["alias"],
                    "status": "open_registration",
                    "kind": "registration",
                    "sport": r["sport"] or "padel",
                    "type": "registration",
                    "league": False,
                    "pinned": pin_idx is not None,
                    "club_id": r.get("club_id"),
                    "club_name": branding["club_name"],
                    "club_logo_url": branding["club_logo_url"],
                    "community_id": r.get("community_id") or "open",
                    "community_name": branding["community_name"],
                    "registrant_count": count,
                    # Boolean only — the code itself never leaves the server.
                    "join_code_required": r.get("join_code") is not None,
                    "max_players": r.get("max_players"),
                    "full": is_full(r.get("max_players"), count),
                    **EventDetails.from_row(r).model_dump(),
                },
            )
        )
    # Pinned items first, in their stored order. The others go by schedule; within one
    # rank without a date they keep their order (tournaments, then lobbies newest-first).
    pinned = sorted((entry for entry in out if entry[0] is not None), key=lambda e: e[0])
    unpinned = [entry for entry in out if entry[0] is None]
    return [item for _, item in pinned] + sorted((item for _, item in unpinned), key=_schedule_key)


def _public_events_response(items: list[dict], request: Request, response: Response) -> list[dict] | Response:
    """Attach ETag + short public cache headers; answer 304 on a matching tag."""
    tag = etag_for(items)
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={"ETag": tag, "Cache-Control": _PUBLIC_EVENTS_CACHE_CONTROL})
    response.headers["ETag"] = tag
    response.headers["Cache-Control"] = _PUBLIC_EVENTS_CACHE_CONTROL
    return items


@router.get("/{club_id}/public-tournaments", response_model=None)
async def get_club_public_tournaments(
    club_id: str,
    request: Request,
    response: Response,
) -> list[dict] | Response:
    """Public — list a club's public tournaments + open registrations.

    Club-filtered call of :func:`build_public_event_items`; see it for the
    item shape and exposure rules. Sets ``ETag`` + ``Cache-Control: public,
    max-age=15`` so repeat requests within the same page session are cheap.
    """
    club_row = await asyncio.to_thread(_get_club, club_id)  # 404 if club doesn't exist
    items = await build_public_event_items(club_id, club_row)
    return _public_events_response(items, request, response)


public_events_router = APIRouter(prefix="/api/public-events", tags=["public-events"])


@public_events_router.get("", response_model=None)
async def list_public_events(request: Request, response: Response) -> list[dict] | Response:
    """Public — every club's and community's public tournaments + open lobbies.

    Same item shape and exposure as ``GET /api/clubs/{id}/public-tournaments``
    (see :func:`build_public_event_items`), without the club filter. Pins are
    a per-club concept, so ``pinned`` is always ``False`` here.
    """
    items = await build_public_event_items(None)
    return _public_events_response(items, request, response)


def _compute_club_leaderboard_rows(conn, club_id: str) -> list[dict]:
    """Return per-(profile, sport) leaderboard rows for a club.

    Source of truth shared between the admin players endpoint and the public
    leaderboard so both views stay consistent. Each row contains:
    ``profile_id, name, is_ghost, sport, elo, matches, tier_name, hidden``.
    ``elo`` is the live latest ELO from ``player_elo_log`` scoped to the
    club's tournaments, falling back to the snapshot in ``profile_club_elo``
    when no matches were logged yet. ``matches`` counts non-manual entries.

    Memoised by :mod:`.leaderboard_cache` against a version key plus a
    max-age guard so missed invalidations can't keep stale rows alive.
    """
    return get_cached_leaderboard_rows(conn, club_id, _compute_club_leaderboard_rows_uncached)


def _compute_club_leaderboard_rows_uncached(conn, club_id: str) -> list[dict]:
    """Uncached computation — see :func:`_compute_club_leaderboard_rows`."""
    base_rows = conn.execute(
        """SELECT pce.profile_id, pce.sport, pce.elo, pce.matches, pce.tier_id, pce.hidden,
                  pp.name AS player_name, pp.email AS player_email, pp.is_ghost AS player_is_ghost,
                  ct.name AS tier_name
           FROM profile_club_elo pce
           JOIN player_profiles pp ON pp.id = pce.profile_id
           LEFT JOIN club_tiers ct ON ct.id = pce.tier_id
           WHERE pce.club_id = ?
             AND pp.deleted_at IS NULL
             AND EXISTS (
                 SELECT 1 FROM profile_club_elo sub
                 WHERE sub.profile_id = pce.profile_id AND sub.club_id = ? AND sub.hidden = 0
             )
           ORDER BY pp.name""",
        (club_id, club_id),
    ).fetchall()
    # Matches and latest rating come from the shared scope definition, so the
    # club board, the mini-card and the Player Hub show the same numbers.
    # Hidden sports stay in the rows (the admin roster shows them); every
    # public projection drops them.
    live_by_key = scope_stats(
        conn,
        RatingScope(club_id=club_id),
        profile_ids=sorted({r["profile_id"] for r in base_rows}),
        include_hidden=True,
    )
    out: list[dict] = []
    for r in base_rows:
        key = (r["profile_id"], r["sport"])
        live = live_by_key.get(key)
        live_matches = live.matches if live else 0
        live_elo = live.elo if live else None
        # Prefer live ELO from match logs; fall back to the snapshot (tier base
        # ELO / manual overrides) when the player has no logged matches yet.
        effective_elo = live_elo if live_elo is not None else r["elo"]
        out.append(
            {
                "profile_id": r["profile_id"],
                "name": r["player_name"],
                "email": r["player_email"],
                "is_ghost": bool(r["player_is_ghost"]),
                "sport": r["sport"],
                "elo": round(effective_elo, 1) if effective_elo is not None else None,
                "matches": live_matches,
                "tier_id": r["tier_id"],
                "tier_name": r["tier_name"],
                "hidden": bool(r["hidden"]),
            }
        )
    return out


def _public_board(rows: list[dict], sport: str) -> list[dict]:
    """:func:`project_club_board` without the fields the public payload keeps private."""
    return [{k: v for k, v in e.items() if k != "is_ghost"} for e in project_club_board(rows, sport)]


def _board_sort_key(entry: dict) -> tuple:
    """Leaderboard order: rating, then matches played, then name."""
    return (-(entry["elo"] or 0), -(entry["matches"]), entry["name"].lower())


def project_club_board(rows: list[dict], sport: str) -> list[dict]:
    """Ranked public board for one sport from :func:`_compute_club_leaderboard_rows` rows.

    The one projection behind the public club leaderboard, the Player Hub club
    leaderboard and the mini-card rank: visible (not hidden) players with a
    rating and at least one match, ordered by :func:`_board_sort_key`, ghosts
    included.  Each entry is ``{profile_id, name, is_ghost, elo, tier_name,
    matches, rank}``.
    """
    entries = [
        {
            "profile_id": r["profile_id"],
            "name": r["name"],
            "is_ghost": bool(r.get("is_ghost")),
            "elo": r["elo"],
            "tier_name": r["tier_name"],
            "matches": r["matches"],
        }
        for r in rows
        if r["sport"] == sport and not r["hidden"] and r["elo"] is not None and r["matches"]
    ]
    entries.sort(key=_board_sort_key)
    for idx, e in enumerate(entries, start=1):
        e["rank"] = idx
    return entries


@router.get(
    "/{club_id}/public-leaderboard",
    response_model=None,
    dependencies=[Depends(require_profile_or_user)],
)
def get_club_public_leaderboard(
    club_id: str,
    request: Request,
    response: Response,
    sport: str = Query(default="all", pattern=r"^(padel|tennis|all)$"),
    creds: HTTPAuthorizationCredentials | None = Depends(_card_bearer),
) -> dict | list[dict] | Response:
    """ELO leaderboard for a club, shown on the club landing page. No emails are exposed.

    Members only: 401 for anonymous visitors, 403 for a signed-in profile that
    is not a visible member and for an organizer who cannot edit the club
    (:func:`require_club_card_access`).

    When ``sport=all`` (default) returns ``{padel: [...], tennis: [...]}``,
    each list being ``[{rank, name, elo, tier_name, matches}]`` sorted by ELO desc.
    When ``sport=padel`` or ``sport=tennis`` returns a plain list for that sport.
    Mirrors the admin leaderboard so both views show the same players, ELO,
    and match counts.

    Sets ``ETag`` + ``Cache-Control: private, max-age=30`` so the browser can
    short-circuit repeat requests (``private`` because the response is
    auth-gated and must not be stored by shared proxies).
    """
    require_club_card_access(_get_club(club_id), creds)
    ensure_club_roster_synced(club_id)

    with get_db() as conn:
        all_rows = _compute_club_leaderboard_rows(conn, club_id)
    if sport == "all":
        payload: dict | list[dict] = {s: _public_board(all_rows, s) for s in ("padel", "tennis")}
    else:
        payload = _public_board(all_rows, sport)

    tag = etag_for(payload)
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={"ETag": tag, "Cache-Control": "private, max-age=30"})
    response.headers["ETag"] = tag
    response.headers["Cache-Control"] = "private, max-age=30"
    return payload


# Fields of one recent match on the club mini-card (kept as they were for the legacy club page).
_CLUB_CARD_MATCH_FIELDS = (
    "tournament_name",
    "tournament_alias",
    "sport",
    "score",
    "sets",
    "decider",
    "team1",
    "team2",
    "elo_before",
    "elo_after",
    "elo_delta",
    "updated_at",
    "is_manual",
    "round_number",
    "round_label",
)


class ClubCardScope(BaseModel):
    """The sport and season a mini-card was built for."""

    sport: str = "all"
    season_id: str | None = None


class ClubPlayerMiniCard(BaseModel):
    """Public mini-profile shown when a leaderboard row is clicked."""

    profile_id: str
    name: str
    elo_padel: float | None = None
    elo_tennis: float | None = None
    matches_padel: int = 0
    matches_tennis: int = 0
    tier_name_padel: str | None = None
    tier_name_tennis: str | None = None
    rank_padel: int | None = None
    rank_tennis: int | None = None
    recent_matches: list[dict]
    elo_history_padel: list[float]
    elo_history_tennis: list[float]
    scope: ClubCardScope = ClubCardScope()


@router.get(
    "/{club_id}/players/{profile_id}/public-card",
    response_model=None,
    dependencies=[Depends(require_profile_or_user)],
)
def get_club_player_public_card(
    club_id: str,
    profile_id: str,
    request: Request,
    response: Response,
    sport: str = Query(default="all", pattern=r"^(padel|tennis|all)$"),
    season_id: str | None = Query(default=None, max_length=64),
    creds: HTTPAuthorizationCredentials | None = Depends(_card_bearer),
) -> ClubPlayerMiniCard | Response:
    """Mini-card for a player at a club (club members and the club's organizers only).

    401 without a session; 403 for a signed-in profile that is not a visible
    member of the club, or an organizer who cannot edit it
    (:func:`require_club_card_access`).

    Returns club-scoped ELO/tier/rank plus the most recent matches and a short
    ELO sparkline history.  ``sport=padel|tennis`` restricts every field --
    numbers, recent matches and sparkline -- to that sport (the other sport's
    fields stay empty); ``sport=all`` (default) returns both.  ``season_id``
    restricts matches and ratings to that season of the club (404 when the
    season belongs to another club).  Sports the club hides for the player are
    never returned; 404 when the player is not visible in the requested scope.
    No emails or other PII.

    Cached in-memory for ``MINI_CARD_TTL_S`` to absorb repeat clicks, and
    served with ``ETag`` + ``Cache-Control: private, max-age=30``.
    """
    club = _get_club(club_id)
    require_club_card_access(club, creds, card_profile_id=profile_id)
    scope = resolve_scope(club_id=club_id, season_id=season_id, sport=sport)
    ensure_club_roster_synced(club_id)
    # An unlisted event's alias is its capability link: only the club's editors get it.
    editor = is_club_editor(club, _bearer_user(creds))

    def _build() -> ClubPlayerMiniCard:
        return _build_club_player_card(club_id, profile_id, scope, unlisted_aliases=editor)

    key = ("club", club_id, profile_id, scope.sport or "all", scope.season_id or "", editor)
    card = get_mini_card_cached(key, _build)
    payload = card.model_dump()
    tag = etag_for(payload)
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={"ETag": tag, "Cache-Control": "private, max-age=30"})
    response.headers["ETag"] = tag
    response.headers["Cache-Control"] = "private, max-age=30"
    return card


def _build_club_player_card(
    club_id: str, profile_id: str, scope: RatingScope | None = None, *, unlisted_aliases: bool = False
) -> ClubPlayerMiniCard:
    """Build (uncached) the public mini-card payload for a club player.

    Ratings, match counts, recent matches and sparkline all come from the same
    :class:`RatingScope`, so the card agrees with the club board it was opened
    from.
    """
    scope = scope or RatingScope(club_id=club_id)
    with get_db() as conn:
        rows = _compute_club_leaderboard_rows(conn, club_id)
        season_stats: dict[tuple[str, str], ScopeStats] = {}
        if scope.season_id:
            season_stats = scope_stats(conn, scope, profile_ids=[profile_id])

    by_sport: dict[str, dict] = {r["sport"]: r for r in rows if r["profile_id"] == profile_id}
    if not by_sport:
        raise HTTPException(404, "Player not in this club")
    wanted = [s for s in ("padel", "tennis") if scope.sport in (None, s)]
    visible = [s for s in wanted if s in by_sport and not by_sport[s]["hidden"]]
    if not visible:
        raise HTTPException(404, "Player not visible in this scope")

    name = next(iter(by_sport.values()))["name"]
    boards = {s: project_club_board(rows, s) for s in visible}

    def _rank_for(sport: str) -> int | None:
        if scope.season_id:
            return None
        return next((e["rank"] for e in boards[sport] if e["profile_id"] == profile_id), None)

    def _numbers(sport: str) -> tuple[float | None, int]:
        if sport not in visible:
            return None, 0
        if scope.season_id:
            st = season_stats.get((profile_id, sport))
            return (st.elo if st else None), (st.matches if st else 0)
        return by_sport[sport].get("elo"), by_sport[sport].get("matches") or 0

    elo_padel, matches_padel = _numbers("padel")
    elo_tennis, matches_tennis = _numbers("tennis")
    tier_padel = by_sport["padel"].get("tier_name") if "padel" in visible else None
    tier_tennis = by_sport["tennis"].get("tier_name") if "tennis" in visible else None

    raw_logs = get_profile_recent_elo_logs(profile_id, limit=10, scope=scope)
    recent: list[dict] = []
    history_by_sport: dict[str, list[float]] = {"padel": [], "tennis": []}
    round_info_cache: dict[str, dict[str, tuple[int, str]]] = {}
    for log in raw_logs:
        # The shared card row (player_card), in this endpoint's own field list.
        entry = match_entry_from_log(log, round_info_cache)
        row = {key: entry[key] for key in _CLUB_CARD_MATCH_FIELDS}
        if log.get("tournament_public") == 0 and not unlisted_aliases:
            row["tournament_alias"] = None
        recent.append(row)
        sport = log.get("sport")
        if sport in history_by_sport and log.get("elo_after") is not None:
            history_by_sport[sport].append(round(float(log["elo_after"]), 1))
    # Logs are returned newest-first; sparkline reads chronologically.
    for sport in history_by_sport:
        history_by_sport[sport].reverse()

    return ClubPlayerMiniCard(
        profile_id=profile_id,
        name=name,
        elo_padel=elo_padel,
        elo_tennis=elo_tennis,
        matches_padel=matches_padel,
        matches_tennis=matches_tennis,
        tier_name_padel=tier_padel,
        tier_name_tennis=tier_tennis,
        rank_padel=_rank_for("padel") if "padel" in visible else None,
        rank_tennis=_rank_for("tennis") if "tennis" in visible else None,
        recent_matches=recent,
        elo_history_padel=history_by_sport["padel"],
        elo_history_tennis=history_by_sport["tennis"],
        scope=ClubCardScope(sport=scope.sport or "all", season_id=scope.season_id),
    )


# ---------------------------------------------------------------------------
# Club CRUD
# ---------------------------------------------------------------------------


@router.get("", response_model=list[ClubOut])
def list_clubs(user: User = Depends(get_current_user)) -> list[ClubOut]:
    """List clubs visible to the current user.

    Admins see all clubs.  Regular users see clubs they created plus clubs
    they have been added to as co-editors.
    """
    with get_db() as conn:
        if user.role == UserRole.ADMIN:
            rows = conn.execute("SELECT * FROM clubs ORDER BY name").fetchall()
            return [_build_club_out(dict(r)) for r in rows]

        owned = conn.execute("SELECT * FROM clubs WHERE created_by = ? ORDER BY name", (user.username,)).fetchall()
        owned_ids = {r["id"] for r in owned}

        shared_ids = set(get_shared_club_ids(user.username))
        shared_rows: list = []
        if shared_ids:
            placeholders = ",".join("?" * len(shared_ids))
            shared_rows = conn.execute(
                f"SELECT * FROM clubs WHERE id IN ({placeholders}) ORDER BY name",
                list(shared_ids),
            ).fetchall()

    out = [_build_club_out(dict(r), shared=False) for r in owned]
    for r in shared_rows:
        if r["id"] not in owned_ids:
            out.append(_build_club_out(dict(r), shared=True))
    out.sort(key=lambda c: c.name.lower())
    return out


@router.get("/{club_id}", response_model=ClubOut)
def get_club_endpoint(club_id: str, user: User | None = Depends(get_current_user_optional)) -> ClubOut:
    """Get a club by ID.

    The creator's username and the reply-to address are for the club's
    editors only (creator, co-editor, admin): anyone else, anonymous visitors
    and Hub profiles included, gets them as ``null``.
    """
    club = _get_club(club_id)
    out = _build_club_out(club)
    if not is_club_editor(club, user):
        out.created_by = None
        if out.email_settings:
            out.email_settings = {k: v for k, v in out.email_settings.items() if k != "reply_to"}
    return out


@router.post("", response_model=ClubOut, status_code=201)
async def create_club(req: ClubCreate, user: User = Depends(require_not_demo)) -> ClubOut:
    """Create a club inside an existing community.

    A community can contain multiple clubs (e.g. a city community can host
    several independent player groups).  The built-in ``"open"`` community
    cannot have clubs.  Any authenticated user may create a club in any
    non-open community.
    """
    if user.role != UserRole.ADMIN and not user.can_create_clubs:
        raise HTTPException(403, "Your account is not allowed to create clubs")

    if req.community_id == DEFAULT_COMMUNITY_ID:
        raise HTTPException(400, "Cannot create a club for the built-in Open community")

    with get_db() as conn:
        # Verify community exists
        community = conn.execute("SELECT * FROM communities WHERE id = ?", (req.community_id,)).fetchone()
        if community is None:
            raise HTTPException(404, "Community not found")

        club_id = _generate_id("cl")
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO clubs (id, community_id, name, created_by, created_at) VALUES (?, ?, ?, ?, ?)",
            (club_id, req.community_id, req.name.strip(), user.username, now),
        )
    return ClubOut(
        id=club_id,
        community_id=req.community_id,
        name=req.name.strip(),
        has_logo=False,
        created_by=user.username,
        created_at=now,
    )


@router.patch("/{club_id}", response_model=ClubOut)
async def update_club(club_id: str, req: ClubUpdate, user: User = Depends(get_current_user)) -> ClubOut:
    """Rename a club.  Club and community names are independent."""
    club = _get_club(club_id)
    _require_club_editor(club, user)
    new_name = req.name.strip()
    with get_db() as conn:
        conn.execute("UPDATE clubs SET name = ? WHERE id = ?", (new_name, club_id))
    club["name"] = new_name
    return _build_club_out(club)


@router.patch("/{club_id}/landing", response_model=ClubOut)
async def update_club_landing(club_id: str, req: ClubLandingUpdate, user: User = Depends(get_current_user)) -> ClubOut:
    """Update landing-page customisation: tagline description and pinned tournaments."""
    if config.DEMO_INSTANCE:
        raise HTTPException(403, "Not available in demo mode")
    club = _get_club(club_id)
    _require_club_editor(club, user)
    updates: list[str] = []
    values: list[object] = []
    if req.description is not None:
        updates.append("description = ?")
        values.append(req.description.strip() or None)
    if req.pinned_tournament_ids is not None:
        valid_ids = _valid_pinnable_ids_for_club(club_id)
        seen: set[str] = set()
        normalized: list[str] = []
        for pid in req.pinned_tournament_ids:
            if pid not in valid_ids:
                continue
            if pid.startswith("tn:") or pid.startswith("reg:"):
                canonical = pid
            elif pid.startswith("tn_"):
                canonical = _pin_key("tournament", pid)
            elif pid.startswith("rg_"):
                canonical = _pin_key("registration", pid)
            else:
                canonical = pid
            if canonical in seen:
                continue
            seen.add(canonical)
            normalized.append(canonical)
        updates.append("pinned_tournament_ids = ?")
        values.append(json.dumps(normalized))
    if updates:
        values.append(club_id)
        with get_db() as conn:
            conn.execute(f"UPDATE clubs SET {', '.join(updates)} WHERE id = ?", values)
    return _build_club_out(_get_club(club_id))


@router.delete("/{club_id}")
async def delete_club(club_id: str, user: User = Depends(get_current_user)) -> dict:
    """Delete a club.

    The underlying community, tournaments, and ELO data are NOT affected.
    Only the club layer (branding, tiers, seasons) is removed.
    """
    club = _get_club(club_id)
    _require_club_admin(club, user)
    with get_db() as conn:
        # Nullify season_id on tournaments that reference seasons of this club
        conn.execute(
            "UPDATE tournaments SET season_id = NULL WHERE season_id IN (SELECT id FROM seasons WHERE club_id = ?)",
            (club_id,),
        )
        conn.execute(
            "UPDATE registrations SET season_id = NULL WHERE season_id IN (SELECT id FROM seasons WHERE club_id = ?)",
            (club_id,),
        )
        # Nullify tier_id on profile_club_elo rows referencing this club's tiers
        conn.execute(
            "UPDATE profile_club_elo SET tier_id = NULL WHERE tier_id IN (SELECT id FROM club_tiers WHERE club_id = ?)",
            (club_id,),
        )
        # Also nullify any legacy tier references in profile_community_elo
        conn.execute(
            "UPDATE profile_community_elo SET tier_id = NULL WHERE tier_id IN (SELECT id FROM club_tiers WHERE club_id = ?)",
            (club_id,),
        )
        # CASCADE deletes seasons and club_tiers (and profile_club_elo via club_id FK)
        conn.execute("DELETE FROM clubs WHERE id = ?", (club_id,))
    # Clean up logo file
    logo_path = _LOGOS_DIR / f"{club_id}.png"
    if logo_path.exists():
        logo_path.unlink(missing_ok=True)
    # Sync in-memory tournament state: drop the deleted club_id, and resync
    # any season_id that the FK cascade nullified in the DB.
    from .state import _tournaments  # noqa: PLC0415

    affected_tids = [tid for tid, data in list(_tournaments.items()) if data.get("club_id") == club_id]
    season_tids = [tid for tid, data in list(_tournaments.items()) if data.get("season_id")]
    if season_tids:
        with get_db() as conn:
            placeholders = ",".join("?" * len(season_tids))
            rows = conn.execute(
                f"SELECT id, season_id FROM tournaments WHERE id IN ({placeholders})",
                season_tids,
            ).fetchall()
            db_season_by_tid = {r["id"]: r["season_id"] for r in rows}
        for tid in season_tids:
            if _tournaments[tid].get("season_id") != db_season_by_tid.get(tid):
                _tournaments[tid]["season_id"] = db_season_by_tid.get(tid)
    for tid in affected_tids:
        _tournaments[tid]["club_id"] = None
    invalidate_cards_after_scope_change()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Logo upload / serve
# ---------------------------------------------------------------------------


@router.put("/{club_id}/logo")
async def upload_logo(club_id: str, file: UploadFile, user: User = Depends(get_current_user)) -> dict:
    """Upload or replace the club logo.

    Accepts PNG, JPEG, or WebP images up to 5 MB.  The image is
    resized to fit within 256×256 px and saved as optimised PNG.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)

    if file.content_type not in ("image/png", "image/jpeg", "image/webp"):
        raise HTTPException(400, "Logo must be PNG, JPEG, or WebP")

    content = await file.read()
    if len(content) > _MAX_LOGO_BYTES:
        raise HTTPException(400, f"Logo exceeds maximum size of {_MAX_LOGO_BYTES // (1024 * 1024)} MB")

    # Resize & compress with Pillow
    try:
        img = Image.open(io.BytesIO(content))
        img = img.convert("RGBA") if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")
        img.thumbnail((_LOGO_MAX_PX, _LOGO_MAX_PX), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        optimised = buf.getvalue()
    except Exception as exc:
        raise HTTPException(400, f"Invalid image file: {exc}") from exc

    _LOGOS_DIR.mkdir(parents=True, exist_ok=True)
    logo_path = _LOGOS_DIR / f"{club_id}.png"
    logo_path.write_bytes(optimised)

    with get_db() as conn:
        conn.execute("UPDATE clubs SET logo_path = ? WHERE id = ?", (str(logo_path), club_id))

    return {"ok": True}


@router.delete("/{club_id}/logo")
async def delete_logo(club_id: str, user: User = Depends(get_current_user)) -> dict:
    """Remove the club logo."""
    club = _get_club(club_id)
    _require_club_editor(club, user)

    logo_path = _LOGOS_DIR / f"{club_id}.png"
    if logo_path.exists():
        logo_path.unlink(missing_ok=True)
    with get_db() as conn:
        conn.execute("UPDATE clubs SET logo_path = NULL WHERE id = ?", (club_id,))
    return {"ok": True}


@router.get("/{club_id}/logo")
def get_logo(club_id: str) -> FileResponse:
    """Serve the club logo image."""
    logo_path = _LOGOS_DIR / f"{club_id}.png"
    if not logo_path.exists():
        raise HTTPException(404, "No logo uploaded")
    return FileResponse(
        logo_path,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600"},
    )


# ---------------------------------------------------------------------------
# Club tiers
# ---------------------------------------------------------------------------


@router.get("/{club_id}/tiers", response_model=list[TierOut])
def list_tiers(club_id: str) -> list[TierOut]:
    """List all tiers for a club, ordered by position."""
    _get_club(club_id)  # 404 if club doesn't exist
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM club_tiers WHERE club_id = ? ORDER BY position, name",
            (club_id,),
        ).fetchall()
    return [TierOut(**dict(r)) for r in rows]


@router.post("/{club_id}/tiers", response_model=TierOut, status_code=201)
async def create_tier(club_id: str, req: TierCreate, user: User = Depends(get_current_user)) -> TierOut:
    """Create a new tier for a club."""
    club = _get_club(club_id)
    _require_club_editor(club, user)
    tier_id = _generate_id("ct")
    with get_db() as conn:
        conn.execute(
            "INSERT INTO club_tiers (id, club_id, name, sport, base_elo, position) VALUES (?, ?, ?, ?, ?, ?)",
            (tier_id, club_id, req.name.strip(), req.sport, req.base_elo, req.position),
        )
    return TierOut(
        id=tier_id,
        club_id=club_id,
        name=req.name.strip(),
        sport=req.sport,
        base_elo=req.base_elo,
        position=req.position,
    )


@router.patch("/{club_id}/tiers/{tier_id}", response_model=TierOut)
async def update_tier(club_id: str, tier_id: str, req: TierUpdate, user: User = Depends(get_current_user)) -> TierOut:
    """Update a tier's name, base_elo, or position."""
    club = _get_club(club_id)
    _require_club_editor(club, user)
    with get_db() as conn:
        row = conn.execute("SELECT * FROM club_tiers WHERE id = ? AND club_id = ?", (tier_id, club_id)).fetchone()
        if row is None:
            raise HTTPException(404, "Tier not found")
        updates: list[str] = []
        params: list = []
        if req.name is not None:
            updates.append("name = ?")
            params.append(req.name.strip())
        if req.base_elo is not None:
            updates.append("base_elo = ?")
            params.append(req.base_elo)
        if req.position is not None:
            updates.append("position = ?")
            params.append(req.position)
        if updates:
            params.append(tier_id)
            conn.execute(f"UPDATE club_tiers SET {', '.join(updates)} WHERE id = ?", params)
        updated = conn.execute("SELECT * FROM club_tiers WHERE id = ?", (tier_id,)).fetchone()
    return TierOut(**dict(updated))


@router.delete("/{club_id}/tiers/{tier_id}")
async def delete_tier(club_id: str, tier_id: str, user: User = Depends(get_current_user)) -> dict:
    """Delete a tier.  Nullifies tier_id on affected profile_community_elo rows."""
    club = _get_club(club_id)
    _require_club_editor(club, user)
    with get_db() as conn:
        row = conn.execute("SELECT 1 FROM club_tiers WHERE id = ? AND club_id = ?", (tier_id, club_id)).fetchone()
        if row is None:
            raise HTTPException(404, "Tier not found")
        conn.execute("UPDATE profile_club_elo SET tier_id = NULL WHERE tier_id = ?", (tier_id,))
        conn.execute("UPDATE profile_community_elo SET tier_id = NULL WHERE tier_id = ?", (tier_id,))
        conn.execute("DELETE FROM club_tiers WHERE id = ?", (tier_id,))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Club players — ELO & tier management
# ---------------------------------------------------------------------------


def ensure_club_roster_synced(club_id: str) -> None:
    """Add this club's tournament participants to its roster (``profile_club_elo``).

    The roster is filled lazily, so every reader of club membership — the admin
    roster, the club page leaderboard and the Player Hub club views — calls this
    first; otherwise a player who has played club tournaments stays missing
    until an organiser opens the admin roster. Cheap when nothing changed (a
    version check of two COUNT(*) lookups). Unknown clubs are a no-op.
    """
    with get_db() as conn:
        club = conn.execute("SELECT community_id FROM clubs WHERE id = ?", (club_id,)).fetchone()
    if club is None:
        return
    # Callers run in the request threadpool; the participant sync creates
    # ghost profiles, so concurrent calls must not both run it.
    with _CLUB_PLAYERS_SYNC_LOCK:
        with get_db() as conn:
            # Skip the (relatively heavy) participant sync when nothing relevant
            # has changed since the previous call. The version key is two cheap
            # COUNT(*) lookups that hit existing indexes.
            version = _club_sync_version(conn, club_id)
            if _SYNC_VERSION_CACHE.get(club_id) == version:
                needs_elo_transfer: list[tuple[str, str]] = []
            else:
                needs_elo_transfer = _sync_club_players_from_community(conn, club_id, club["community_id"])
                if not needs_elo_transfer:
                    # Mark this version as fully reconciled so subsequent calls skip.
                    _SYNC_VERSION_CACHE[club_id] = version

        # Rebuild the ghosts' ratings outside the transaction (to avoid nested
        # DB connections) so the club rows seed from them; the flush after
        # this request replays later tournaments if a ghost's chain moved seeds.
        if needs_elo_transfer:
            for profile_id, _player_id in needs_elo_transfer:
                refresh_profile_elo(profile_id)
            mark_elo_dirty([profile_id for profile_id, _ in needs_elo_transfer])
            with get_db() as conn:
                for profile_id, _ in needs_elo_transfer:
                    _upsert_default_club_player_rows(
                        conn, profile_id, club_id, club["community_id"], is_ghost_insert=True
                    )
                # Refresh sync version so the next call short-circuits.
                _SYNC_VERSION_CACHE[club_id] = _club_sync_version(conn, club_id)


@router.get("/{club_id}/players", response_model=list[ClubPlayerOut])
def list_club_players(
    club_id: str,
    sport: str = Query(default="", pattern=r"^(|padel|tennis)$"),
    user: User = Depends(get_current_user),
) -> list[ClubPlayerOut]:
    """List club players with their club-local ELO and tier info.

    When ``sport`` is provided, only players visible for that sport are
    returned. This is used by tournament creation so hidden padel/tennis club
    players are not proposed for the wrong sport.

    The roster carries players' emails: only the club's editors (creator,
    co-editors, admins) may read it (403 otherwise), as with every other
    roster endpoint.  Filing an event in a club needs the same access.
    """
    _require_club_editor(_get_club(club_id), user)
    ensure_club_roster_synced(club_id)

    with get_db() as conn:
        leaderboard_rows = _compute_club_leaderboard_rows(conn, club_id)

    # Pivot: group by profile_id, combine padel + tennis rows.
    # Rows include hidden sport rows so that hidden_padel / hidden_tennis flags are populated.
    players: dict[str, ClubPlayerOut] = {}
    for r in leaderboard_rows:
        if r["is_ghost"]:
            # Ghosts are opt-in for the organizer roster (see possible-members);
            # the public boards list them once un-hidden.
            continue
        pid = r["profile_id"]
        if pid not in players:
            players[pid] = ClubPlayerOut(
                profile_id=pid,
                name=r["name"],
                email=r["email"],
                has_hub_profile=not r["is_ghost"],
            )
        p = players[pid]
        if r["sport"] == "padel":
            p.elo_padel = r["elo"]
            p.matches_padel = r["matches"]
            p.tier_id_padel = r["tier_id"]
            p.tier_name_padel = r["tier_name"]
            p.hidden_padel = r["hidden"]
        elif r["sport"] == "tennis":
            p.elo_tennis = r["elo"]
            p.matches_tennis = r["matches"]
            p.tier_id_tennis = r["tier_id"]
            p.tier_name_tennis = r["tier_name"]
            p.hidden_tennis = r["hidden"]
    player_list = list(players.values())
    if sport == "padel":
        return [player for player in player_list if not player.hidden_padel]
    if sport == "tennis":
        return [player for player in player_list if not player.hidden_tennis]
    return player_list


@router.post("/{club_id}/players", response_model=ClubPlayerOut, status_code=201)
async def add_player_to_club(club_id: str, req: ClubPlayerAdd, user: User = Depends(get_current_user)) -> ClubPlayerOut:
    """Manually add a player profile to the club's community.

    Creates ``profile_community_elo`` rows (one per sport) with default ELO 1000
    and 0 matches if they do not already exist.  Returns the player entry.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)
    community_id = club["community_id"]

    if bool(req.profile_id) == bool(req.past_player_id):
        raise HTTPException(422, "Provide exactly one of profile_id or past_player_id")

    ghost_player_id: str | None = None
    with get_db() as conn:
        profile = None
        profile_id = ""
        if req.profile_id is not None:
            profile = conn.execute(
                "SELECT * FROM player_profiles WHERE id = ? AND deleted_at IS NULL", (req.profile_id,)
            ).fetchone()
            if profile is None:
                raise HTTPException(404, "Player profile not found")
            profile_id = req.profile_id
        else:
            assert req.past_player_id is not None
            profile_dict, newly_created = _get_or_create_ghost_profile_for_club_participant(
                conn, community_id, req.past_player_id
            )
            if profile_dict is None:
                raise HTTPException(404, "Past participant not found in this club community")
            profile = profile_dict
            profile_id = profile_dict["id"]
            if newly_created:
                ghost_player_id = req.past_player_id

        for sport in ("padel", "tennis"):
            conn.execute(
                """
                INSERT OR IGNORE INTO profile_club_elo
                    (profile_id, club_id, sport, elo, matches)
                VALUES (?, ?, ?, 1000, 0)
                """,
                (profile_id, club_id, sport),
            )
        # Seed ELO/matches from this community's snapshot (no-op when the row
        # already has matches recorded).  This applies to both hub profiles
        # and ghosts so explicit add mirrors the auto-sync seeding.
        _upsert_default_club_player_rows(conn, profile_id, club_id, community_id)
        # Ensure the row is visible in the main roster (un-hide if it was a
        # ghost that had been auto-synced with hidden=1).
        conn.execute(
            "UPDATE profile_club_elo SET hidden = 0 WHERE profile_id = ? AND club_id = ?",
            (profile_id, club_id),
        )

    # Recalculate ELO outside the transaction for newly-created ghost profiles,
    # before the club rows seed from it.
    if ghost_player_id is not None:
        mark_elo_dirty([profile_id])
        await flush_elo_recalculation()
        with get_db() as conn:
            _upsert_default_club_player_rows(conn, profile_id, club_id, community_id)

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT pce.profile_id, pce.sport, pce.elo, pce.matches, pce.tier_id,
                   pp.name AS player_name, pp.email AS player_email, pp.is_ghost AS player_is_ghost,
                   ct.name AS tier_name
            FROM profile_club_elo pce
            JOIN player_profiles pp ON pp.id = pce.profile_id
            LEFT JOIN club_tiers ct ON ct.id = pce.tier_id
            WHERE pce.club_id = ? AND pce.profile_id = ?
            """,
            (club_id, profile_id),
        ).fetchall()

    profile_is_ghost = bool(profile["is_ghost"]) if "is_ghost" in profile.keys() else False
    player = ClubPlayerOut(
        profile_id=profile_id,
        name=profile["name"],
        email=profile["email"],
        has_hub_profile=not profile_is_ghost,
    )
    for r in rows:
        if r["sport"] == "padel":
            player.elo_padel = round(r["elo"], 1)
            player.matches_padel = r["matches"]
            player.tier_id_padel = r["tier_id"]
            player.tier_name_padel = r["tier_name"]
        elif r["sport"] == "tennis":
            player.elo_tennis = round(r["elo"], 1)
            player.matches_tennis = r["matches"]
            player.tier_id_tennis = r["tier_id"]
            player.tier_name_tennis = r["tier_name"]
    return player


@router.get("/{club_id}/players/candidates", response_model=list[ClubPlayerCandidateOut])
def search_club_player_candidates(
    club_id: str,
    q: str = "",
    user: User = Depends(get_current_user),
) -> list[ClubPlayerCandidateOut]:
    """Search player candidates for club add-player flow.

    Returns:
        - Player Hub profiles (has_hub_profile=true)
        - Past participants in this club's community without a linked profile
          (has_hub_profile=false, returned as ``past_player_id``)
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)
    query = q.strip()
    if len(query) < 2:
        return []

    community_id = club["community_id"]
    pattern = f"%{query}%"
    with get_db() as conn:
        hub_rows = conn.execute(
            """
            SELECT id, name
            FROM player_profiles
            WHERE is_ghost = 0
              AND (name LIKE ? OR email LIKE ?)
              AND EXISTS (
                  SELECT 1 FROM profile_community_elo pce
                  WHERE pce.profile_id = player_profiles.id
                    AND pce.community_id = ?
              )
            ORDER BY name
            LIMIT 15
            """,
            (pattern, pattern, community_id),
        ).fetchall()

        past_rows = conn.execute(
            """
            SELECT player_id, player_name, seen_at
            FROM (
                SELECT ps.player_id, ps.player_name,
                       COALESCE(ps.finished_at, datetime('now')) AS seen_at
                FROM player_secrets ps
                JOIN tournaments t ON t.id = ps.tournament_id
                WHERE t.community_id = ?
                  AND ps.profile_id IS NULL
                  AND ps.player_name LIKE ?
                UNION ALL
                SELECT ph.player_id, ph.player_name,
                       COALESCE(ph.finished_at, datetime('now')) AS seen_at
                FROM player_history ph
                JOIN tournaments t ON t.id = ph.entity_id
                WHERE ph.entity_type = 'tournament'
                  AND t.community_id = ?
                  AND ph.profile_id IS NULL
                  AND ph.player_name LIKE ?
            ) u
            ORDER BY seen_at DESC
            LIMIT 200
            """,
            (community_id, pattern, community_id, pattern),
        ).fetchall()

    results: list[ClubPlayerCandidateOut] = [
        ClubPlayerCandidateOut(name=r["name"], profile_id=r["id"], has_hub_profile=True) for r in hub_rows
    ]

    seen_past_ids: set[str] = set()
    for r in past_rows:
        pid = r["player_id"]
        if pid in seen_past_ids:
            continue
        seen_past_ids.add(pid)
        results.append(
            ClubPlayerCandidateOut(
                name=r["player_name"],
                past_player_id=pid,
                has_hub_profile=False,
            )
        )
        if len(seen_past_ids) >= 15:
            break

    return results


class GhostDuplicateGroup(BaseModel):
    """A group of ghost profiles in the club that share the same name."""

    name: str
    profiles: list[ClubPlayerOut]


class ClubGhostConsolidateRequest(BaseModel):
    """Request body for consolidating profiles/participants within a club.

    ``source_ids`` are existing profile ids (ghosts, or at most one Hub profile
    used as the merge target).  ``source_player_ids`` are raw past-participant
    ``player_id``s (no profile row yet) that are materialized into ghosts and
    merged in.  At least 2 distinct sources total are required.
    """

    source_ids: list[str] = Field(default_factory=list)
    source_player_ids: list[str] = Field(default_factory=list)
    name: str | None = Field(default=None, max_length=128)


@router.get("/{club_id}/players/possible-members", response_model=list[ClubPlayerOut])
def list_possible_members(
    club_id: str,
    user: User = Depends(get_current_user),
) -> list[ClubPlayerOut]:
    """Return ghost profiles linked to the club — past participants not yet on the roster.

    These are players who participated in community tournaments under this club
    and were auto-synced as ghost profiles.  They are hidden from the main
    roster by default until explicitly added or converted.

    Returns:
        Flat list of ghost profiles ordered by name.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT pce.profile_id, pce.sport, pce.elo, pce.matches, pce.tier_id,
                   pp.name AS player_name, pp.email AS player_email,
                   ct.name AS tier_name
              FROM profile_club_elo pce
              JOIN player_profiles pp ON pp.id = pce.profile_id
              LEFT JOIN club_tiers ct ON ct.id = pce.tier_id
             WHERE pce.club_id = ? AND pp.is_ghost = 1 AND pp.deleted_at IS NULL AND pce.hidden = 1
             ORDER BY LOWER(pp.name), pp.name
            """,
            (club_id,),
        ).fetchall()

    players: dict[str, ClubPlayerOut] = {}
    for r in rows:
        pid = r["profile_id"]
        if pid not in players:
            players[pid] = ClubPlayerOut(
                profile_id=pid,
                name=r["player_name"],
                email=r["player_email"],
                has_hub_profile=False,
            )
        p = players[pid]
        if r["sport"] == "padel":
            p.elo_padel = round(r["elo"], 1)
            p.matches_padel = r["matches"]
            p.tier_id_padel = r["tier_id"]
            p.tier_name_padel = r["tier_name"]
        elif r["sport"] == "tennis":
            p.elo_tennis = round(r["elo"], 1)
            p.matches_tennis = r["matches"]
            p.tier_id_tennis = r["tier_id"]
            p.tier_name_tennis = r["tier_name"]

    return list(players.values())


@router.get("/{club_id}/players/past-participants")
def search_club_past_participants(
    club_id: str,
    q: str = "",
    user: User = Depends(get_current_user),
) -> list[dict]:
    """Search raw past-participants (no profile) who played in this club.

    Mirrors the admin ``/past-participants`` search but scoped to ``club_id`` via
    the denormalized ``player_history.club_id`` / the tournament's club, so a
    club editor can only surface players who actually competed in their club.
    Ghost/Hub-linked rows are excluded (``profile_id IS NULL``); these are the
    entries that can be materialized and merged into a registered player.

    Args:
        q: Name substring (case-insensitive). Empty returns up to 50 recents.

    Returns:
        List of ``{player_id, name, last_tournament_id, last_tournament_name,
        last_seen_at}``.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)

    pattern = f"%{q.strip()}%" if q.strip() else "%"
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT player_id, player_name AS name,
                   tournament_id AS last_tournament_id,
                   COALESCE(tournament_name, '') AS last_tournament_name,
                   updated_at AS last_seen_at
            FROM (
                SELECT ps.player_id, ps.player_name, ps.tournament_id,
                       COALESCE(t.name, '') AS tournament_name,
                       COALESCE(ps.finished_at, datetime('now')) AS updated_at
                FROM player_secrets ps
                JOIN tournaments t ON t.id = ps.tournament_id
                WHERE ps.profile_id IS NULL
                  AND t.club_id = ?
                  AND ps.player_name LIKE ?
                UNION ALL
                SELECT ph.player_id, ph.player_name, ph.entity_id AS tournament_id,
                       ph.entity_name AS tournament_name,
                       ph.finished_at AS updated_at
                FROM player_history ph
                WHERE ph.profile_id IS NULL
                  AND ph.entity_type = 'tournament'
                  AND ph.club_id = ?
                  AND ph.player_name LIKE ?
            ) combined
            GROUP BY player_id
            HAVING updated_at = MAX(updated_at)
            ORDER BY updated_at DESC
            LIMIT 50
            """,
            (club_id, pattern, club_id, pattern),
        ).fetchall()

    return [
        {
            "player_id": r["player_id"],
            "name": r["name"],
            "last_tournament_id": r["last_tournament_id"],
            "last_tournament_name": r["last_tournament_name"],
            "last_seen_at": r["last_seen_at"],
        }
        for r in rows
    ]


@router.get("/{club_id}/players/ghost-duplicates", response_model=list[GhostDuplicateGroup])
def list_ghost_duplicates(
    club_id: str,
    user: User = Depends(get_current_user),
) -> list[GhostDuplicateGroup]:
    """Return groups of ghost profiles in the club that share the same name.

    All ghost profiles linked to this club are considered, regardless of their
    ``hidden`` status.  Each group in the result has ≥ 2 members and represents
    a likely-duplicate set for the same real-world player.

    Returns:
        List of groups, each with a ``name`` and the ``profiles`` that
        share it.  Empty when no duplicates exist.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT pce.profile_id, pce.sport, pce.elo, pce.matches, pce.tier_id,
                   pp.name AS player_name, pp.email AS player_email,
                   ct.name AS tier_name
              FROM profile_club_elo pce
              JOIN player_profiles pp ON pp.id = pce.profile_id
              LEFT JOIN club_tiers ct ON ct.id = pce.tier_id
             WHERE pce.club_id = ? AND pp.is_ghost = 1 AND pp.deleted_at IS NULL
             ORDER BY LOWER(pp.name), pp.name
            """,
            (club_id,),
        ).fetchall()

    players: dict[str, ClubPlayerOut] = {}
    for r in rows:
        pid = r["profile_id"]
        if pid not in players:
            players[pid] = ClubPlayerOut(
                profile_id=pid,
                name=r["player_name"],
                email=r["player_email"],
                has_hub_profile=False,
            )
        p = players[pid]
        if r["sport"] == "padel":
            p.elo_padel = round(r["elo"], 1)
            p.matches_padel = r["matches"]
            p.tier_id_padel = r["tier_id"]
            p.tier_name_padel = r["tier_name"]
        elif r["sport"] == "tennis":
            p.elo_tennis = round(r["elo"], 1)
            p.matches_tennis = r["matches"]
            p.tier_id_tennis = r["tier_id"]
            p.tier_name_tennis = r["tier_name"]

    # Conservative suggestions only: union profiles that share a
    # normalized name (accent/case/punctuation-insensitive) OR a non-empty
    # email. Never merges automatically — the admin confirms every group.
    parent: dict[str, str] = {pid: pid for pid in players}

    def _find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: str, b: str) -> None:
        parent[_find(a)] = _find(b)

    by_name: dict[str, str] = {}
    by_email: dict[str, str] = {}
    for pid, p in players.items():
        name_key = normalize_name(p.name)
        if name_key:
            if name_key in by_name:
                _union(pid, by_name[name_key])
            else:
                by_name[name_key] = pid
        email_key = (p.email or "").strip().lower()
        if email_key:
            if email_key in by_email:
                _union(pid, by_email[email_key])
            else:
                by_email[email_key] = pid

    groups: dict[str, list[ClubPlayerOut]] = {}
    for pid, p in players.items():
        groups.setdefault(_find(pid), []).append(p)

    return [GhostDuplicateGroup(name=group[0].name, profiles=group) for group in groups.values() if len(group) >= 2]


def _filter_club_participant_ids(player_ids: list[str], club_id: str) -> list[str]:
    """Keep only ``player_id``s that actually participated in ``club_id``.

    Scoping guard for club-scoped merges: a club editor may only pull in raw
    past-participants whose history/secrets are denormalized to their own club,
    never arbitrary global players.
    """
    ids = [pid for pid in dict.fromkeys(player_ids) if pid]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    with get_db() as conn:
        rows = conn.execute(
            f"""
            SELECT DISTINCT player_id FROM (
                SELECT player_id FROM player_history
                 WHERE club_id = ? AND player_id IN ({placeholders})
                UNION
                SELECT ps.player_id FROM player_secrets ps
                  JOIN tournaments t ON t.id = ps.tournament_id
                 WHERE t.club_id = ? AND ps.player_id IN ({placeholders})
            )
            """,
            [club_id, *ids, club_id, *ids],
        ).fetchall()
    return [r["player_id"] for r in rows]


def _require_club_members(conn, club_id: str, profile_ids: list[str]) -> None:
    """Scope guard for club-editor merges: every profile must be on the club roster."""
    placeholders = ",".join("?" for _ in profile_ids)
    members = {
        r["profile_id"]
        for r in conn.execute(
            f"SELECT DISTINCT profile_id FROM profile_club_elo WHERE club_id = ? AND profile_id IN ({placeholders})",
            [club_id, *profile_ids],
        ).fetchall()
    }
    outside = [pid for pid in profile_ids if pid not in members]
    if outside:
        raise HTTPException(422, f"Profiles are not members of this club: {', '.join(outside)}")


@router.get("/{club_id}/players/merge-hub/preview", response_model=HubMergePreview)
def club_hub_merge_preview(
    club_id: str,
    primary_id: str,
    secondary_id: str,
    user: User = Depends(get_current_user),
) -> HubMergePreview:
    """Preview merging two registered club members into one profile."""
    _require_club_editor(_get_club(club_id), user)
    with get_db() as conn:
        _require_club_members(conn, club_id, [primary_id, secondary_id])
        return hub_merge_preview(conn, primary_id, secondary_id)


@router.post("/{club_id}/players/merge-hub", response_model=HubMergeResult)
async def club_merge_hub_profiles(
    club_id: str,
    req: HubMergeRequest,
    user: User = Depends(get_current_user),
) -> HubMergeResult:
    """Merge registered club member ``secondary_id`` into ``primary_id``.

    Both must be on this club's roster.  The merge itself is global (the
    secondary's other clubs and tournaments move too) — see
    ``routes_admin_players.merge_hub_profiles``.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)
    with get_db() as conn:
        _require_club_members(conn, club_id, [req.primary_id, req.secondary_id])
    result = await merge_hub_profiles(req.primary_id, req.secondary_id)
    with get_db() as conn:
        _upsert_default_club_player_rows(conn, req.primary_id, club_id, club["community_id"])
    return result


@router.post("/{club_id}/players/consolidate-ghosts", response_model=ClubPlayerOut)
async def consolidate_club_ghost_profiles(
    club_id: str,
    req: ClubGhostConsolidateRequest,
    user: User = Depends(get_current_user),
) -> ClubPlayerOut:
    """Merge multiple ghost profiles into a single canonical profile within a club.

    The first id in ``source_ids`` becomes the primary.  All participations,
    history rows, and ELO data from secondary profiles are reassigned to the
    primary, secondary profiles are deleted, and ELO is recalculated
    chronologically so the merged profile reflects the correct current rating.

    All profiles must be ghost profiles (``is_ghost = 1``).  After
    consolidation the merged profile remains visible in the club.

    Args:
        req: ``source_ids`` (≥ 2 distinct ghost profile ids) and an optional
            ``name`` to assign to the surviving profile.

    Returns:
        The updated primary profile as it appears in the club player list.

    Raises:
        HTTPException 404: One or more profiles not found.
        HTTPException 422: Fewer than 2 distinct ids, or any profile is not
            a ghost.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)

    # Raw past-participants (no profile) become ghost profiles and join the
    # merge — but only if they actually played in this club (scope guard).
    club_participant_ids = _filter_club_participant_ids(req.source_player_ids, club_id)
    materialized = materialize_participants(club_participant_ids)
    unique_ids: list[str] = list(dict.fromkeys([*req.source_ids, *materialized]))
    if len(unique_ids) < 2:
        raise HTTPException(422, "At least 2 distinct profiles/participants are required")

    primary_id = unique_ids[0]

    with get_db() as conn:
        placeholders = ",".join("?" for _ in unique_ids)
        profiles = conn.execute(
            f"SELECT id, is_ghost FROM player_profiles WHERE deleted_at IS NULL AND id IN ({placeholders})",
            unique_ids,
        ).fetchall()

        found_ids = {r["id"] for r in profiles}
        missing = set(unique_ids) - found_ids
        if missing:
            raise HTTPException(404, f"Profiles not found: {', '.join(sorted(missing))}")

        non_ghost = [r["id"] for r in profiles if not r["is_ghost"]]
        if len(non_ghost) > 1:
            raise HTTPException(
                422,
                f"At most one non-ghost (Hub) profile may be the merge target. "
                f"Non-ghost profiles: {', '.join(sorted(non_ghost))}",
            )
        ghost_only = [r["id"] for r in profiles if r["is_ghost"]]
        if not ghost_only:
            raise HTTPException(422, "At least one ghost profile must be included in the merge")

        # A Hub (non-ghost) profile, if present, becomes the primary target.
        target_is_hub = bool(non_ghost)
        if target_is_hub and primary_id != non_ghost[0]:
            primary_id = non_ghost[0]
        secondary_ids = [i for i in unique_ids if i != primary_id]

        # Scope guard: every ghost source (and a ghost primary) must belong to
        # this club, so an editor can't vacuum unrelated global ghosts. The Hub
        # target is exempt — attaching club history to it is the whole point.
        # Freshly materialized club participants are exempt too (their club ELO
        # row is created by the recompute below).
        materialized_set = set(materialized)
        club_member_ids = {
            r["profile_id"]
            for r in conn.execute(
                f"SELECT DISTINCT profile_id FROM profile_club_elo "
                f"WHERE club_id = ? AND profile_id IN ({placeholders})",
                [club_id, *unique_ids],
            ).fetchall()
        }
        to_check = [pid for pid in unique_ids if not (target_is_hub and pid == primary_id)]
        outside = [pid for pid in to_check if pid not in club_member_ids and pid not in materialized_set]
        if outside:
            raise HTTPException(422, f"Profiles are not members of this club: {', '.join(sorted(outside))}")

        if req.name:
            conn.execute(
                "UPDATE player_profiles SET name = ? WHERE id = ?",
                (req.name.strip(), primary_id),
            )

        for secondary_id in secondary_ids:
            reassign_profile_data(conn, primary_id, secondary_id)

    # The club rows below seed from the merged rating, so recalculate first.
    mark_elo_dirty([primary_id])
    await flush_elo_recalculation()

    with get_db() as conn:
        _upsert_default_club_player_rows(conn, primary_id, club_id, club["community_id"])

    with get_db() as conn:
        rows = conn.execute(
            """SELECT pce.profile_id, pce.sport, pce.elo, pce.matches, pce.tier_id,
                      pp.name AS player_name, pp.email AS player_email,
                      ct.name AS tier_name
               FROM profile_club_elo pce
               JOIN player_profiles pp ON pp.id = pce.profile_id
               LEFT JOIN club_tiers ct ON ct.id = pce.tier_id
               WHERE pce.club_id = ? AND pce.profile_id = ? AND pce.hidden = 0""",
            (club_id, primary_id),
        ).fetchall()
        profile_name_row = conn.execute("SELECT name FROM player_profiles WHERE id = ?", (primary_id,)).fetchone()

    player = ClubPlayerOut(
        profile_id=primary_id,
        name=profile_name_row["name"] if profile_name_row else primary_id,
        has_hub_profile=target_is_hub,
    )
    for r in rows:
        if r["sport"] == "padel":
            player.elo_padel = round(r["elo"], 1)
            player.matches_padel = r["matches"]
            player.tier_id_padel = r["tier_id"]
            player.tier_name_padel = r["tier_name"]
        elif r["sport"] == "tennis":
            player.elo_tennis = round(r["elo"], 1)
            player.matches_tennis = r["matches"]
            player.tier_id_tennis = r["tier_id"]
            player.tier_name_tennis = r["tier_name"]
    return player


class ClubConvertGhostRequest(BaseModel):
    """Request body for converting a ghost profile into a real Player Hub profile."""

    name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=256)
    lang: EmailLang = "en"


class ClubConvertResult(BaseModel):
    """Result of converting a ghost profile within a club."""

    profile_id: str
    name: str
    passphrase: str
    email: str = ""
    is_ghost: bool = False


@router.post("/{club_id}/players/{profile_id}/convert-ghost", response_model=ClubConvertResult)
async def club_convert_ghost_to_hub_profile(
    club_id: str,
    profile_id: str,
    req: ClubConvertGhostRequest,
    user: User = Depends(get_current_user),
) -> ClubConvertResult:
    """Convert a ghost profile into a real Player Hub profile within a club context.

    Generates a unique 3-word passphrase and sets ``is_ghost = 0``.  All
    existing participations, ELO data, and history rows are retained.
    If ``email`` is supplied, a welcome email with the new passphrase is
    sent to the player immediately.

    Args:
        club_id: Club the organizer manages.
        profile_id: ID of the ghost profile to convert.
        req: Optional ``name`` override, optional ``email``, and ``lang``.

    Returns:
        The new profile id, name, and passphrase.

    Raises:
        HTTPException 404: Profile not found.
        HTTPException 422: Profile is not a ghost.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)

    with get_db() as conn:
        row = conn.execute(
            "SELECT id, name, email, is_ghost FROM player_profiles WHERE id = ? AND deleted_at IS NULL",
            (profile_id,),
        ).fetchone()

    if row is None:
        raise HTTPException(404, "Profile not found")
    if not row["is_ghost"]:
        raise HTTPException(422, "Profile is already a real Hub profile, not a ghost")

    new_passphrase = generate_passphrase()
    with get_db() as conn:
        while conn.execute(
            "SELECT 1 FROM player_profiles WHERE passphrase = ? AND id != ?",
            (new_passphrase, profile_id),
        ).fetchone():
            new_passphrase = generate_passphrase()

    clean_name = req.name.strip() if req.name else row["name"]
    clean_email = req.email.strip() if req.email else (row["email"] or "")

    if clean_email and not is_valid_email(clean_email):
        raise HTTPException(422, "Invalid email address")

    with get_db() as conn:
        conn.execute(
            "UPDATE player_profiles SET is_ghost = 0, passphrase = ?, name = ?, email = ? WHERE id = ?",
            (new_passphrase, clean_name, clean_email, profile_id),
        )
        # Un-hide the profile in all clubs so it appears in the main roster.
        conn.execute(
            "UPDATE profile_club_elo SET hidden = 0 WHERE profile_id = ?",
            (profile_id,),
        )

    if clean_email:
        token = create_profile_token(profile_id, expires_delta=timedelta(days=365))
        verify_token = create_profile_email_verify_token(profile_id, clean_email)
        subject, html_body = render_player_space_welcome(
            name=clean_name,
            email=clean_email,
            passphrase=new_passphrase,
            access_token=token,
            verify_token=verify_token,
            lang=req.lang,
        )
        send_email_background(clean_email, subject, html_body)

    return ClubConvertResult(
        profile_id=profile_id,
        name=clean_name,
        passphrase=new_passphrase,
        email=clean_email,
        is_ghost=False,
    )


@router.patch("/{club_id}/players/{profile_id}/sport-visibility")
async def update_player_sport_visibility(
    club_id: str,
    profile_id: str,
    req: SportVisibilityUpdate,
    user: User = Depends(get_current_user),
) -> dict:
    """Toggle a player's visibility for a specific sport within the club.

    When hidden, the player is excluded from that sport's leaderboard and
    ratings.  Their match history and ELO are preserved.  Players removed
    from all sports entirely (via DELETE) must be re-added explicitly.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)
    with get_db() as conn:
        conn.execute(
            "UPDATE profile_club_elo SET hidden = ? WHERE profile_id = ? AND club_id = ? AND sport = ?",
            (1 if req.hidden else 0, profile_id, club_id, req.sport),
        )
    return {"ok": True}


@router.delete("/{club_id}/players/{profile_id}")
async def remove_player_from_club(club_id: str, profile_id: str, user: User = Depends(get_current_user)) -> dict:
    """Hide a player from the club's player list.

    Sets ``hidden = 1`` on the ``profile_club_elo`` rows for this player so
    they are excluded from the list and leaderboard.  The player is never
    re-added by the community auto-sync because ``INSERT OR UPDATE`` respects
    the existing hidden row.  Community ELO history and match records are not
    affected.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)
    with get_db() as conn:
        conn.execute(
            "UPDATE profile_club_elo SET hidden = 1 WHERE profile_id = ? AND club_id = ?",
            (profile_id, club_id),
        )
    return {"ok": True}


@router.post("/{club_id}/players/invite-lobby", response_model=BulkOperationResponse)
async def invite_players_to_lobby(
    club_id: str, req: BulkLobbyInviteRequest, user: User = Depends(get_current_user)
) -> BulkOperationResponse:
    """Send lobby invite emails to selected club players.

    Each email links directly to the registration page.  Players with a Player Hub
    session will have their name/email pre-filled by the registration form.
    The registration must belong to the same community as the club.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)

    reg = _load_registration(req.registration_id)
    if reg is None:
        raise HTTPException(404, "Registration not found")
    if reg.get("community_id") != club["community_id"]:
        raise HTTPException(422, "Registration does not belong to this club's community")

    reply_to, sender_name = _club_invite_settings(club)
    unique_profile_ids = list(dict.fromkeys(req.profile_ids))
    failures: list[BulkOperationFailure] = []
    sent = 0

    for profile_id in unique_profile_ids:
        if not _player_in_club(profile_id, club_id):
            failures.append(BulkOperationFailure(profile_id=profile_id, reason="Player not found in this club"))
            continue
        profile = _load_player_profile(profile_id)
        if profile is None:
            failures.append(BulkOperationFailure(profile_id=profile_id, reason="Player profile not found"))
            continue
        email = profile.get("email")
        if not email or not is_valid_email(email):
            failures.append(BulkOperationFailure(profile_id=profile_id, reason="Player has no valid email address"))
            continue
        subject, body = render_club_lobby_invite_email(
            club_name=club["name"],
            lobby_name=reg["name"],
            player_name=profile.get("name") or "there",
            registration_alias=reg.get("alias") or None,
            registration_id=reg["id"],
            reply_to=reply_to,
            sender_name=sender_name,
            hub_login_token=_invite_hub_login_token(profile),
        )
        send_email_background(email, subject, body, sender_name=sender_name, reply_to=reply_to)
        sent += 1

    return BulkOperationResponse(requested=len(unique_profile_ids), sent=sent, failed=failures)


@router.post("/{club_id}/players/announce", response_model=BulkOperationResponse)
async def announce_to_players(
    club_id: str, req: BulkAnnounceRequest, user: User = Depends(get_current_user)
) -> BulkOperationResponse:
    """Send a free-form announcement email to selected club players."""
    club = _get_club(club_id)
    _require_club_editor(club, user)

    reply_to, sender_name = _club_invite_settings(club)
    unique_profile_ids = list(dict.fromkeys(req.profile_ids))
    failures: list[BulkOperationFailure] = []
    sent = 0

    for profile_id in unique_profile_ids:
        if not _player_in_club(profile_id, club_id):
            failures.append(BulkOperationFailure(profile_id=profile_id, reason="Player not found in this club"))
            continue
        profile = _load_player_profile(profile_id)
        if profile is None:
            failures.append(BulkOperationFailure(profile_id=profile_id, reason="Player profile not found"))
            continue
        email = profile.get("email")
        if not email or not is_valid_email(email):
            failures.append(BulkOperationFailure(profile_id=profile_id, reason="Player has no valid email address"))
            continue
        _, body = render_club_announcement_email(
            club_name=club["name"],
            player_name=profile.get("name") or "there",
            subject=req.subject,
            message=req.message,
            reply_to=reply_to,
            sender_name=sender_name,
        )
        send_email_background(email, req.subject, body, sender_name=sender_name, reply_to=reply_to)
        sent += 1

    return BulkOperationResponse(requested=len(unique_profile_ids), sent=sent, failed=failures)


def _record_club_elo_override(
    club_id: str,
    profile_id: str,
    sport: str,
    new_elo: float,
    user: User,
    reason: str | None,
) -> None:
    """Make a manual club ELO change visible everywhere the club rating is shown.

    All club views (admin roster, public leaderboard, Player Hub club header and
    chips) prefer the latest ``player_elo_log`` row over the ``profile_club_elo``
    snapshot, so updating the snapshot alone has no visible effect once the
    player has any logged match.  Writing an ``is_manual`` log row (keyed on the
    club id) makes the override the latest rating in club scope without touching
    the match count, and lists it in the player's ELO history.  The club's own
    rating chain (:mod:`.club_elo`) starts the player's next club match from it.

    The row is owned by the profile (``player_elo_log.profile_id``), so unlinking,
    relinking or merging participations never moves the rating.  ``player_id`` is
    only a legacy key: one of the profile's tournament players, or the profile id
    for a profile that has never played.
    """
    with get_db() as conn:
        player_ids = _profile_player_ids(conn, profile_id)
        log_ids = [*player_ids, profile_id]
        placeholders = ",".join("?" for _ in log_ids)
        # The current club rating is the latest club-scope log row.  Callers
        # have already written the new value to the ``profile_club_elo``
        # snapshot, so the snapshot cannot tell whether anything changed.
        latest = conn.execute(
            f"""
            SELECT COALESCE(l.club_elo_after, l.elo_after) AS elo
              FROM player_elo_log l
         LEFT JOIN tournaments t ON t.id = l.tournament_id
             WHERE l.sport = ?
               AND ((l.is_manual = 0 AND t.club_id = ? AND l.player_id IN ({placeholders}))
                    OR (l.is_manual = 1 AND l.tournament_id = ?
                        AND (l.profile_id = ?
                             OR (l.profile_id IS NULL AND l.player_id IN ({placeholders})))))
          ORDER BY l.updated_at DESC, l.match_order DESC
             LIMIT 1
            """,
            [sport, club_id, *log_ids, club_id, profile_id, *log_ids],
        ).fetchone()
    if latest is not None:
        before = float(latest["elo"])
        if abs(before - float(new_elo)) < 1e-9:
            return
    else:
        # No club history: the club chain would start from the community rating.
        community_elo = get_profile_elo(profile_id, community_id=_get_club(club_id)["community_id"])
        before = float(community_elo[f"elo_{sport}"])
    log_manual_elo_adjustment(
        player_id=player_ids[0] if player_ids else profile_id,
        profile_id=profile_id,
        sport=sport,
        elo_before=before,
        elo_after=float(new_elo),
        adjustment_reason=reason,
        adjusted_by=user.username,
        club_id=club_id,
    )
    invalidate_leaderboard_cache(club_id)


@router.patch("/{club_id}/players/{profile_id}/elo")
async def set_player_elo(
    club_id: str, profile_id: str, req: PlayerEloUpdate, user: User = Depends(get_current_user)
) -> dict:
    """Manually set a player's ELO within the club scope."""
    club = _get_club(club_id)
    _require_club_editor(club, user)
    with get_db() as conn:
        existing = conn.execute(
            "SELECT 1 FROM profile_club_elo WHERE profile_id = ? AND club_id = ? AND sport = ?",
            (profile_id, club_id, req.sport),
        ).fetchone()
        if existing is None:
            conn.execute(
                "INSERT INTO profile_club_elo (profile_id, club_id, sport, elo, matches) VALUES (?, ?, ?, ?, 0)",
                (profile_id, club_id, req.sport, req.elo),
            )
        else:
            conn.execute(
                "UPDATE profile_club_elo SET elo = ? WHERE profile_id = ? AND club_id = ? AND sport = ?",
                (req.elo, profile_id, club_id, req.sport),
            )
    _record_club_elo_override(club_id, profile_id, req.sport, req.elo, user, None)
    return {"ok": True, "elo": req.elo}


def _club_tier_for_sport(club_id: str, tier_id: str | None, sport: str) -> dict | None:
    """Return the club tier ``tier_id`` (``None`` for "no tier"); 404/422 when unusable for ``sport``."""
    if tier_id is None:
        return None
    with get_db() as conn:
        row = conn.execute("SELECT * FROM club_tiers WHERE id = ? AND club_id = ?", (tier_id, club_id)).fetchone()
    if row is None:
        raise HTTPException(404, "Tier not found")
    tier = dict(row)
    if tier["sport"] != sport:
        raise HTTPException(422, f"This tier is for {tier['sport']}, not {sport}")
    return tier


def _apply_player_tier(
    club_id: str, profile_id: str, sport: str, tier: dict | None, apply_base_elo: bool, user: User
) -> bool:
    """Set (or clear) one player's club tier for ``sport``; return whether the base ELO was applied."""
    tier_id = tier["id"] if tier else None
    reset_elo = apply_base_elo and tier is not None
    elo_val: float = tier["base_elo"] if reset_elo else 1000.0
    with get_db() as conn:
        existing = conn.execute(
            "SELECT 1 FROM profile_club_elo WHERE profile_id = ? AND club_id = ? AND sport = ?",
            (profile_id, club_id, sport),
        ).fetchone()
        if existing is None:
            conn.execute(
                "INSERT INTO profile_club_elo (profile_id, club_id, sport, elo, matches, tier_id) VALUES (?, ?, ?, ?, 0, ?)",
                (profile_id, club_id, sport, elo_val, tier_id),
            )
        elif reset_elo:
            conn.execute(
                "UPDATE profile_club_elo SET tier_id = ?, elo = ? WHERE profile_id = ? AND club_id = ? AND sport = ?",
                (tier_id, elo_val, profile_id, club_id, sport),
            )
        else:
            conn.execute(
                "UPDATE profile_club_elo SET tier_id = ? WHERE profile_id = ? AND club_id = ? AND sport = ?",
                (tier_id, profile_id, club_id, sport),
            )
    if reset_elo:
        _record_club_elo_override(club_id, profile_id, sport, elo_val, user, f"Tier: {tier['name']}")
    return reset_elo


@router.patch("/{club_id}/players/{profile_id}/tier")
async def assign_player_tier(
    club_id: str, profile_id: str, req: PlayerTierAssign, user: User = Depends(get_current_user)
) -> dict:
    """Assign or remove a tier for a player in a specific sport within a club.

    Tiers are per-sport: padel and tennis tiers are managed independently.
    If ``apply_base_elo`` is True and a tier is set, the player's club ELO for
    the given sport is reset to the tier's base ELO.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)
    tier = _club_tier_for_sport(club_id, req.tier_id, req.sport)
    applied = _apply_player_tier(club_id, profile_id, req.sport, tier, req.apply_base_elo, user)
    return {
        "ok": True,
        "sport": req.sport,
        "tier_id": req.tier_id,
        "applied_base_elo": applied,
    }


@router.post("/{club_id}/players/bulk-tier", response_model=BulkTierResponse)
async def assign_tier_to_players(
    club_id: str, req: BulkTierAssign, user: User = Depends(get_current_user)
) -> BulkTierResponse:
    """Assign or remove one tier for several club players in a sport.

    Same rules as the single-player endpoint.  Profiles that are not in the
    club are skipped and listed in ``failed``.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)
    tier = _club_tier_for_sport(club_id, req.tier_id, req.sport)
    unique_profile_ids = list(dict.fromkeys(req.profile_ids))
    failures: list[BulkOperationFailure] = []
    updated = 0
    for profile_id in unique_profile_ids:
        if not _player_in_club(profile_id, club_id):
            failures.append(BulkOperationFailure(profile_id=profile_id, reason="Player not found in this club"))
            continue
        _apply_player_tier(club_id, profile_id, req.sport, tier, req.apply_base_elo, user)
        updated += 1
    if updated:
        invalidate_leaderboard_cache(club_id)
    return BulkTierResponse(requested=len(unique_profile_ids), updated=updated, failed=failures)


@router.post("/{club_id}/elo/recalculate")
async def recalculate_club_elo(
    club_id: str,
    from_club_ratings: bool = Query(default=False),
    user: User = Depends(get_current_user),
) -> dict:
    """Recalculate ELO for every tournament of the club, then the club's own ratings.

    Replays the club's community chain (every tournament of the community, in play
    order), and then the club rating chain once.
    Restricted to the club owner, co-editors and site admins.

    With ``from_club_ratings``, each tier or manual club rating first moves to the
    start of the earliest club tournament its player had begun before it was
    set (:func:`.club_elo.start_tournament_from_club_ratings`, oldest first), so
    the replay rates those tournaments from it.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)
    from . import state  # noqa: PLC0415

    club_tids = [tid for tid, data in list(state._tournaments.items()) if data.get("club_id") == club_id]
    moved = 0
    with deferred_club_elo():
        if from_club_ratings:
            for tid in club_tids:
                moved += start_tournament_from_club_ratings(tid)
        # The club's community chain (the club chain seeds from it), then the club chain,
        # also when no tournament had matches to replay (e.g. only tier ratings).
        await asyncio.to_thread(replay_community, club["community_id"] or "open")
        recompute_club_elo(club_id)
    recalculated = len(club_tids)
    return {"ok": True, "recalculated_tournaments": recalculated, "club_ratings_applied": moved}


# ---------------------------------------------------------------------------
# Collaborators (co-editors)
# ---------------------------------------------------------------------------


@router.get("/{club_id}/collaborators", response_model=CollaboratorListResponse)
def list_club_collaborators(club_id: str, user: User = Depends(get_current_user)) -> CollaboratorListResponse:
    """Return the list of co-editors for a club.

    Accessible to the owner, any existing co-editor, and admins.
    """
    club = _get_club(club_id)
    co_editors = get_club_co_editors(club_id)
    is_owner = club["created_by"] == user.username
    if not is_owner and user.username not in co_editors and user.role != UserRole.ADMIN:
        raise HTTPException(403, "You do not have permission to view collaborators for this club")
    return CollaboratorListResponse(collaborators=co_editors)


@router.post("/{club_id}/collaborators", response_model=CollaboratorListResponse, status_code=201)
async def add_club_collaborator(
    club_id: str,
    req: AddCollaboratorRequest,
    user: User = Depends(get_current_user),
) -> CollaboratorListResponse:
    """Grant co-editor access to a registered user.

    Only the club owner or a site admin may add collaborators.
    Raises 404 if the target username does not exist.
    Raises 409 if the target user is already the owner.
    """
    club = _get_club(club_id)
    _require_club_admin(club, user)

    target_username = req.username.strip()

    if user_store.get(target_username) is None:
        raise HTTPException(404, f"User '{target_username}' not found")

    if target_username == club["created_by"]:
        raise HTTPException(409, "The club owner cannot also be added as a co-editor")

    add_club_co_editor(club_id, target_username)
    return CollaboratorListResponse(collaborators=get_club_co_editors(club_id))


@router.delete("/{club_id}/collaborators/{username}", response_model=CollaboratorListResponse)
async def remove_club_collaborator(
    club_id: str,
    username: str,
    user: User = Depends(get_current_user),
) -> CollaboratorListResponse:
    """Revoke co-editor access from a user.

    Only the club owner or a site admin may remove collaborators.
    Silently succeeds if the user was not a co-editor.
    """
    club = _get_club(club_id)
    _require_club_admin(club, user)
    remove_club_co_editor(club_id, username)
    return CollaboratorListResponse(collaborators=get_club_co_editors(club_id))


# ---------------------------------------------------------------------------
# Email settings
# ---------------------------------------------------------------------------


@router.patch("/{club_id}/email-settings", response_model=ClubEmailSettings)
async def update_club_email_settings(
    club_id: str,
    req: ClubEmailSettings,
    user: User = Depends(get_current_user),
) -> ClubEmailSettings:
    """Update the club's default email settings (reply_to address, sender name).

    These act as defaults for all tournament emails sent within this club's
    community unless overridden by the tournament's own email settings.
    """
    club = _get_club(club_id)
    _require_club_editor(club, user)

    if req.reply_to and not is_valid_email(req.reply_to):
        raise HTTPException(422, "reply_to must be a valid email address")

    settings = {k: v for k, v in {"reply_to": req.reply_to, "sender_name": req.sender_name}.items() if v is not None}
    with get_db() as conn:
        conn.execute(
            "UPDATE clubs SET email_settings = ? WHERE id = ?",
            (json.dumps(settings), club_id),
        )
    return ClubEmailSettings(**settings)
