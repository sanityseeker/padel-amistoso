"""
Player authentication routes.

Provides endpoints for players to authenticate using their passphrase or
QR-code token, and for tournament organizers to manage player secrets.
"""

from __future__ import annotations

import asyncio

import io
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone

import segno
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..auth.deps import PlayerIdentity, get_current_player, get_current_user, require_not_demo
from ..auth.models import User
from ..auth.security import create_player_token, create_profile_token
from ..models import GPPhase, MexPhase, Player, TournamentType
from ..tournaments.player_secrets import generate_passphrase, generate_token
from ..tournaments.pozo import PozoTournament
from .club_elo import resolve_initial_strengths
from .db import get_db
from .elo_integration import elo_init_tournament
from .elo_recalc import mark_elo_dirty
from .elo_store import refresh_profile_elo
from .helpers import _require_editor_access, is_league, player_visible_matches, schedule_hidden_for
from .player_secret_store import (
    add_player_secret,
    get_contacts_for_tournament,
    get_secrets_for_tournament,
    lookup_by_passphrase,
    lookup_by_token,
    regenerate_secret,
    remove_player_secret,
    update_contact,
    update_email,
    update_lang,
)
from .schemas import EmailLang, PlayerEmailRequest
from .state import _tournaments, get_tournament_lock, rename_player_in_tournament, save_tournament

router = APIRouter(prefix="/api/tournaments", tags=["player-auth"])


# ────────────────────────────────────────────────────────────────────────────
# Rate limiting (bounded in-memory, per-IP)
# ────────────────────────────────────────────────────────────────────────────

_MAX_ATTEMPTS = 10
_WINDOW_SECONDS = 60
_MAX_TRACKED_IPS = 4096


class _BoundedRateLimiter:
    """Per-IP rate limiter with an upper bound on tracked IPs.

    Uses an OrderedDict as an LRU cache — when the IP limit is exceeded the
    oldest entry is evicted so memory usage stays bounded even under a
    distributed brute-force attack.
    """

    def __init__(self, max_attempts: int, window: float, cap: int) -> None:
        self._max_attempts = max_attempts
        self._window = window
        self._cap = cap
        self._log: OrderedDict[str, list[float]] = OrderedDict()

    def check(self, ip: str) -> None:
        now = time.monotonic()
        attempts = self._log.get(ip, [])
        attempts = [t for t in attempts if now - t < self._window]
        self._log[ip] = attempts
        self._log.move_to_end(ip)
        if len(attempts) >= self._max_attempts:
            raise HTTPException(429, "Too many failed attempts — try again later")

    def record(self, ip: str) -> None:
        attempts = self._log.get(ip, [])
        attempts.append(time.monotonic())
        self._log[ip] = attempts
        self._log.move_to_end(ip)
        while len(self._log) > self._cap:
            self._log.popitem(last=False)


_rate_limiter = _BoundedRateLimiter(_MAX_ATTEMPTS, _WINDOW_SECONDS, _MAX_TRACKED_IPS)


def _check_rate_limit(client_ip: str) -> None:
    """Raise 429 if *client_ip* exceeded the failure threshold."""
    _rate_limiter.check(client_ip)


def _record_failure(client_ip: str) -> None:
    _rate_limiter.record(client_ip)


# ────────────────────────────────────────────────────────────────────────────
# Schemas
# ────────────────────────────────────────────────────────────────────────────


class PlayerAuthRequest(BaseModel):
    """Authenticate via passphrase OR token (exactly one must be provided)."""

    passphrase: str | None = Field(default=None, min_length=1)
    token: str | None = Field(default=None, min_length=1)


class PlayerAuthResponse(BaseModel):
    access_token: str
    player_id: str
    player_name: str
    tournament_id: str
    has_hub_profile: bool = False
    hub_profile_id: str | None = None
    hub_passphrase: str | None = None
    hub_access_token: str | None = None


class PlayerContactRequest(BaseModel):
    """Payload for updating a player's contact string."""

    contact: str = Field(default="", max_length=256)


class AddPlayerRequest(BaseModel):
    """Payload for adding a new player to a running tournament."""

    name: str = Field(min_length=1, max_length=128)
    group_name: str | None = Field(
        default=None, max_length=64, description="Target group name (required for group-playoff tournaments)"
    )
    past_player_id: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "player_id of a previous tournament participant (no Player Hub profile). "
            "When provided, a ghost profile is created/reused to track ELO continuity."
        ),
    )
    member_names: list[str] = Field(
        default_factory=list,
        max_length=2,
        description="The two players of a late team (Pozo with fixed teams); `name` is then the team name",
    )


class AddedMember(BaseModel):
    """Login of one player of a late team."""

    player_id: str
    player_name: str
    passphrase: str
    token: str


# ────────────────────────────────────────────────────────────────────────────
# Public endpoints
# ────────────────────────────────────────────────────────────────────────────


@router.post("/{tid}/player-auth", response_model=PlayerAuthResponse)
async def player_auth(tid: str, req: PlayerAuthRequest, request: Request) -> PlayerAuthResponse:
    """Authenticate a player by passphrase or QR token.

    Returns a short-lived JWT that the player can use to submit scores
    for their own matches.
    """
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")

    client_ip = request.client.host if request.client else "unknown"
    _check_rate_limit(client_ip)

    if req.passphrase and req.token:
        raise HTTPException(400, "Provide either passphrase or token, not both")
    if not req.passphrase and not req.token:
        raise HTTPException(400, "Provide passphrase or token")

    player_info: dict | None = None

    if req.passphrase:
        player_info = lookup_by_passphrase(tid, req.passphrase)
    elif req.token:
        result = lookup_by_token(req.token)
        if result and result["tournament_id"] == tid:
            player_info = {"player_id": result["player_id"], "player_name": result["player_name"]}

    if player_info is None:
        _record_failure(client_ip)
        raise HTTPException(401, "Invalid passphrase or token")

    jwt_token = create_player_token(tid, player_info["player_id"])
    hub_info = _get_linked_hub_profile(tid, player_info["player_id"])
    return PlayerAuthResponse(
        access_token=jwt_token,
        player_id=player_info["player_id"],
        player_name=player_info["player_name"],
        tournament_id=tid,
        has_hub_profile=hub_info is not None,
        hub_profile_id=hub_info["profile_id"] if hub_info else None,
        hub_passphrase=hub_info["passphrase"] if hub_info else None,
        hub_access_token=(create_profile_token(hub_info["profile_id"]) if hub_info else None),
    )


def _get_linked_hub_profile(tid: str, player_id: str) -> dict | None:
    """Return ``{profile_id, passphrase}`` for the linked real Hub profile, or None."""
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT pp.id AS profile_id, pp.passphrase AS passphrase
            FROM player_secrets ps
            JOIN player_profiles pp ON pp.id = ps.profile_id
            WHERE ps.tournament_id = ? AND ps.player_id = ?
              AND ps.profile_id IS NOT NULL AND pp.is_ghost = 0
            LIMIT 1
            """,
            (tid, player_id),
        ).fetchone()
    if row is None:
        return None
    return {"profile_id": row["profile_id"], "passphrase": row["passphrase"]}


def _player_has_hub_profile(tid: str, player_id: str) -> bool:
    """Return True iff this tournament participation is linked to a real (non-ghost) Hub profile."""
    return _get_linked_hub_profile(tid, player_id) is not None


# ────────────────────────────────────────────────────────────────────────────
# Organizer-only endpoints
# ────────────────────────────────────────────────────────────────────────────


# ────────────────────────────────────────────────────────────────────────────
# Player roster management
# ────────────────────────────────────────────────────────────────────────────


# ────────────────────────────────────────────────────────────────────────────
# Ghost profile helper
# ────────────────────────────────────────────────────────────────────────────


def _get_or_create_ghost_profile(past_player_id: str, name: str) -> str:
    """Return (or create) a ghost player_profiles row for an unregistered player.

    Ghost profiles are purely internal tracking identities — no email, no
    login credentials — used so ELO can be accumulated across tournaments for
    players who have never signed up for a Player Hub account.

    The profile ID is deterministic (``ghost_<past_player_id>``) so this
    function is idempotent: calling it twice for the same player is safe.

    The ghost's rating is rebuilt immediately (callers seed new tournament
    players from it) and the link change is marked for the ELO flush, which
    replays later tournaments if the ghost's chain changed their seeds.

    Args:
        past_player_id: The ``player_id`` from a previous tournament's
            ``player_secrets`` row.
        name: The display name to use for the ghost profile.

    Returns:
        The ghost profile's ``id`` string.
    """
    ghost_id = f"ghost_{past_player_id}"
    passphrase = uuid.uuid4().hex  # unpredictable — ghost profiles cannot log in
    created_at = datetime.now(timezone.utc).isoformat()

    with get_db() as conn:
        existing = conn.execute("SELECT id FROM player_profiles WHERE id = ?", (ghost_id,)).fetchone()
        if existing is None:
            conn.execute(
                """INSERT INTO player_profiles (id, passphrase, name, email, contact, created_at, is_ghost)
                   VALUES (?, ?, ?, '', '', ?, 1)""",
                (ghost_id, passphrase, name, created_at),
            )
            # Link the previous player_secrets row to this ghost profile
            conn.execute(
                "UPDATE player_secrets SET profile_id = ? WHERE player_id = ? AND profile_id IS NULL",
                (ghost_id, past_player_id),
            )
            # Link any finished history rows too
            conn.execute(
                "UPDATE player_history SET profile_id = ? WHERE player_id = ? AND profile_id IS NULL",
                (ghost_id, past_player_id),
            )

    refresh_profile_elo(ghost_id)
    mark_elo_dirty([ghost_id])
    return ghost_id


def _seed_late_joiner(t: object, data: dict, pid: str, profile_id: str) -> None:
    """Seed a league late joiner from the linked profile's club / community rating."""
    strengths = resolve_initial_strengths(
        [pid],
        None,
        {pid: profile_id},
        data.get("sport", "padel"),
        data.get("community_id", "open"),
        data.get("club_id"),
        "elo",
    )
    if strengths:
        t.initial_strength = {**(t.initial_strength or {}), **strengths}
        t._est_cache = None


def _add_pozo_team(tid: str, data: dict, t: PozoTournament, req: AddPlayerRequest) -> dict:
    """Add a late fixed team: one entry on the ladder, a login and a rating for each member.

    The caller holds the tournament lock and saves.
    """
    name = req.name.strip()
    member_names = [n.strip() for n in req.member_names]
    if len(member_names) != 2 or not all(0 < len(n) <= 128 for n in member_names):
        raise HTTPException(422, "Give the names of both players of the team")
    if req.past_player_id:
        raise HTTPException(422, "A past participant cannot be picked for a team")
    taken = {p.name for p in t.players}
    taken.update(n for team in t.players for n in t.team_member_names.get(team.id, []))
    if name in taken:
        raise HTTPException(409, f"A player named '{name}' already exists in this tournament")
    if len(set(member_names)) != 2 or taken.intersection(member_names):
        raise HTTPException(409, "A player with this name already exists in this tournament")

    team = Player(name=name)
    _add_pozo_entry(t, team)
    members = [Player(name=n) for n in member_names]
    t.team_roster[team.id] = [m.id for m in members]
    t.team_member_names[team.id] = member_names

    added: list[AddedMember] = []
    for member in members:
        login = AddedMember(
            player_id=member.id, player_name=member.name, passphrase=generate_passphrase(), token=generate_token()
        )
        add_player_secret(tid, member.id, member.name, login.passphrase, login.token)
        added.append(login)
    elo_init_tournament(tid, [m.id for m in members], data.get("sport", "padel"))

    return {
        "player_id": team.id,
        "player_name": name,
        "passphrase": added[0].passphrase,
        "token": added[0].token,
        "group_name": None,
        "members": [login.model_dump() for login in added],
    }


def _add_pozo_entry(t: PozoTournament, entry: Player) -> None:
    try:
        t.add_player(entry)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc


def _remove_pozo_entry(tid: str, t: PozoTournament, entry_id: str) -> None:
    """Take a player or a whole team out of a running Pozo and end their logins."""
    if any(entry_id in members for members in t.team_roster.values()):
        raise HTTPException(409, "Teams are fixed: remove the whole team")
    try:
        t.remove_player(entry_id)
    except KeyError as exc:
        raise HTTPException(404, "Player not found in this tournament") from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    for player_id in t.team_roster.get(entry_id) or [entry_id]:
        remove_player_secret(tid, player_id)


@router.post("/{tid}/players")
async def add_player_to_tournament(
    tid: str,
    req: AddPlayerRequest,
    user: User = Depends(get_current_user),
) -> dict:
    """Add a new player to a running tournament (organizer/admin only).

    Generates fresh passphrase and token for the new player.  Returns the
    player ID and credentials so the admin can share them immediately.
    """
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data = _tournaments.get(tid)
        if data is None:
            raise HTTPException(404, "Tournament not found")
        t_type = data["type"]
        if t_type not in (TournamentType.MEXICANO, TournamentType.GROUP_PLAYOFF, TournamentType.POZO):
            raise HTTPException(
                409, "Adding players mid-tournament is only supported for Mexicano, Pozo and Group-Playoff formats"
            )
        t = data["tournament"]
        if str(getattr(t, "phase", "")) == GPPhase.FINISHED:
            raise HTTPException(409, "Cannot add players to a finished tournament")
        if t_type == TournamentType.GROUP_PLAYOFF and str(getattr(t, "phase", "")) != GPPhase.GROUPS:
            raise HTTPException(409, "Players can only be added during the group stage")
        if t_type == TournamentType.GROUP_PLAYOFF and not req.group_name:
            raise HTTPException(422, "group_name is required when adding a player to a Group-Playoff tournament")

        if t_type == TournamentType.POZO and t.team_roster:
            added_team = _add_pozo_team(tid, data, t, req)
            await save_tournament(tid)
            return added_team
        if req.member_names:
            raise HTTPException(422, "Only a Pozo with fixed teams takes a late team")

        name = req.name.strip()
        if any(p.name == name for p in t.players):
            raise HTTPException(409, f"A player named '{name}' already exists in this tournament")

        player = Player(name=name)
        pid = player.id

        if t_type == TournamentType.MEXICANO:
            t.add_player(player)
        elif t_type == TournamentType.POZO:
            _add_pozo_entry(t, player)
        elif t_type == TournamentType.GROUP_PLAYOFF:
            try:
                t.add_player_to_group(player, req.group_name)  # type: ignore[arg-type]
            except KeyError as exc:
                raise HTTPException(404, str(exc)) from exc
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(409, str(exc)) from exc

        passphrase = generate_passphrase()
        token = generate_token()
        add_player_secret(tid, pid, name, passphrase, token)

        if req.past_player_id:
            ghost_profile_id = _get_or_create_ghost_profile(req.past_player_id, name)
            community_id = data.get("community_id", "open")
            with get_db() as conn:
                conn.execute(
                    "UPDATE player_secrets SET profile_id = ? WHERE tournament_id = ? AND player_id = ?",
                    (ghost_profile_id, tid, pid),
                )
                for sport in ("padel", "tennis"):
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO profile_community_elo
                            (profile_id, community_id, sport, elo, matches)
                        VALUES (?, ?, ?, 1000, 0)
                        """,
                        (ghost_profile_id, community_id, sport),
                    )
            if is_league(t):
                # A league late joiner starts at 0 points and is paired from their rating.
                _seed_late_joiner(t, data, pid, ghost_profile_id)

        if t_type == TournamentType.POZO:
            # After the profile link, so that a known player starts from their rating.
            elo_init_tournament(tid, [pid], data.get("sport", "padel"))

        await save_tournament(tid)

    return {
        "player_id": pid,
        "player_name": name,
        "passphrase": passphrase,
        "token": token,
        "group_name": req.group_name,
    }


@router.delete("/{tid}/players/{player_id}")
async def remove_player_from_tournament(
    tid: str,
    player_id: str,
    user: User = Depends(get_current_user),
) -> dict:
    """Remove a player (Pozo with fixed teams: a team) from a running Mexicano or Pozo (organizer/admin only).

    The player is removed from the active roster so they are excluded from
    future round pairings.  All completed-match records and accumulated stats
    (scores, wins, losses, partner/opponent history) are intentionally
    preserved — past rounds already happened and removing those results would
    distort the leaderboard for everyone else.

    Raises 409 if the player is currently assigned to a pending or
    in-progress match, so upcoming pairings are never left incomplete.
    """
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        data = _tournaments.get(tid)
        if data is None:
            raise HTTPException(404, "Tournament not found")
        if data["type"] == TournamentType.POZO:
            _remove_pozo_entry(tid, data["tournament"], player_id)
            await save_tournament(tid)
            return {"ok": True, "player_id": player_id}
        if data["type"] != TournamentType.MEXICANO:
            raise HTTPException(409, "Removing players mid-tournament is only supported for Mexicano and Pozo")
        t = data["tournament"]
        if str(getattr(t, "phase", "")) == GPPhase.FINISHED:
            raise HTTPException(409, "Cannot remove players from a finished tournament")
        if str(getattr(t, "phase", "")) == MexPhase.PLAYOFFS:
            # A removed player could still hold a bracket slot; forfeits handle that.
            raise HTTPException(409, "Use withdrawal during play-offs")

        player = next((p for p in t.players if p.id == player_id), None)
        if player is None:
            raise HTTPException(404, "Player not found in this tournament")

        # Guard: reject removal if the player is in any pending match.
        pending = list(t.pending_matches()) + list(t.pending_playoff_matches())
        if is_league(t):
            pending += t.postponed_matches()
        for m in pending:
            if any(p.id == player_id for p in m.team1 + m.team2):
                raise HTTPException(
                    409,
                    "Cannot remove a player who is assigned to a pending match — complete or cancel that match first",
                )

        # Remove from active roster only — stats and match history are kept so
        # the leaderboard remains accurate for completed rounds.  Save the player
        # object in _removed_players so leaderboard() can still display their row.
        if not hasattr(t, "_removed_players"):
            t._removed_players = []
        t._removed_players.append(player)
        t.players = [p for p in t.players if p.id != player_id]
        t._est_cache = None

        remove_player_secret(tid, player_id)
        await save_tournament(tid)

    return {"ok": True, "player_id": player_id}


def _with_hub_account_flags(tid: str, secrets: dict[str, dict]) -> dict[str, dict]:
    """Return secret rows with current profile links and real Hub account status."""
    current_links: dict[str, str | None] = {}
    real_account_players: set[str] = set()
    player_ids = list(secrets)
    if player_ids:
        placeholders = ",".join("?" * len(player_ids))
        with get_db() as conn:
            rows = conn.execute(
                f"""SELECT ps.player_id, ps.profile_id, pp.is_ghost
                    FROM player_secrets ps
                    LEFT JOIN player_profiles pp ON pp.id = ps.profile_id
                    WHERE ps.tournament_id = ? AND ps.player_id IN ({placeholders})""",
                [tid, *player_ids],
            ).fetchall()
        current_links = {row["player_id"]: row["profile_id"] for row in rows}
        real_account_players = {row["player_id"] for row in rows if row["profile_id"] and row["is_ghost"] == 0}
    return {
        player_id: {
            **secret,
            "profile_id": current_links.get(player_id, secret.get("profile_id")),
            "hub_account_linked": player_id in real_account_players,
        }
        for player_id, secret in secrets.items()
    }


@router.get("/{tid}/player-secrets")
async def get_player_secrets(tid: str, user: User = Depends(get_current_user)) -> dict:
    """Return all player secrets for a tournament (organizer/admin only).

    Includes passphrases for display and tokens for QR code generation.
    """
    _require_editor_access(tid, user)
    secrets = _with_hub_account_flags(tid, get_secrets_for_tournament(tid))
    return {"tournament_id": tid, "players": secrets}


@router.post("/{tid}/player-secrets/regenerate/{player_id}")
async def regenerate_player_secret(
    tid: str,
    player_id: str,
    user: User = Depends(get_current_user),
) -> dict:
    """Regenerate passphrase and token for a single player (organizer/admin only)."""
    _require_editor_access(tid, user)
    new_secret = regenerate_secret(tid, player_id)
    if new_secret is None:
        raise HTTPException(404, "Player not found in this tournament")
    return {
        "player_id": player_id,
        "passphrase": new_secret.passphrase,
        "token": new_secret.token,
    }


@router.get("/{tid}/player-secrets/qr/{player_id}")
async def player_qr_code(
    tid: str,
    player_id: str,
    origin: str = "",
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Generate a QR code PNG containing the player's auto-login URL.

    The QR encodes: ``{origin}/tv/{tid}?player_token={token}``
    The frontend passes its ``window.location.origin`` via the ``origin``
    query parameter so the QR contains a full absolute URL that works
    when scanned by a phone camera.
    """
    _require_editor_access(tid, user)
    secrets = get_secrets_for_tournament(tid)
    player = secrets.get(player_id)
    if player is None:
        raise HTTPException(404, "Player not found in this tournament")

    # Build auto-login URL with the caller-supplied origin so the QR
    # contains a fully-qualified URL scannable by any device.
    token = player["token"]
    url = f"{origin}/tv/{tid}?player_token={token}"

    qr = segno.make(url)
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=6, border=2)
    buf.seek(0)
    return StreamingResponse(buf, media_type="image/png")


@router.put("/{tid}/player-secrets/{player_id}/contact")
async def update_player_contact(
    tid: str,
    player_id: str,
    req: PlayerContactRequest,
    user: User = Depends(get_current_user),
) -> dict:
    """Set the contact string for a player (organizer/admin only)."""
    _require_editor_access(tid, user)
    updated = update_contact(tid, player_id, req.contact)
    if not updated:
        raise HTTPException(404, "Player not found in this tournament")
    return {"player_id": player_id, "contact": req.contact}


class _PlayerLangRequest(BaseModel):
    lang: EmailLang


@router.put("/{tid}/player-secrets/{player_id}/lang")
async def update_player_lang(
    tid: str,
    player_id: str,
    req: _PlayerLangRequest,
    user: User = Depends(get_current_user),
) -> dict:
    """Set the email language preference for a player (organizer/admin only)."""
    _require_editor_access(tid, user)
    updated = update_lang(tid, player_id, req.lang)
    if not updated:
        raise HTTPException(404, "Player not found in this tournament")
    return {"player_id": player_id, "lang": req.lang}


@router.put("/{tid}/player-secrets/{player_id}/email")
async def update_player_email(
    tid: str,
    player_id: str,
    req: PlayerEmailRequest,
    user: User = Depends(require_not_demo),
) -> dict:
    """Set the email address for a player (organizer/admin only).

    When the supplied email matches an existing Player Hub profile the player
    is automatically linked — the tournament will appear in their Player Hub.
    """
    _require_editor_access(tid, user)
    result = update_email(tid, player_id, req.email)
    if not result["updated"]:
        raise HTTPException(404, "Player not found in this tournament")
    resp: dict = {"player_id": player_id, "email": req.email, "profile_linked": result["profile_linked"]}
    if result["profile_linked"]:
        resp["player_name"] = result["player_name"]
        resp["contact"] = result["contact"]
        if result["player_name"]:
            await asyncio.to_thread(rename_player_in_tournament, tid, player_id, result["player_name"])
    return resp


@router.get("/{tid}/player/opponents")
async def get_player_opponents(
    tid: str,
    player: PlayerIdentity | None = Depends(get_current_player),
) -> dict:
    """Return upcoming matches and co-players' contact info for the logged-in player.

    Requires a valid player JWT.  Returns all future (non-completed) matches
    that involve the authenticated player along with the name and contact of
    every other player in those matches.
    """
    if not isinstance(player, PlayerIdentity):
        raise HTTPException(401, "Player authentication required")
    if player.tournament_id != tid:
        raise HTTPException(403, "Token is for a different tournament")
    if tid not in _tournaments:
        raise HTTPException(404, "Tournament not found")

    if schedule_hidden_for(tid, None):
        return {"opponents": []}

    tournament_data = _tournaments[tid]
    t = tournament_data["tournament"]
    t_type = tournament_data["type"]
    player_id = player.player_id

    # Build set of composite team PIDs that this player belongs to (GP team mode).
    team_roster: dict[str, list[str]] = getattr(t, "team_roster", {}) or {}
    player_teams: set[str] = {team_pid for team_pid, members in team_roster.items() if player_id in members}

    def _player_in_side(side: list) -> bool:
        for p in side:
            if p.id == player_id or p.id in player_teams:
                return True
        return False

    # Collect all future non-completed matches with full teams.
    pending_matches: list = []
    if t_type == TournamentType.MEXICANO:
        pending_matches = [m for m in t.pending_matches() if m.team1 and m.team2]
        if is_league(t):
            # Draft rounds stay hidden; postponed matches still need arranging.
            pending_matches = player_visible_matches(t, pending_matches + t.postponed_matches())
        pending_matches += [m for m in t.pending_playoff_matches() if m.team1 and m.team2]
    elif t_type == TournamentType.GROUP_PLAYOFF:
        pending_matches = [m for m in t.pending_group_matches() if m.team1 and m.team2]
        pending_matches += [m for m in t.pending_playoff_matches() if m.team1 and m.team2]
    elif t_type == TournamentType.PLAYOFF:
        pending_matches = [m for m in t.pending_matches() if m.team1 and m.team2]
    elif t_type == TournamentType.POZO:
        # The current round, then the play-offs; a resting player has no match.
        pending_matches = t.pending_matches() + [m for m in t.pending_playoff_matches() if m.team1 and m.team2]

    my_matches = [m for m in pending_matches if _player_in_side(m.team1) or _player_in_side(m.team2)]

    contacts = get_contacts_for_tournament(tid)
    secrets = get_secrets_for_tournament(tid)

    result: list[dict] = []
    seen: set[tuple[str, str]] = set()  # (player_id, match_id) dedup

    for m in my_matches:
        for p in m.team1 + m.team2:
            if p.id == player_id or p.id in player_teams:
                continue
            # Expand composite team to its individual member IDs.
            members = team_roster.get(p.id)
            ids_to_add = members if members else [p.id]
            for pid in ids_to_add:
                key = (pid, m.id)
                if key in seen:
                    continue
                seen.add(key)
                sec = secrets.get(pid, {})
                result.append(
                    {
                        "player_id": pid,
                        "name": sec.get("name") or p.name,
                        "contact": contacts.get(pid, ""),
                        "match_id": m.id,
                        "round_number": getattr(m, "round_number", 0),
                    }
                )

    return {"opponents": result}
