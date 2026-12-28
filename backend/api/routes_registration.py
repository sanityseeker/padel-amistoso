"""
Registration lobby routes.

Allows admins to create shareable registration links where players can
self-register before a tournament is created. Once registrations are
collected, the admin converts the lobby into a real tournament — player
IDs, passphrases, and tokens carry over so the same code works for
scoring.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sqlite3
import uuid
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from .. import config
from .rate_limit import BoundedRateLimiter
from ..auth.deps import ProfileIdentity, get_current_profile, get_current_user, require_not_demo
from ..auth.models import User, UserRole
from ..email import (
    is_configured as email_is_configured,
    is_valid_email,
    render_cancellation_email,
    render_credentials_email,
    render_organizer_message_email,
    render_registration_confirmation,
    render_waitlist_spot_email,
    send_email,
    send_email_background,
    send_emails,
)
from ..email_transport import OutgoingEmail
from ..models import Court, GPPhase, Player, QuestionType, Sport, TournamentType
from ..tournaments import GroupPlayoffTournament, PlayoffTournament
from ..tournaments.player_secrets import generate_passphrase, generate_token
from ..tournaments.pozo import PozoTournament
from ..tournaments.pozo.ladder import per_court
from .db import add_co_editor, get_db, get_registration_co_editors, get_shared_registration_ids
from .calendar_file import calendar_link, calendar_response
from .elo_integration import elo_init_tournament
from .partner_notices import send_partner_notices
from .partner_store import (
    PartnerError,
    PartnerNotice,
    admin_partners,
    bind_name,
    name_partner,
    paired_ids,
    partner_state,
    release_player,
    resolve_partner,
)
from .partner_store import normalize_name as _normalize_name
from .event_time import EventDetails, apply_event_patch, format_when
from .club_elo import resolve_initial_strengths, team_strength
from .routes_mex import build_mexicano_engine
from .routes_pozo import apply_pozo_defaults, build_pozo_engine
from .routes_round_timer import set_up_timer
from .helpers import (
    _require_club_join_access,
    _store_tournament,
    align_community_to_club,
    get_scope_branding as _get_scope_branding,
    revalidate_scope_for_community,
)
from . import payments_store as _payments
from .player_secret_store import (
    lookup_registrant_by_passphrase,
    lookup_registrant_by_token,
    lookup_profile_by_passphrase,
)
from .schemas import (
    PartnerStateOut,
    AdminRegistrantIn,
    ClaimParticipationRequest,
    ConvertRegistrationRequest,
    EmailSettings,
    FilterConditionDef,
    FindByNameRequest,
    LinkedTournamentOut,
    LobbyEmailSettings,
    LobbyEmailSettingsRequest,
    NotificationMethods,
    ParticipationClaimOut,
    ParticipationMatchOut,
    QuestionDef,
    RegistrantAdminOut,
    RegistrantAnswersUpdateIn,
    RegistrantIn,
    RegistrantLoginIn,
    RegistrantLoginOut,
    RegistrantPatch,
    RegistrantPublicOut,
    MarkAnswerChangesSeenRequest,
    RegistrationAnswerChangeOut,
    RegistrationAnswerDelta,
    RegistrationAdminOut,
    RegistrationCreate,
    RegistrationPublicOut,
    RegistrationUpdate,
    SendMessageEmailsRequest,
    SetAliasRequest,
    SetCommunityRequest,
    TournamentEmailSettings,
    PozoOptions,
)
from .organizer_alerts import notify_signup, notify_signup_cancelled
from .profile_erasure import drop_deleted, is_deleted_name, is_deleted_profile
from .sse import notify_global
from .state import allocate_tournament_id, get_tournament_lock, save_tournament, _tournaments

router = APIRouter(prefix="/api/registrations", tags=["registrations"])

logger = logging.getLogger(__name__)

_CREATE_MAX_ATTEMPTS = config.CREATE_RATE_LIMIT
_CREATE_WINDOW_SECONDS = 60
_CREATE_MAX_TRACKED_IPS = 4096

_PUBLIC_REGISTER_MAX_ATTEMPTS = 60
_PUBLIC_PASSCODE_MAX_ATTEMPTS = 90
_PUBLIC_WINDOW_SECONDS = 60
_PUBLIC_MAX_TRACKED_IPS = 4096

_create_rate_limiter = BoundedRateLimiter(
    max_attempts=_CREATE_MAX_ATTEMPTS,
    window_seconds=_CREATE_WINDOW_SECONDS,
    max_tracked_ips=_CREATE_MAX_TRACKED_IPS,
)

_email_send_rate_limiter = BoundedRateLimiter(
    max_attempts=30,
    window_seconds=60,
    max_tracked_ips=4096,
)

_public_register_rate_limiter = BoundedRateLimiter(
    max_attempts=_PUBLIC_REGISTER_MAX_ATTEMPTS,
    window_seconds=_PUBLIC_WINDOW_SECONDS,
    max_tracked_ips=_PUBLIC_MAX_TRACKED_IPS,
)

_public_passphrase_rate_limiter = BoundedRateLimiter(
    max_attempts=_PUBLIC_PASSCODE_MAX_ATTEMPTS,
    window_seconds=_PUBLIC_WINDOW_SECONDS,
    max_tracked_ips=_PUBLIC_MAX_TRACKED_IPS,
)

# Name autosuggest fires on every debounced keystroke, so it needs more
# headroom than the passphrase limiter (results are names-only and capped).
_find_by_name_rate_limiter = BoundedRateLimiter(
    max_attempts=240,
    window_seconds=_PUBLIC_WINDOW_SECONDS,
    max_tracked_ips=_PUBLIC_MAX_TRACKED_IPS,
)

_registration_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


async def _send_emails_bounded(jobs: list[tuple[str, str, str]], es: EmailSettings) -> tuple[int, int]:
    """Send ``(recipient, subject, body)`` jobs as one bulk send; return (sent, failed).

    ``send_emails`` uses the Resend batch API when available and sends one by
    one (bounded concurrency) through SMTP otherwise.
    """
    emails = [
        OutgoingEmail(to=to, subject=subject, html_body=body, sender_name=es.sender_name, reply_to=es.reply_to)
        for to, subject, body in jobs
    ]
    results = await send_emails(emails)
    sent = sum(results)
    return sent, len(results) - sent


# Dedicated lock for registration ID allocation/insertion — mirrors
# ``_id_allocation_lock`` in ``state.py`` for tournament IDs.
_reg_id_allocation_lock: asyncio.Lock = asyncio.Lock()

_REGISTRATION_ID_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
_REGISTRATION_ID_LEN = 8
_REGISTRATION_ID_MAX_ATTEMPTS = 32


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _get_registration_lock(registration_id: str) -> asyncio.Lock:
    return _registration_locks[registration_id]


def _email_requirement(reg: dict) -> str:
    value = (reg.get("email_requirement") or "optional").strip().lower()
    if value in {"required", "optional", "disabled"}:
        return value
    return "optional"


# ────────────────────────────────────────────────────────────────────────────
# Helpers
# ────────────────────────────────────────────────────────────────────────────


def _candidate_registration_id() -> str:
    """Return a short candidate registration ID (e.g. ``"rg_8k3w9q2h"``)."""
    suffix = "".join(secrets.choice(_REGISTRATION_ID_ALPHABET) for _ in range(_REGISTRATION_ID_LEN))
    return f"rg_{suffix}"


def _registration_id_exists(rid: str) -> bool:
    """Return True if *rid* already exists in the registrations table."""
    with get_db() as conn:
        row = conn.execute("SELECT 1 FROM registrations WHERE id = ? LIMIT 1", (rid,)).fetchone()
        return row is not None


def _next_registration_id() -> str:
    """Return a short unique registration ID."""
    for _ in range(_REGISTRATION_ID_MAX_ATTEMPTS):
        rid = _candidate_registration_id()
        if not _registration_id_exists(rid):
            return rid
    return _candidate_registration_id()


_EVENT_FIELDS = ("starts_at", "ends_at", "timezone", "location")


def is_full(max_players: int | None, count: int) -> bool:
    """True when a lobby with this player limit takes no more self sign-ups."""
    return max_players is not None and count >= max_players


def insert_registrant(
    conn: sqlite3.Connection,
    *,
    reg_id: str,
    player_id: str,
    player_name: str,
    passphrase: str,
    token: str,
    answers_json: str | None,
    email: str,
    now: str,
    profile_id: str | None,
    lang: str,
    enforce_limit: bool,
) -> None:
    """Add one registrant. With *enforce_limit*, a full lobby raises 400.

    The limit is checked inside the INSERT and read at that moment, so two requests
    cannot both take the last spot. Organizers pass ``enforce_limit=False``.
    """
    cursor = conn.execute(
        """INSERT INTO registrants
           (registration_id, player_id, player_name, passphrase, token, answers, email, registered_at, profile_id, lang)
           SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
           WHERE ? = 0 OR NOT EXISTS (
               SELECT 1 FROM registrations r WHERE r.id = ? AND r.max_players IS NOT NULL
                  AND (SELECT COUNT(*) FROM registrants x WHERE x.registration_id = r.id) >= r.max_players
           )""",
        (
            reg_id,
            player_id,
            player_name,
            passphrase,
            token,
            answers_json,
            email,
            now,
            profile_id,
            lang,
            int(enforce_limit),
            reg_id,
        ),
    )
    if cursor.rowcount == 0:
        # 400, not 409: the sign-up page reads every 409 as a duplicate name.
        raise HTTPException(400, "This sign-up is full.")


@contextmanager
def partner_errors() -> Iterator[None]:
    """Turn a refused partner action into its HTTP error."""
    try:
        yield
    except PartnerError as exc:
        raise HTTPException(exc.status, exc.detail) from exc


def _partner_state_for(reg: dict, player_id: str) -> PartnerStateOut | None:
    """One player's partner state; ``None`` when the lobby has partner sign-up off."""
    if not reg.get("partner_signup"):
        return None
    with get_db() as conn:
        return partner_state(conn, reg["id"], player_id)


def _send_notices(reg: dict, notices: list[PartnerNotice]) -> None:
    """Send partner messages after the transaction; none while the switch is off."""
    if notices and reg.get("partner_signup"):
        send_partner_notices(reg, _get_reg_email_settings(reg), notices)


def _delete_registrant_row(conn: sqlite3.Connection, reg_id: str, player_id: str) -> list[PartnerNotice] | None:
    """Release the partner links and delete the row; ``None`` when there is no such row.

    Runs with the switch off too, so that no half pair comes back when it is turned on again.
    """
    row = conn.execute(
        "SELECT player_name FROM registrants WHERE registration_id = ? AND player_id = ?", (reg_id, player_id)
    ).fetchone()
    if row is None:
        return None
    notices = release_player(conn, reg_id, player_id, row["player_name"])
    conn.execute("DELETE FROM registrants WHERE registration_id = ? AND player_id = ?", (reg_id, player_id))
    return notices


def _event_email_fields(reg: dict, lang: str) -> dict[str, str]:
    """Date, place and calendar link of a lobby, as the confirmation email takes them."""
    details = EventDetails.from_row(reg)
    return {
        "when": format_when(details, lang),
        "location": details.location or "",
        "calendar_url": calendar_link("registrations", reg["id"]) if details.starts_at else "",
    }


def _get_registration(rid: str) -> dict:
    """Load a registration row or raise 404.  Resolves aliases too."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM registrations WHERE id = ?", (rid,)).fetchone()
        if row is None:
            row = conn.execute("SELECT * FROM registrations WHERE alias = ?", (rid,)).fetchone()
    if row is None:
        raise HTTPException(404, "Registration not found")
    return dict(row)


def _get_registrants(rid: str) -> list[dict]:
    """Load all registrants for a registration."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM registrants WHERE registration_id = ? ORDER BY registered_at",
            (rid,),
        ).fetchall()
    return [dict(r) for r in rows]


def _require_registration_owner(reg: dict, user: User) -> None:
    """Raise 403 if *user* neither owns the registration nor is an admin.

    Use this only for destructive or share-management operations that should
    be restricted to the original owner.
    """
    if user.role == UserRole.ADMIN:
        return
    if reg.get("owner") != user.username:
        raise HTTPException(403, "You do not have permission to modify this registration")


def _require_registration_editor(reg: dict, user: User) -> None:
    """Raise 403 if *user* may not edit the registration.

    Allowed callers:
    - Admin users (bypass all ownership checks)
    - The registration owner
    - Users that have been granted co-editor access via ``registration_shares``
    """
    if user.role == UserRole.ADMIN:
        return
    if reg.get("owner") == user.username:
        return
    if user.username in get_registration_co_editors(reg["id"]):
        return
    raise HTTPException(403, "You do not have permission to modify this registration")


def _parse_questions(raw: str | None) -> list[QuestionDef]:
    """Deserialise the JSON *questions* column into ``QuestionDef`` models."""
    if not raw:
        return []
    return [QuestionDef(**q) for q in json.loads(raw)]


def _parse_answers(raw: str | None) -> dict[str, str]:
    """Deserialise the JSON *answers* column into a dict."""
    if not raw:
        return {}
    return json.loads(raw)


def _record_answer_changes(
    conn: sqlite3.Connection,
    registration_id: str,
    player_id: str,
    player_name: str,
    questions: list[QuestionDef],
    previous_answers: dict[str, str],
    new_answers: dict[str, str],
    changed_at: str,
) -> bool:
    """Log the questions whose answer changed; returns whether anything was logged."""
    labels = {question.key: question.label for question in questions}
    keys = dict.fromkeys([*labels, *previous_answers, *new_answers])
    changes: list[RegistrationAnswerDelta] = []
    for key in keys:
        previous = previous_answers.get(key) or None
        current = new_answers.get(key) or None
        if previous == current:
            continue
        change = "added" if previous is None else "removed" if current is None else "changed"
        changes.append(
            RegistrationAnswerDelta(
                question_key=key,
                question_label=labels.get(key, key),
                change=change,
                previous_answer=previous,
                new_answer=current,
            )
        )
    if changes:
        conn.execute(
            """INSERT INTO registration_answer_changes
               (registration_id, player_id, player_name, changed_at, changes)
               VALUES (?, ?, ?, ?, ?)""",
            (
                registration_id,
                player_id,
                player_name,
                changed_at,
                json.dumps([change.model_dump() for change in changes]),
            ),
        )
    return bool(changes)


def _answer_changes_seen_id(conn: sqlite3.Connection, registration_id: str, username: str) -> int:
    row = conn.execute(
        "SELECT last_seen_id FROM registration_answer_seen WHERE registration_id = ? AND username = ?",
        (registration_id, username),
    ).fetchone()
    return row["last_seen_id"] if row else 0


def _answer_changes_cleared_id(conn: sqlite3.Connection, registration_id: str, username: str) -> int:
    row = conn.execute(
        "SELECT cleared_id FROM registration_answer_seen WHERE registration_id = ? AND username = ?",
        (registration_id, username),
    ).fetchone()
    return row["cleared_id"] if row else 0


def _newest_answer_change_id(conn: sqlite3.Connection, registration_id: str) -> int:
    return conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM registration_answer_changes WHERE registration_id = ?",
        (registration_id,),
    ).fetchone()[0]


def _unseen_answer_counts(registration_ids: list[str], username: str) -> dict[str, int]:
    """Answer changes newer than *username*'s seen marker, per lobby (lobbies without any are left out)."""
    if not registration_ids:
        return {}
    placeholders = ",".join("?" * len(registration_ids))
    with get_db() as conn:
        rows = conn.execute(
            f"""SELECT c.registration_id AS rid, COUNT(*) AS n
                FROM registration_answer_changes c
                LEFT JOIN registration_answer_seen s
                  ON s.registration_id = c.registration_id AND s.username = ?
                WHERE c.registration_id IN ({placeholders}) AND c.id > COALESCE(s.last_seen_id, 0)
                GROUP BY c.registration_id""",
            (username, *registration_ids),
        ).fetchall()
    return {row["rid"]: row["n"] for row in rows}


def _validate_answers(questions: list[QuestionDef], answers: dict[str, str]) -> None:
    """Validate answers against question definitions.

    Checks required fields and validates multichoice answers contain only
    valid choices encoded as a JSON array string.
    """
    for q in questions:
        value = answers.get(q.key)
        if q.required and not value:
            raise HTTPException(400, f"Answer required for: {q.label}")
        if value and q.type == QuestionType.MULTICHOICE and q.choices:
            try:
                selected = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                raise HTTPException(400, f"Invalid answer format for: {q.label}")
            if not isinstance(selected, list):
                raise HTTPException(400, f"Invalid answer format for: {q.label}")
            allowed = set(q.choices)
            for item in selected:
                if item not in allowed:
                    raise HTTPException(400, f"Invalid choice '{item}' for: {q.label}")
            if q.required and len(selected) == 0:
                raise HTTPException(400, f"Answer required for: {q.label}")


def _parse_participant_filter(raw: str | None) -> list[FilterConditionDef]:
    """Deserialise the JSON *participant_filter* column into condition models."""
    if not raw:
        return []
    try:
        return [FilterConditionDef(**c) for c in json.loads(raw)]
    except (json.JSONDecodeError, TypeError, ValueError):
        return []


def _multichoice_selection(value: str) -> list[str]:
    """Parse a multichoice answer (JSON array string) into a list of choices."""
    try:
        selected = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return []
    return selected if isinstance(selected, list) else []


def _answer_matches_condition(cond: FilterConditionDef, value: str | None, question: QuestionDef | None) -> bool:
    """Return True when a registrant's *value* for one question satisfies *cond*.

    A missing/empty answer fails every operator. This mirrors the client-side
    evaluation in ``frontend/admin-app/src/features/lobbies/filter.ts``
    (``matches``) — keep both in sync.
    """
    if not value:
        return False
    is_multichoice = question is not None and question.type == QuestionType.MULTICHOICE
    if is_multichoice:
        selected = _multichoice_selection(value)
        if cond.op == "answered":
            return len(selected) > 0
        if cond.op == "any_of":
            return any(item in cond.values for item in selected)
        # contains/range on a multichoice answer: match against the joined text
        value = ", ".join(str(s) for s in selected)
        if not value:
            return False
    if cond.op == "answered":
        return bool(value.strip())
    if cond.op == "any_of":
        return value in cond.values
    if cond.op == "contains":
        needle = cond.text.strip().lower()
        return bool(needle) and needle in value.lower()
    if cond.op == "range":
        try:
            num = float(value.strip().replace(",", "."))
        except ValueError:
            return False
        if cond.min_value is not None and num < cond.min_value:
            return False
        return not (cond.max_value is not None and num > cond.max_value)
    return False


def _eligible_player_ids(reg: dict, registrants: list[dict]) -> list[str]:
    """Player IDs of registrants passing every participant-filter condition.

    All registrants are eligible when no filter is stored.
    """
    conditions = _parse_participant_filter(reg.get("participant_filter"))
    if not conditions:
        return [r["player_id"] for r in registrants]
    questions_by_key = {q.key: q for q in _parse_questions(reg.get("questions"))}
    eligible: list[str] = []
    for r in registrants:
        answers = _parse_answers(r.get("answers"))
        if all(_answer_matches_condition(c, answers.get(c.key), questions_by_key.get(c.key)) for c in conditions):
            eligible.append(r["player_id"])
    return eligible


def _parse_tids(raw: str | None) -> list[str]:
    """Deserialise the JSON *converted_to_tids* column into a list of tournament IDs."""
    if not raw:
        return []
    try:
        result = json.loads(raw)
        return result if isinstance(result, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _get_assigned_player_ids(tids: list[str]) -> list[str]:
    """Return distinct player IDs already assigned to any of the given tournaments."""
    if not tids:
        return []
    placeholders = ",".join("?" * len(tids))
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT DISTINCT player_id FROM player_secrets WHERE tournament_id IN ({placeholders})",
            tids,
        ).fetchall()
    return [r["player_id"] for r in rows]


def _get_player_tournament_map(tids: list[str]) -> dict[str, list[str]]:
    """Return a mapping of player_id → list of tournament IDs they appear in (from *tids*)."""
    if not tids:
        return {}
    placeholders = ",".join("?" * len(tids))
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT player_id, tournament_id FROM player_secrets WHERE tournament_id IN ({placeholders})",
            tids,
        ).fetchall()
    result: dict[str, list[str]] = {}
    for row in rows:
        result.setdefault(row["player_id"], []).append(row["tournament_id"])
    return result


def _get_registrant_counts(registration_ids: list[str]) -> dict[str, int]:
    """Return registrant counts keyed by registration ID."""
    if not registration_ids:
        return {}
    placeholders = ",".join("?" for _ in registration_ids)
    with get_db() as conn:
        rows = conn.execute(
            f"""SELECT registration_id, COUNT(*) AS c
                FROM registrants
                WHERE registration_id IN ({placeholders})
                GROUP BY registration_id""",
            registration_ids,
        ).fetchall()
    return {row["registration_id"]: row["c"] for row in rows}


def _is_finished(tid: str) -> bool:
    """True when a linked tournament is finished (or no longer in memory)."""
    tournament_data = _tournaments.get(tid)
    if tournament_data is None:
        return True
    tournament = tournament_data.get("tournament")
    return str(getattr(tournament, "phase", "")) == GPPhase.FINISHED


def _get_linked_tournaments_by_registration(
    tids_by_registration: dict[str, list[str]],
) -> dict[str, list[LinkedTournamentOut]]:
    """Return linked tournament metadata grouped by registration ID."""
    all_tids = []
    for tids in tids_by_registration.values():
        all_tids.extend(tids)
    unique_tids = list(dict.fromkeys(all_tids))

    rows_by_id: dict[str, dict[str, str | None]] = {}
    if unique_tids:
        placeholders = ",".join("?" for _ in unique_tids)
        with get_db() as conn:
            rows = conn.execute(
                f"SELECT id, name, type FROM tournaments WHERE id IN ({placeholders})",
                unique_tids,
            ).fetchall()
        rows_by_id = {
            row["id"]: {
                "name": row["name"],
                "type": row["type"],
            }
            for row in rows
        }

    return {
        rid: [
            LinkedTournamentOut(
                id=tid,
                name=rows_by_id[tid]["name"],
                type=rows_by_id[tid]["type"],
                finished=_is_finished(tid),
            )
            for tid in tids
            if tid in rows_by_id
        ]
        for rid, tids in tids_by_registration.items()
    }


def _get_linked_tournaments(tids: list[str]) -> list[LinkedTournamentOut]:
    """Return linked tournament metadata preserving the order of ``tids``."""
    if not tids:
        return []

    placeholders = ",".join("?" for _ in tids)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT id, name, type FROM tournaments WHERE id IN ({placeholders})",
            tids,
        ).fetchall()

    rows_by_id = {
        row["id"]: {
            "name": row["name"],
            "type": row["type"],
        }
        for row in rows
    }

    return [
        LinkedTournamentOut(
            id=tid,
            name=rows_by_id[tid]["name"],
            type=rows_by_id[tid]["type"],
            finished=_is_finished(tid),
        )
        for tid in tids
        if tid in rows_by_id
    ]


# ────────────────────────────────────────────────────────────────────────────
# Admin endpoints (authenticated)
# ────────────────────────────────────────────────────────────────────────────


@router.post("")
async def create_registration(
    req: RegistrationCreate, request: Request, user: User = Depends(require_not_demo)
) -> dict:
    """Create a new registration lobby."""
    client_ip = _client_ip(request)
    _create_rate_limiter.check(client_ip, "Too many registration creation attempts — try again later")
    _create_rate_limiter.record(client_ip)
    now = datetime.now(timezone.utc).isoformat()
    _require_club_join_access(req.club_id, user)
    event = apply_event_patch(EventDetails(), req)
    questions_json = json.dumps([q.model_dump() for q in req.questions]) if req.questions else None
    async with _reg_id_allocation_lock:
        rid = _next_registration_id()
        try:
            with get_db() as conn:
                community_id, club_id = align_community_to_club(conn, req.community_id, req.club_id)
                conn.execute(
                    """INSERT INTO registrations
                       (id, name, owner, open, join_code, questions, description, message, listed, sport, auto_send_email, email_requirement, community_id, club_id, created_at,
                        starts_at, ends_at, timezone, location, max_players, partner_signup)
                       VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        rid,
                        req.name,
                        user.username,
                        req.join_code,
                        questions_json,
                        req.description,
                        req.message,
                        1 if req.listed else 0,
                        req.sport.value,
                        1 if req.auto_send_email else 0,
                        req.email_requirement,
                        community_id,
                        club_id,
                        now,
                        event.starts_at,
                        event.ends_at,
                        event.timezone,
                        event.location,
                        req.max_players,
                        1 if req.partner_signup else 0,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "Could not allocate a unique registration ID") from exc
    return {"id": rid, "name": req.name}


@router.get("")
def list_registrations(
    include_archived: bool = Query(default=False),
    user: User = Depends(get_current_user),
) -> list[dict]:
    """List registrations owned by or shared with the current user (admins see all)."""
    shared_ids: set[str] = set()
    where: list[str] = []
    params: list = []
    if user.role != UserRole.ADMIN:
        shared_ids = set(get_shared_registration_ids(user.username))
        if shared_ids:
            placeholders = ",".join("?" * len(shared_ids))
            where.append(f"(owner = ? OR id IN ({placeholders}))")
            params.extend([user.username, *shared_ids])
        else:
            where.append("owner = ?")
            params.append(user.username)
    if not include_archived:
        where.append("archived = 0")
    sql = "SELECT * FROM registrations"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC"
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    reg_ids = [row["id"] for row in rows]
    registrant_counts = _get_registrant_counts(reg_ids)
    latest_answer_change_ids: dict[str, int] = {}
    if reg_ids:
        placeholders = ",".join("?" * len(reg_ids))
        with get_db() as conn:
            changes = conn.execute(
                f"""SELECT registration_id, MAX(id) AS latest_id
                    FROM registration_answer_changes
                    WHERE registration_id IN ({placeholders})
                    GROUP BY registration_id""",
                reg_ids,
            ).fetchall()
        latest_answer_change_ids = {row["registration_id"]: row["latest_id"] for row in changes}
    # New answers are flagged only on lobbies this user runs, not on every
    # lobby a platform admin can list.
    own_ids = shared_ids if user.role != UserRole.ADMIN else set(get_shared_registration_ids(user.username))
    unseen_answer_counts = _unseen_answer_counts(
        [row["id"] for row in rows if row["owner"] == user.username or row["id"] in own_ids], user.username
    )

    result = []
    branding_cache: dict[tuple[str, str | None], dict[str, str | None]] = {}
    for row in rows:
        r = dict(row)
        r.pop("admin_notes", None)
        community_id = r.get("community_id", "open")
        branding = _get_scope_branding(community_id, r.get("club_id"), branding_cache)
        r["registrant_count"] = registrant_counts.get(r["id"], 0)
        r["latest_answer_change_id"] = latest_answer_change_ids.get(r["id"])
        r["unseen_answer_changes"] = unseen_answer_counts.get(r["id"], 0)
        r["open"] = bool(r.get("open", 0))
        r["listed"] = bool(r.get("listed", 0))
        r["partner_signup"] = bool(r.get("partner_signup", 0))
        r["archived"] = bool(r.get("archived", 0))
        r["email_requirement"] = _email_requirement(r)
        r["full"] = is_full(r.get("max_players"), r["registrant_count"])
        r["converted_to_tids"] = _parse_tids(r.get("converted_to_tids"))
        r["shared"] = r["id"] in shared_ids
        r["community_name"] = branding["community_name"]
        r["club_name"] = branding["club_name"]
        r["club_logo_url"] = branding["club_logo_url"]
        result.append(r)
    return result


@router.get("/public", response_model=list[RegistrationPublicOut])
def list_public_registrations() -> list[RegistrationPublicOut]:
    """Return all open, publicly listed registrations.

    Directory listing only: registrant *names* are deliberately omitted
    (``registrants=[]``) — the directory UI shows counts, and exposing every
    participant name across all lobbies in one unauthenticated response would
    allow trivial name enumeration.  The per-lobby ``GET /{rid}/public``
    endpoint still returns the names for the lobby the visitor opened.
    """
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM registrations WHERE open = 1 AND listed = 1 AND archived = 0 ORDER BY created_at DESC",
        ).fetchall()
    registrations = [dict(row) for row in rows]
    reg_ids = [registration["id"] for registration in registrations]
    registrant_counts = _get_registrant_counts(reg_ids)
    tids_by_registration = {
        registration["id"]: _parse_tids(registration.get("converted_to_tids")) for registration in registrations
    }
    linked_by_registration = _get_linked_tournaments_by_registration(tids_by_registration)

    result: list[RegistrationPublicOut] = []
    branding_cache: dict[tuple[str, str | None], dict[str, str | None]] = {}
    for r in registrations:
        community_id = r.get("community_id", "open")
        branding = _get_scope_branding(community_id, r.get("club_id"), branding_cache)
        tids = tids_by_registration[r["id"]]
        linked_tournaments = linked_by_registration[r["id"]]
        result.append(
            RegistrationPublicOut(
                id=r["id"],
                name=r["name"],
                open=True,
                questions=_parse_questions(r.get("questions")),
                join_code_required=r.get("join_code") is not None,
                description=r.get("description"),
                message=r.get("message"),
                converted=len(tids) > 0,
                converted_to_tid=tids[0] if tids else None,
                converted_to_tids=tids,
                linked_tournaments=linked_tournaments,
                listed=True,
                archived=bool(r.get("archived", 0)),
                sport=r.get("sport", Sport.PADEL),
                email_requirement=_email_requirement(r),
                registrant_count=registrant_counts.get(r["id"], 0),
                max_players=r.get("max_players"),
                full=is_full(r.get("max_players"), registrant_counts.get(r["id"], 0)),
                **EventDetails.from_row(r).model_dump(),
                registrants=[],
                community_id=community_id,
                community_name=branding["community_name"],
                club_id=r.get("club_id"),
                club_name=branding["club_name"],
                club_logo_url=branding["club_logo_url"],
            )
        )
    return result


@router.get("/public/{rid}")
def resolve_public_registration(rid: str) -> dict:
    """Public — resolve a registration by id or alias without authentication.

    Returns ``{"kind": "registration", "id": <canonical_id>}`` or 404.
    Used by the club landing page search to determine whether an unknown
    id/alias is a registration (→ /register/) or a tournament (→ /tv/).
    """
    with get_db() as conn:
        row = conn.execute("SELECT id FROM registrations WHERE id = ?", (rid,)).fetchone()
        if not row:
            row = conn.execute("SELECT id FROM registrations WHERE alias = ?", (rid,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Registration not found")
    return {"kind": "registration", "id": row["id"]}


@router.get("/{rid}")
def get_registration(rid: str, user: User = Depends(get_current_user)) -> RegistrationAdminOut:
    """Get full details of a registration including all registrants."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]
    registrants = _get_registrants(reg_id)
    tids = _parse_tids(reg.get("converted_to_tids"))
    linked_tournaments = _get_linked_tournaments(tids)
    assigned_ids = _get_assigned_player_ids(tids)
    player_tournament_map = _get_player_tournament_map(tids)
    partners = admin_partners(registrants) if reg.get("partner_signup") else {}
    with get_db() as conn:
        seen_id = _answer_changes_seen_id(conn, reg_id, user.username)
        unseen = conn.execute(
            "SELECT COUNT(*) FROM registration_answer_changes WHERE registration_id = ? AND id > ?",
            (reg_id, seen_id),
        ).fetchone()[0]
    return RegistrationAdminOut(
        id=reg["id"],
        name=reg["name"],
        open=bool(reg["open"]),
        join_code=reg.get("join_code"),
        questions=_parse_questions(reg.get("questions")),
        listed=bool(reg.get("listed", 0)),
        archived=bool(reg.get("archived", 0)),
        sport=reg.get("sport", Sport.PADEL),
        description=reg.get("description"),
        message=reg.get("message"),
        alias=reg.get("alias"),
        auto_send_email=bool(reg.get("auto_send_email", 0)),
        email_requirement=_email_requirement(reg),
        club_id=reg.get("club_id"),
        converted_to_tid=tids[0] if tids else None,
        converted_to_tids=tids,
        linked_tournaments=linked_tournaments,
        assigned_player_ids=assigned_ids,
        player_tournament_map=player_tournament_map,
        participant_filter=_parse_participant_filter(reg.get("participant_filter")),
        admin_notes=reg.get("admin_notes"),
        eligible_player_ids=_eligible_player_ids(reg, registrants),
        answer_changes_seen_id=seen_id,
        unseen_answer_changes=unseen,
        created_at=reg["created_at"],
        max_players=reg.get("max_players"),
        full=is_full(reg.get("max_players"), len(registrants)),
        partner_signup=bool(reg.get("partner_signup")),
        **EventDetails.from_row(reg).model_dump(),
        registrants=[
            RegistrantAdminOut(
                player_id=r["player_id"],
                player_name=r["player_name"],
                passphrase=r["passphrase"],
                token=r["token"],
                answers=_parse_answers(r.get("answers")),
                email=r.get("email", ""),
                registered_at=r["registered_at"],
                lang=r.get("lang", "en"),
                profile_id=r.get("profile_id"),
                partner=partners.get(r["player_id"]),
            )
            for r in registrants
        ],
    )


@router.get("/{rid}/answer-changes", response_model=list[RegistrationAnswerChangeOut])
def get_registration_answer_changes(
    rid: str, user: User = Depends(get_current_user)
) -> list[RegistrationAnswerChangeOut]:
    """Return recent player-submitted answer changes to a registration editor.

    Changes this organizer cleared are left out; other organizers still see them.
    """
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    with get_db() as conn:
        cleared_id = _answer_changes_cleared_id(conn, reg["id"], user.username)
        rows = conn.execute(
            """SELECT id, player_id, player_name, changed_at, changes
               FROM registration_answer_changes
               WHERE registration_id = ? AND id > ?
               ORDER BY id DESC LIMIT 50""",
            (reg["id"], cleared_id),
        ).fetchall()
    return [
        RegistrationAnswerChangeOut(
            id=row["id"],
            player_id=row["player_id"],
            player_name=row["player_name"],
            changed_at=row["changed_at"],
            changes=[RegistrationAnswerDelta.model_validate(change) for change in json.loads(row["changes"])],
        )
        for row in rows
    ]


@router.post("/{rid}/answer-changes/seen")
def mark_registration_answer_changes_seen(
    rid: str, req: MarkAnswerChangesSeenRequest, user: User = Depends(get_current_user)
) -> dict:
    """Mark the answer changes up to ``up_to_id`` as seen by this organizer.

    The marker only moves forward and never past the newest change.
    """
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]
    with get_db() as conn:
        newest = _newest_answer_change_id(conn, reg_id)
        conn.execute(
            """INSERT INTO registration_answer_seen (registration_id, username, last_seen_id)
               VALUES (?, ?, ?)
               ON CONFLICT (registration_id, username)
               DO UPDATE SET last_seen_id = MAX(last_seen_id, excluded.last_seen_id)""",
            (reg_id, user.username, min(req.up_to_id, newest)),
        )
        seen_id = _answer_changes_seen_id(conn, reg_id, user.username)
    return {"last_seen_id": seen_id}


@router.post("/{rid}/answer-changes/clear")
def clear_registration_answer_changes(
    rid: str, req: MarkAnswerChangesSeenRequest, user: User = Depends(get_current_user)
) -> dict:
    """Hide the answer changes up to ``up_to_id`` from this organizer's list (and mark them seen).

    Nothing is deleted: other organizers keep their list, and newer changes show up again.
    """
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]
    with get_db() as conn:
        up_to = min(req.up_to_id, _newest_answer_change_id(conn, reg_id))
        conn.execute(
            """INSERT INTO registration_answer_seen (registration_id, username, last_seen_id, cleared_id)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (registration_id, username)
               DO UPDATE SET last_seen_id = MAX(last_seen_id, excluded.last_seen_id),
                             cleared_id = MAX(cleared_id, excluded.cleared_id)""",
            (reg_id, user.username, up_to, up_to),
        )
        cleared_id = _answer_changes_cleared_id(conn, reg_id, user.username)
    return {"cleared_id": cleared_id}


@router.patch("/{rid}/community")
async def set_registration_community(
    rid: str, req: SetCommunityRequest, user: User = Depends(get_current_user)
) -> dict:
    """Reassign a registration to a different community.

    Auto-clears ``club_id`` and ``season_id`` when they belong to a different
    community (clubs and seasons are community-scoped). Returns the resulting
    scope so the caller can reflect any cleared fields in the UI.
    """
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    new_community_id = req.community_id
    existing_club_id = reg.get("club_id")
    existing_season_id = reg.get("season_id")
    with get_db() as conn:
        existing_club_id, existing_season_id = revalidate_scope_for_community(
            conn, new_community_id, existing_club_id, existing_season_id
        )
        conn.execute(
            "UPDATE registrations SET community_id = ?, club_id = ?, season_id = ? WHERE id = ?",
            (new_community_id, existing_club_id, existing_season_id, reg["id"]),
        )
    return {
        "ok": True,
        "community_id": new_community_id,
        "club_id": existing_club_id,
        "season_id": existing_season_id,
    }


@router.patch("/{rid}")
async def update_registration(rid: str, req: RegistrationUpdate, user: User = Depends(get_current_user)) -> dict:
    """Update registration settings (partial)."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]

    updates: list[str] = []
    params: list = []
    if req.name is not None:
        updates.append("name = ?")
        params.append(req.name)
    if req.open is not None:
        updates.append("open = ?")
        params.append(1 if req.open else 0)
    if req.clear_join_code:
        updates.append("join_code = NULL")
    elif req.join_code is not None:
        updates.append("join_code = ?")
        params.append(req.join_code)
    if req.questions is not None:
        updates.append("questions = ?")
        params.append(json.dumps([q.model_dump() for q in req.questions]))
    if req.clear_description:
        updates.append("description = NULL")
    elif req.description is not None:
        updates.append("description = ?")
        params.append(req.description)
    if req.clear_message:
        updates.append("message = NULL")
    elif req.message is not None:
        updates.append("message = ?")
        params.append(req.message)
    if req.admin_notes is not None:
        updates.append("admin_notes = ?")
        params.append(req.admin_notes if req.admin_notes.strip() else None)
    if req.listed is not None:
        updates.append("listed = ?")
        params.append(1 if req.listed else 0)
    if req.archived is not None:
        updates.append("archived = ?")
        params.append(1 if req.archived else 0)
    if req.sport is not None:
        updates.append("sport = ?")
        params.append(req.sport.value)
    if req.auto_send_email is not None:
        updates.append("auto_send_email = ?")
        params.append(1 if req.auto_send_email else 0)
    if req.email_requirement is not None:
        updates.append("email_requirement = ?")
        params.append(req.email_requirement)
    if req.clear_participant_filter:
        updates.append("participant_filter = NULL")
    elif req.participant_filter is not None:
        updates.append("participant_filter = ?")
        params.append(json.dumps([c.model_dump() for c in req.participant_filter]))

    if req.partner_signup is not None:
        updates.append("partner_signup = ?")
        params.append(1 if req.partner_signup else 0)
    if "max_players" in req.model_fields_set:
        updates.append("max_players = ?")
        params.append(req.max_players)
    if req.model_fields_set.intersection(_EVENT_FIELDS):
        event = apply_event_patch(EventDetails.from_row(reg), req)
        updates.extend(f"{name} = ?" for name in _EVENT_FIELDS)
        params.extend(getattr(event, name) for name in _EVENT_FIELDS)

    if updates:
        params.append(reg_id)
        with get_db() as conn:
            conn.execute(f"UPDATE registrations SET {', '.join(updates)} WHERE id = ?", params)

    if req.clear_answers_for_keys:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT player_id, answers FROM registrants WHERE registration_id = ?",
                [reg_id],
            ).fetchall()
            for row in rows:
                answers = _parse_answers(row["answers"])
                changed = False
                for key in req.clear_answers_for_keys:
                    if key in answers:
                        del answers[key]
                        changed = True
                if changed:
                    conn.execute(
                        "UPDATE registrants SET answers = ? WHERE registration_id = ? AND player_id = ?",
                        [json.dumps(answers), reg_id, row["player_id"]],
                    )

    return {"ok": True}


@router.delete("/{rid}")
async def delete_registration(rid: str, user: User = Depends(get_current_user)) -> dict:
    """Delete a registration and all its registrants."""
    reg = _get_registration(rid)
    _require_registration_owner(reg, user)
    reg_id = reg["id"]
    entity_name = reg.get("name", "")
    finished_at = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        # Snapshot any profile-linked registrants into player_history before wiping them.
        linked = conn.execute(
            "SELECT profile_id, player_id, player_name FROM registrants"
            " WHERE registration_id = ? AND profile_id IS NOT NULL",
            (reg_id,),
        ).fetchall()
        if linked:
            conn.executemany(
                """INSERT OR IGNORE INTO player_history
                   (profile_id, entity_type, entity_id, entity_name,
                    player_id, player_name, finished_at, sport)
                   VALUES (?, 'registration', ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        row["profile_id"],
                        reg_id,
                        entity_name,
                        row["player_id"],
                        row["player_name"],
                        finished_at,
                        reg.get("sport", Sport.PADEL),
                    )
                    for row in linked
                ],
            )
        conn.execute("DELETE FROM registration_shares WHERE registration_id = ?", (reg_id,))
        conn.execute("DELETE FROM registrants WHERE registration_id = ?", (reg_id,))
        conn.execute("DELETE FROM registrations WHERE id = ?", (reg_id,))
    # Payment rows outlive the lobby: paid -> refund_due, unpaid dropped, rest kept.
    _payments.on_registration_deleted(reg_id, actor=user.username)
    _registration_locks.pop(reg_id, None)
    from .db import invalidate_reg_co_editor_cache  # noqa: PLC0415

    invalidate_reg_co_editor_cache(reg_id)
    return {"ok": True}


@router.post("/{rid}/registrant")
async def admin_add_registrant(rid: str, req: AdminRegistrantIn, user: User = Depends(get_current_user)) -> dict:
    """Admin: add a player directly to a registration lobby.

    Bypasses the open-lobby, join-code and rate-limit checks that apply to
    the public self-registration endpoint.  Useful for manually enrolling
    late entries or players who cannot use the public form.

    With ``profile_id`` (e.g. a club member picked from the roster) the entry
    is linked to that Player Hub profile and reuses its passphrase when free,
    mirroring the public endpoint's profile-link behaviour.
    """
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]

    player_id = uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc).isoformat()

    # Same read-check-insert race as the public endpoint — hold the lobby lock.
    async with _get_registration_lock(reg_id):
        existing_passphrases: set[str] = set()
        existing_names: set[str] = set()
        existing_profile_ids: set[str] = set()
        with get_db() as conn:
            rows = conn.execute(
                "SELECT player_name, passphrase, profile_id FROM registrants WHERE registration_id = ?",
                (reg_id,),
            ).fetchall()
            for r in rows:
                existing_passphrases.add(r["passphrase"])
                existing_names.add(r["player_name"].strip().lower())
                if r["profile_id"]:
                    existing_profile_ids.add(r["profile_id"])

        if req.player_name.strip().lower() in existing_names:
            raise HTTPException(409, "A player with this name is already registered")

        passphrase = generate_passphrase()
        while passphrase in existing_passphrases:
            passphrase = generate_passphrase()

        profile_id: str | None = None
        if req.profile_id:
            if req.profile_id in existing_profile_ids:
                raise HTTPException(409, "This player is already registered")
            with get_db() as conn:
                profile_row = conn.execute(
                    "SELECT id, passphrase FROM player_profiles WHERE id = ?",
                    (req.profile_id,),
                ).fetchone()
            if profile_row is None:
                raise HTTPException(404, "Player profile not found")
            profile_id = profile_row["id"]
            if profile_row["passphrase"] not in existing_passphrases:
                passphrase = profile_row["passphrase"]

        token = generate_token()

        answers_json = json.dumps(req.answers) if req.answers else None
        email = req.email.strip()
        lang = req.lang or "en"
        with get_db() as conn:
            insert_registrant(
                conn,
                reg_id=reg_id,
                player_id=player_id,
                player_name=req.player_name,
                passphrase=passphrase,
                token=token,
                answers_json=answers_json,
                email=email,
                now=now,
                profile_id=profile_id,
                lang=lang,
                enforce_limit=False,
            )
            notices = bind_name(conn, reg_id, player_id, req.player_name) if reg.get("partner_signup") else []
    # This player is not on the page, so the waiting requests are sent too.
    _send_notices(reg, notices)

    # Eagerly give any emailed player a durable Hub identity (background).
    # Skip when the entry is already linked to an existing profile.
    if profile_id is None:
        _schedule_hub_provision(email, lang)

    # Auto-send confirmation email if the lobby has auto_send_email enabled
    if email and is_valid_email(email) and reg.get("auto_send_email"):
        es = _get_reg_email_settings(reg)
        subject, body = render_registration_confirmation(
            lobby_name=reg["name"],
            player_name=req.player_name,
            passphrase=passphrase,
            token=token,
            lobby_alias=reg.get("alias"),
            lobby_id=reg_id,
            reply_to=es.reply_to,
            payment_note=_payments.signup_note(reg_id, reg["name"], player_id, req.player_name, lang),
            lang=lang,
            **_event_email_fields(reg, lang),
        )
        send_email_background(email, subject, body, sender_name=es.sender_name, reply_to=es.reply_to)

    return {
        "player_id": player_id,
        "player_name": req.player_name,
        "passphrase": passphrase,
        "token": token,
    }


@router.patch("/{rid}/registrant/{player_id}")
async def patch_registrant(
    rid: str, player_id: str, req: RegistrantPatch, user: User = Depends(get_current_user)
) -> dict:
    """Override a registrant's name or level (admin)."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]

    updates: list[str] = []
    params: list = []
    if req.player_name is not None:
        updates.append("player_name = ?")
        params.append(req.player_name)
    if req.answers is not None:
        updates.append("answers = ?")
        params.append(json.dumps(req.answers))
    if req.email is not None:
        updates.append("email = ?")
        params.append(req.email.strip())
    if req.lang is not None:
        updates.append("lang = ?")
        params.append(req.lang)

    notices: list[PartnerNotice] = []
    if updates:
        params.extend([reg_id, player_id])
        async with _get_registration_lock(reg_id):
            with get_db() as conn:
                before = conn.execute(
                    "SELECT player_name FROM registrants WHERE registration_id = ? AND player_id = ?",
                    (reg_id, player_id),
                ).fetchone()
                if before is None:
                    raise HTTPException(404, "Registrant not found")
                conn.execute(
                    f"UPDATE registrants SET {', '.join(updates)} WHERE registration_id = ? AND player_id = ?",
                    params,
                )
                # The sheet sends the name on every save; only a real rename can match a request.
                renamed = req.player_name is not None and req.player_name != before["player_name"]
                if renamed and reg.get("partner_signup"):
                    notices = bind_name(conn, reg_id, player_id, req.player_name)
    _send_notices(reg, notices)

    return {"ok": True}


@router.delete("/{rid}/registrant/{player_id}")
async def delete_registrant(rid: str, player_id: str, user: User = Depends(get_current_user)) -> dict:
    """Remove a registrant from a registration."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]
    async with _get_registration_lock(reg_id):
        with get_db() as conn:
            notices = _delete_registrant_row(conn, reg_id, player_id)
        if notices is None:
            raise HTTPException(404, "Registrant not found")
    _payments.on_participant_removed("registration", reg_id, player_id, actor=user.username)
    _send_notices(reg, notices)
    return {"ok": True}


@router.get("/{rid}/secrets")
def get_registration_secrets(rid: str, user: User = Depends(get_current_user)) -> list[dict]:
    """Return all passphrase/token pairs for printing."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]
    registrants = _get_registrants(reg_id)
    return [
        {
            "player_id": r["player_id"],
            "player_name": r["player_name"],
            "passphrase": r["passphrase"],
            "token": r["token"],
        }
        for r in registrants
    ]


# ────────────────────────────────────────────────────────────────────────────
# Public endpoints (no authentication)
# ────────────────────────────────────────────────────────────────────────────


@router.get("/{rid}/calendar.ics")
def get_registration_calendar(rid: str, request: Request) -> Response:
    """The calendar file of a dated lobby (by id or alias), for anyone who can open its page."""
    reg = _get_registration(rid)
    return calendar_response(
        request,
        entity_id=reg["id"],
        name=reg["name"],
        details=EventDetails.from_row(reg),
        page_path=f"/register/{reg.get('alias') or reg['id']}",
    )


@router.get("/{rid}/public", response_model=RegistrationPublicOut)
def get_registration_public(rid: str) -> RegistrationPublicOut:
    """Return public information about a registration (no secrets)."""
    reg = _get_registration(rid)
    community_id = reg.get("community_id", "open")
    branding = _get_scope_branding(community_id, reg.get("club_id"))
    reg_id = reg["id"]
    registrants = _get_registrants(reg_id)
    tids = _parse_tids(reg.get("converted_to_tids"))
    linked_tournaments = _get_linked_tournaments(tids)
    paired = paired_ids(registrants) if reg.get("partner_signup") else set()
    return RegistrationPublicOut(
        id=reg["id"],
        name=reg["name"],
        open=bool(reg["open"]),
        questions=_parse_questions(reg.get("questions")),
        join_code_required=reg.get("join_code") is not None,
        description=reg.get("description"),
        message=reg.get("message"),
        converted=len(tids) > 0,
        converted_to_tid=tids[0] if tids else None,
        converted_to_tids=tids,
        linked_tournaments=linked_tournaments,
        listed=bool(reg.get("listed", 0)),
        archived=bool(reg.get("archived", 0)),
        sport=reg.get("sport", Sport.PADEL),
        email_requirement=_email_requirement(reg),
        auto_send_email=bool(reg.get("auto_send_email")),
        registrant_count=len(registrants),
        max_players=reg.get("max_players"),
        full=is_full(reg.get("max_players"), len(registrants)),
        partner_signup=bool(reg.get("partner_signup")),
        **EventDetails.from_row(reg).model_dump(),
        registrants=[
            RegistrantPublicOut(player_id=p["player_id"], player_name=p["player_name"], paired=p["player_id"] in paired)
            for p in registrants
        ],
        community_id=community_id,
        community_name=branding["community_name"],
        club_name=branding["club_name"],
        club_logo_url=branding["club_logo_url"],
        payment=_payments.public_payment_info(_payments.get_registration_payment_settings(reg)),
    )


@router.post("/{rid}/register")
async def register_player(rid: str, req: RegistrantIn, request: Request) -> dict:
    """Self-register a player in an open registration lobby.

    Returns the newly created passphrase and token so the player can
    see them immediately (and scan the QR code).
    """
    client_ip = _client_ip(request)
    _public_register_rate_limiter.check(client_ip, "Too many registration attempts — try again later")
    _public_register_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    reg_id = reg["id"]

    if not reg["open"]:
        raise HTTPException(400, "Registration is closed")

    # Check join code if required
    if reg.get("join_code"):
        if not req.join_code or req.join_code != reg["join_code"]:
            raise HTTPException(403, "Invalid join code")

    # Validate required questions
    questions = _parse_questions(reg.get("questions"))
    _validate_answers(questions, req.answers)

    player_id = uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc).isoformat()

    # Hold the lobby lock across the read-check-insert so two concurrent
    # submissions can't both pass the duplicate-name check or collide on a
    # generated passphrase (registration rushes make this race real).
    async with _get_registration_lock(reg_id):
        # Fetch existing registrants for uniqueness checks
        existing_passphrases: set[str] = set()
        existing_names: set[str] = set()
        with get_db() as conn:
            rows = conn.execute(
                "SELECT player_name, passphrase FROM registrants WHERE registration_id = ?",
                (reg_id,),
            ).fetchall()
            for r in rows:
                existing_passphrases.add(r["passphrase"])
                existing_names.add(r["player_name"].strip().lower())

        if req.player_name.strip().lower() in existing_names:
            raise HTTPException(409, "A player with this name is already registered")

        # Checked before the INSERT, so that a refused partner name leaves no half sign-up.
        partner_name = (req.partner_name or "").strip() if reg.get("partner_signup") else ""
        if partner_name:
            with get_db() as conn, partner_errors():
                resolve_partner(conn, reg_id, own_name=req.player_name, name=partner_name, exclude=None)

        passphrase = generate_passphrase()
        while passphrase in existing_passphrases:
            passphrase = generate_passphrase()

        token = generate_token()

        # Resolve optional Player Hub profile link
        profile_id: str | None = None
        profile_passphrase_linked: str | None = None
        if req.profile_passphrase:
            profile = lookup_profile_by_passphrase(req.profile_passphrase.strip())
            if profile is not None:
                # Use the profile's global passphrase as the registrant's passphrase
                # so the player only needs to remember one phrase across all events.
                profile_passphrase_value = req.profile_passphrase.strip()
                if profile_passphrase_value not in existing_passphrases:
                    passphrase = profile_passphrase_value
                profile_id = profile["id"]
                profile_passphrase_linked = profile_passphrase_value

        # Auto-link by email: if the player provides an email that matches a Player Hub
        # profile and they haven't explicitly linked via passphrase, link them silently.
        if profile_id is None:
            potential_email = req.email.strip()
            if potential_email and is_valid_email(potential_email):
                with get_db() as conn:
                    profile_row = conn.execute(
                        """
                                            SELECT id, passphrase
                                                FROM player_profiles
                                             WHERE LOWER(email) = LOWER(?)
                                                 AND email_verified_at IS NOT NULL
                                            """,
                        (potential_email,),
                    ).fetchone()
                if profile_row is not None:
                    pp_val = profile_row["passphrase"]
                    if pp_val not in existing_passphrases:
                        passphrase = pp_val
                    profile_id = profile_row["id"]
                    profile_passphrase_linked = pp_val

        answers_json = json.dumps(req.answers) if req.answers else None
        email = req.email.strip()
        email_mode = _email_requirement(reg)
        if email_mode == "required":
            if not email or not is_valid_email(email):
                raise HTTPException(400, "A valid email address is required for this registration")
        elif email_mode == "disabled":
            if email:
                raise HTTPException(400, "Email is disabled for this registration")
            email = ""
        elif email and not is_valid_email(email):
            raise HTTPException(400, "Invalid email address")

        lang = req.lang or "en"
        with get_db() as conn:
            insert_registrant(
                conn,
                reg_id=reg_id,
                player_id=player_id,
                player_name=req.player_name,
                passphrase=passphrase,
                token=token,
                answers_json=answers_json,
                email=email,
                now=now,
                profile_id=profile_id,
                lang=lang,
                enforce_limit=True,
            )
            answers_logged = _record_answer_changes(
                conn, reg_id, player_id, req.player_name, questions, {}, req.answers, now
            )
            notices: list[PartnerNotice] = []
            if reg.get("partner_signup"):
                # Requests already waiting for this name show on the player's screen: no message.
                bind_name(conn, reg_id, player_id, req.player_name)
                if partner_name:
                    with partner_errors():
                        notices = name_partner(conn, reg_id, player_id, partner_name)
    _send_notices(reg, notices)
    # Organizers' open hubs pick up the new answers through the live stream.
    if answers_logged:
        notify_global()
    notify_signup(reg, req.player_name)

    # Eagerly give any emailed player a durable Hub identity (background). Skip
    # when this registrant was already linked to an existing profile above.
    if profile_id is None:
        _schedule_hub_provision(email, lang)

    # Auto-send confirmation email if the lobby has auto_send_email enabled
    if email and is_valid_email(email) and reg.get("auto_send_email"):
        es = _get_reg_email_settings(reg)
        # Convergence: bootstrap/find a Hub profile for this email and carry a
        # hub-login token in the link so clicking it verifies the email and
        # connects the participation to a durable identity.
        hub_login_token = _hub_login_token_for_email(email, lang)
        subject, body = render_registration_confirmation(
            lobby_name=reg["name"],
            player_name=req.player_name,
            passphrase=passphrase,
            token=token,
            lobby_alias=reg.get("alias"),
            lobby_id=reg_id,
            reply_to=es.reply_to,
            hub_login_token=hub_login_token,
            payment_note=_payments.signup_note(reg_id, reg["name"], player_id, req.player_name, lang),
            lang=lang,
            **_event_email_fields(reg, lang),
        )
        send_email_background(email, subject, body, sender_name=es.sender_name, reply_to=es.reply_to)

    return {
        "player_id": player_id,
        "player_name": req.player_name,
        "passphrase": passphrase,
        "token": token,
        # True when this registration was linked to an existing Player Hub profile
        # (via explicit passphrase or verified-email auto-link above), so the
        # success screen can confirm the link instead of offering to create a new
        # profile.
        "profile_linked": profile_id is not None,
        # True when linked but the profile's passphrase was already taken in this
        # lobby, so this entry got its own code.  The success screen explains the
        # mismatch — otherwise the player tries their profile code and it fails.
        "passphrase_differs_from_profile": (
            profile_id is not None and profile_passphrase_linked is not None and passphrase != profile_passphrase_linked
        ),
        "payment": _payment_info_for(reg, player_id, req.player_name),
        "partner": _partner_state_for(reg, player_id),
    }


# ────────────────────────────────────────────────────────────────────────────
# Conversion endpoint
# ────────────────────────────────────────────────────────────────────────────


def _lobby_pozo(
    req: ConvertRegistrationRequest, player_entries: list[tuple[str, str]], strengths: dict[str, float] | None
) -> PozoTournament:
    """The Pozo of a lobby conversion, from ``(name, player_id)`` pairs.  No round is drawn.

    Fixed teams become one entry each; logins stay per person, linked to the team by the roster.
    *strengths* (by player id) count when the first round is by rating.
    Raises ``HTTPException(400)`` for too few entries or courts and for invalid settings.
    """
    players = [Player(name=name, id=pid) for name, pid in player_entries]
    ratings = dict(strengths or {})
    team_roster: dict[str, list[str]] = {}
    team_member_names: dict[str, list[str]] = {}
    if req.teams and req.team_mode:
        ids = dict(player_entries)
        players = []
        for idx, member_names in enumerate(req.teams):
            label = req.team_names[idx].strip() if idx < len(req.team_names) else ""
            team_pid = uuid.uuid4().hex[:8]
            players.append(Player(name=label or " & ".join(member_names), id=team_pid))
            team_roster[team_pid] = [ids[n] for n in member_names if n in ids]
            team_member_names[team_pid] = list(member_names)
            ratings[team_pid] = team_strength(ratings, team_roster[team_pid])

    # The engine names the courts for this too; the organizer of a lobby needs to hear about the players.
    if len(req.court_names) >= 2 and len(players) < 2 * per_court(req.team_mode):
        # ``team_mode`` is fixed teams and also singles, where each side is one player.
        few = "4 teams or singles players" if req.team_mode else "8 players"
        raise HTTPException(400, f"A Pozo needs at least {few}.")

    options = PozoOptions.model_validate(req.model_dump(include=set(PozoOptions.model_fields)))
    t = build_pozo_engine(options, players, [Court(name=n) for n in req.court_names], ratings)
    t.team_roster = team_roster
    t.team_member_names = team_member_names
    return t


@router.post("/{rid}/convert")
async def convert_registration(
    rid: str, req: ConvertRegistrationRequest, user: User = Depends(get_current_user)
) -> dict:
    """Convert a registration lobby into a tournament (may be called multiple times).

    Each call creates one tournament from a subset of registrants.  The same
    registrant cannot be assigned to more than one tournament from the same lobby.
    Player IDs, passphrases, and tokens are preserved so the same QR codes and
    passphrases continue to work after conversion.

    The registration is automatically closed once every registrant has been
    assigned to at least one tournament.
    """
    registration = _get_registration(rid)
    _require_registration_editor(registration, user)
    if registration.get("archived"):
        raise HTTPException(400, "Cannot convert an archived registration")
    reg_id = registration["id"]

    async with _get_registration_lock(reg_id):
        registration = _get_registration(reg_id)
        if registration.get("archived"):
            raise HTTPException(400, "Cannot convert an archived registration")
        # Absent fields copy the lobby; sent fields apply to this tournament only.
        event = apply_event_patch(EventDetails.from_row(registration), req)
        registrants = _get_registrants(reg_id)

        # Determine the existing set of already-assigned player IDs across all
        # tournaments previously created from this lobby.
        existing_tids = _parse_tids(registration.get("converted_to_tids"))
        already_assigned: set[str] = set(_get_assigned_player_ids(existing_tids))

        # Build the final player list from req.player_names if provided,
        # otherwise use all registrants.  Names matching existing registrants
        # reuse their IDs / passphrases / tokens; new names get fresh ones.
        registrant_by_name: dict[str, dict] = {r["player_name"]: dict(r) for r in registrants}
        names = (
            [n.strip() for n in req.player_names if n.strip()] if req.player_names else list(registrant_by_name.keys())
        )

        if len(names) < 2:
            raise HTTPException(400, "Need at least 2 players to create a tournament")

        selected_names = set(names)
        if req.team_mode and req.teams:
            team_members = [member for team in req.teams for member in team]
            unknown_members = sorted({member for member in team_members if member not in selected_names})
            if unknown_members:
                raise HTTPException(
                    400,
                    f"These team members are not in player_names: {', '.join(unknown_members)}",
                )
            assigned_names = set(team_members)
            missing_names = sorted(selected_names - assigned_names)
            if missing_names:
                raise HTTPException(
                    400,
                    f"These selected players are missing from teams: {', '.join(missing_names)}",
                )

        # Collect names of players already assigned to a previous tournament from this lobby.
        # We no longer block this — multi-tournament use case allows the same player in multiple
        # tournaments.  The overlapping names are returned in the response so the caller can warn.
        overlap_names = [
            name
            for name in names
            if name in registrant_by_name and registrant_by_name[name]["player_id"] in already_assigned
        ]

        # Collect existing passphrases so we don't collide when generating new ones
        existing_passphrases: set[str] = {r["passphrase"] for r in registrants}

        player_entries: list[tuple[str, str]] = []  # (name, player_id)
        secret_rows: list[tuple] = []  # rows for player_secrets INSERT
        contact_map: dict[str, str] = {}  # player_id → contact string
        email_map: dict[str, str] = {}  # player_id → email address

        for name in names:
            reg = registrant_by_name.get(name)
            if reg:
                pid = reg["player_id"]
                player_entries.append((name, pid))
                # When a player is already in another tournament from this lobby their token
                # is already taken (UNIQUE constraint on player_secrets.token).  Generate a
                # fresh token so this tournament entry gets its own distinct QR-code link.
                if pid in already_assigned:
                    token = generate_token()
                else:
                    token = reg["token"]
                secret_rows.append((reg.get("profile_id"), pid, name, reg["passphrase"], token, reg.get("lang", "en")))
                answers = _parse_answers(reg.get("answers"))
                if answers.get("contact"):
                    contact_map[pid] = answers["contact"]
                if reg.get("email"):
                    email_map[pid] = reg["email"]
            else:
                # New player added during conversion
                pid = uuid.uuid4().hex[:8]
                passphrase = generate_passphrase()
                while passphrase in existing_passphrases:
                    passphrase = generate_passphrase()
                existing_passphrases.add(passphrase)
                token = generate_token()
                player_entries.append((name, pid))
                secret_rows.append((None, pid, name, passphrase, token, "en"))

        tournament_name = req.name or registration["name"]

        # Build initial_strength mapping (player_id → strength score) used to
        # pre-seed group/bracket ordering.  Admin-entered strengths win; players
        # without a manual value fall back to their linked profile ELO so a known
        # player's cross-tournament rating drives seeding (ELO continuity).
        initial_strength: dict[str, float] | None = None
        manual_strengths: dict[str, float] = {}
        if req.player_strengths:
            for name, pid in player_entries:
                if name in req.player_strengths:
                    manual_strengths[pid] = req.player_strengths[name]

        pid_to_profile = {pid: prof for (prof, pid, *_rest) in secret_rows if prof}
        # Club lobby: the club rating seeds (falling back to the community rating);
        # players without a linked profile or a rating start at DEFAULT_RATING.
        initial_strength = resolve_initial_strengths(
            [pid for _name, pid in player_entries],
            manual_strengths,
            pid_to_profile,
            req.sport.value,
            registration.get("community_id", "open"),
            registration.get("club_id"),
            req.seeding,
        )

        # A Pozo is built first: too few players or courts is refused before an id is taken.
        pozo = (
            _lobby_pozo(req, player_entries, initial_strength) if req.tournament_type == TournamentType.POZO else None
        )

        tid = await allocate_tournament_id()

        if req.tournament_type == TournamentType.GROUP_PLAYOFF:
            courts = [Court(name=n) for n in req.court_names] if req.assign_courts else []
            team_roster: dict[str, list[str]] = {}
            team_member_names: dict[str, list[str]] = {}

            if req.teams and req.team_mode:
                # Composite teams: create synthetic team Player for each group
                entry_map = {name: pid for name, pid in player_entries}
                team_players: list[Player] = []
                for idx, member_names in enumerate(req.teams):
                    team_label = (
                        req.team_names[idx]
                        if idx < len(req.team_names) and req.team_names[idx].strip()
                        else " & ".join(member_names)
                    )
                    team_pid = uuid.uuid4().hex[:8]
                    team_player = Player(name=team_label, id=team_pid)
                    team_players.append(team_player)
                    member_ids = [entry_map[n] for n in member_names if n in entry_map]
                    team_roster[team_pid] = member_ids
                    team_member_names[team_pid] = list(member_names)
                    # Aggregate strength for the synthetic team
                    if initial_strength:
                        team_str = team_strength(initial_strength, member_ids)
                        initial_strength[team_pid] = team_str
                players = team_players
            else:
                players = [Player(name=name, id=pid) for name, pid in player_entries]

            t = GroupPlayoffTournament(
                players=players,
                num_groups=req.num_groups,
                courts=courts,
                top_per_group=req.top_per_group,
                double_elimination=req.double_elimination,
                team_mode=req.team_mode,
                group_names=req.group_names,
                initial_strength=initial_strength,
                team_roster=team_roster,
                team_member_names=team_member_names,
                group_assignments=req.group_assignments,
                group_courts=req.group_courts,
            )
            try:
                t.generate()
            except ValueError as e:
                raise HTTPException(400, str(e))
            await asyncio.to_thread(
                _store_tournament,
                tid,
                name=tournament_name,
                tournament_type=TournamentType.GROUP_PLAYOFF.value,
                tournament=t,
                owner=user.username,
                public=req.public,
                sport=req.sport.value,
                assign_courts=req.assign_courts,
                community_id=registration.get("community_id", "open"),
                season_id=registration.get("season_id"),
                club_id=registration.get("club_id"),
                event=event,
            )

        elif req.tournament_type == TournamentType.MEXICANO:
            courts = [Court(name=n) for n in req.court_names] if req.assign_courts else []
            mex_team_roster: dict[str, list[str]] = {}
            mex_team_member_names: dict[str, list[str]] = {}

            if req.teams and req.team_mode:
                # Form fixed composite team Players — each team is one Player entity
                # (Mexicano team mode: pre-formed pairs who always play together).
                # Logins stay per person, as in direct creation: the roster links them to the team.
                entry_map = {name: pid for name, pid in player_entries}
                team_players: list[Player] = []
                for idx, member_names in enumerate(req.teams):
                    team_label = (
                        req.team_names[idx]
                        if idx < len(req.team_names) and req.team_names[idx].strip()
                        else " & ".join(m for m in member_names if m)
                    )
                    team_pid = uuid.uuid4().hex[:8]
                    team_players.append(Player(name=team_label, id=team_pid))
                    member_ids = [entry_map[n] for n in member_names if n in entry_map]
                    mex_team_roster[team_pid] = member_ids
                    mex_team_member_names[team_pid] = list(member_names)
                    # Aggregate individual strengths into team-level strength
                    if initial_strength:
                        initial_strength[team_pid] = team_strength(initial_strength, member_ids)
                players = team_players
            else:
                players = [Player(name=name, id=pid) for name, pid in player_entries]

            # Session Mexicano or League (a league has no courts).
            t = build_mexicano_engine(req, players, courts, initial_strength)
            if mex_team_roster:
                t.team_roster = mex_team_roster
                t.team_member_names = mex_team_member_names
            await asyncio.to_thread(
                _store_tournament,
                tid,
                name=tournament_name,
                tournament_type=TournamentType.MEXICANO.value,
                tournament=t,
                owner=user.username,
                public=req.public,
                sport=req.sport.value,
                assign_courts=req.assign_courts,
                community_id=registration.get("community_id", "open"),
                season_id=registration.get("season_id"),
                club_id=registration.get("club_id"),
                event=event,
            )

        elif req.tournament_type == TournamentType.PLAYOFF:
            courts = [Court(name=n) for n in req.court_names] if req.assign_courts else []

            if req.teams and req.team_mode:
                # Composite teams for playoff
                entry_map = {name: pid for name, pid in player_entries}
                teams: list[list[Player]] = []
                for idx, member_names in enumerate(req.teams):
                    team_members = [Player(name=n, id=entry_map[n]) for n in member_names if n in entry_map]
                    teams.append(team_members)
            else:
                teams = [[Player(name=name, id=pid)] for name, pid in player_entries]

            try:
                t = PlayoffTournament(
                    teams=teams,
                    courts=courts,
                    double_elimination=req.double_elimination,
                    team_mode=req.team_mode,
                    initial_strength=initial_strength,
                    num_winners=req.num_winners,
                    third_place=req.third_place,
                )
            except ValueError as e:
                raise HTTPException(400, str(e))
            await asyncio.to_thread(
                _store_tournament,
                tid,
                name=tournament_name,
                tournament_type=TournamentType.PLAYOFF.value,
                tournament=t,
                owner=user.username,
                public=req.public,
                sport=req.sport.value,
                assign_courts=req.assign_courts,
                community_id=registration.get("community_id", "open"),
                season_id=registration.get("season_id"),
                club_id=registration.get("club_id"),
                event=event,
            )

        elif pozo is not None:
            await asyncio.to_thread(
                _store_tournament,
                tid,
                name=tournament_name,
                tournament_type=TournamentType.POZO.value,
                tournament=pozo,
                owner=user.username,
                public=req.public,
                sport=req.sport.value,
                assign_courts=True,
                community_id=registration.get("community_id", "open"),
                season_id=registration.get("season_id"),
                club_id=registration.get("club_id"),
                event=event,
            )

        else:
            raise HTTPException(400, f"Unknown tournament type: {req.tournament_type}")

        # Populate player_secrets (reuse registrant passphrases/tokens where available)
        with get_db() as conn:
            conn.executemany(
                """INSERT INTO player_secrets (tournament_id, player_id, player_name, passphrase, token, contact, email, profile_id, lang)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(tournament_id, player_id) DO UPDATE SET
                       passphrase  = excluded.passphrase,
                       token       = excluded.token,
                       player_name = excluded.player_name,
                       contact     = excluded.contact,
                       email       = excluded.email,
                       profile_id  = excluded.profile_id,
                       lang        = excluded.lang""",
                [
                    (
                        tid,
                        pid,
                        name,
                        pp,
                        tok,
                        contact_map.get(pid, ""),
                        email_map.get(pid, ""),
                        profile_id_val,
                        lang_val,
                    )
                    for (profile_id_val, pid, name, pp, tok, lang_val) in secret_rows
                ],
            )

        # Seed ELO rows now that player_secrets (and their profile links) exist, so
        # linked players carry their profile ELO into this tournament instead of
        # silently starting from the 1000 default on the first scored match.
        elo_init_tournament(tid, [row[1] for row in secret_rows], req.sport.value)

        # Payment rows follow the players into the tournament; lobby fee settings
        # are copied so the tournament admin view shows the same configuration.
        _payments.on_registration_converted(
            reg_id,
            tid,
            [pid for name, pid in player_entries if name in registrant_by_name],
            registration.get("payment_settings"),
        )

        # Reminders switched off for the lobby stay off for its tournaments.
        if not _get_reg_email_settings(registration).event_reminder:
            _tournaments[tid]["email_settings"] = TournamentEmailSettings(
                methods=NotificationMethods(event_reminder="off")
            ).model_dump()
            await save_tournament(tid)

        # After the reminder setting, which replaces the e-mail settings as a whole.
        if pozo is not None:
            async with get_tournament_lock(tid):
                apply_pozo_defaults(tid)
                if req.round_timer_minutes is not None:
                    set_up_timer(tid, req.round_timer_minutes)
                await save_tournament(tid)

        # Grant all current registration co-editors access to the new tournament so
        # they can continue managing it without the owner having to re-share manually.
        for co_editor in get_registration_co_editors(reg_id):
            add_co_editor(tid, co_editor)

        # Append the new tid to converted_to_tids and keep the legacy single-tid column
        # for backward compatibility.  Auto-close the registration once every registrant
        # has been assigned to at least one tournament.
        with get_db() as conn:
            new_tids = existing_tids + [tid]
            new_tids_json = json.dumps(new_tids)
            first_tid = new_tids[0]

            all_registrant_ids = {r["player_id"] for r in registrants}
            # Use original registrant IDs (from player_entries) not team synthetic IDs,
            # so the check works correctly in both individual and team mode conversions.
            newly_assigned_registrant_ids = {pid for name, pid in player_entries if name in registrant_by_name}
            all_now_assigned = all_registrant_ids.issubset(already_assigned | newly_assigned_registrant_ids)

            # The lobby's private notes start the tournament's notepad.
            if registration.get("admin_notes"):
                conn.execute(
                    "UPDATE tournaments SET admin_notes = ? WHERE id = ?",
                    (registration["admin_notes"], tid),
                )

            if all_now_assigned:
                conn.execute(
                    "UPDATE registrations SET converted_to_tids = ?, converted_to_tid = ?, open = 0 WHERE id = ?",
                    (new_tids_json, first_tid, reg_id),
                )
            else:
                conn.execute(
                    "UPDATE registrations SET converted_to_tids = ?, converted_to_tid = ? WHERE id = ?",
                    (new_tids_json, first_tid, reg_id),
                )

    if all_now_assigned:
        return {
            "tournament_id": tid,
            "tournament_name": tournament_name,
            "all_assigned": True,
            "overlapping_players": overlap_names,
        }

    return {
        "tournament_id": tid,
        "tournament_name": tournament_name,
        "all_assigned": False,
        "overlapping_players": overlap_names,
    }


# ────────────────────────────────────────────────────────────────────────────
# Alias endpoints
# ────────────────────────────────────────────────────────────────────────────


@router.put("/{rid}/alias")
async def set_registration_alias(rid: str, req: SetAliasRequest, user: User = Depends(require_not_demo)) -> dict:
    """Set a human-friendly alias for a registration (used in registration URLs)."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    # Check uniqueness among registrations
    with get_db() as conn:
        existing = conn.execute(
            "SELECT id FROM registrations WHERE alias = ? AND id != ?",
            (req.alias, reg["id"]),
        ).fetchone()
    if existing:
        raise HTTPException(409, f"Alias '{req.alias}' is already in use")
    with get_db() as conn:
        conn.execute("UPDATE registrations SET alias = ? WHERE id = ?", (req.alias, reg["id"]))
    return {"ok": True, "alias": req.alias}


def _payment_info_for(reg: dict, player_id: str, player_name: str) -> dict | None:
    """Player-facing payment block for login/my-entry/register responses (None when no fee)."""
    info = _payments.player_payment_info(
        "registration",
        reg["id"],
        entity_name=reg["name"],
        player_id=player_id,
        player_name=player_name,
        settings=_payments.get_registration_payment_settings(reg),
    )
    return info.model_dump() if info is not None else None


def _login_out(reg: dict, entry: dict) -> RegistrantLoginOut:
    """A registrant's own entry, with what the lobby's fee and partner settings add to it."""
    return RegistrantLoginOut(
        **entry,
        payment=_payment_info_for(reg, entry["player_id"], entry["player_name"]),
        partner=_partner_state_for(reg, entry["player_id"]),
    )


@router.post("/{rid}/player-login", response_model=RegistrantLoginOut)
def player_login(rid: str, req: RegistrantLoginIn, request: Request) -> RegistrantLoginOut:
    """Allow a returning player to retrieve their registration data by passphrase or token.

    No admin auth required — the passphrase/token proves identity.
    Returns 401 if neither is found in this lobby.
    """
    if req.passphrase and req.token:
        raise HTTPException(400, "Provide either passphrase or token, not both")
    if not req.passphrase and not req.token:
        raise HTTPException(400, "Provide passphrase or token")

    client_ip = _client_ip(request)
    _public_passphrase_rate_limiter.check(client_ip, "Too many login attempts — try again later")
    _public_passphrase_rate_limiter.record(client_ip)

    reg = _get_registration(rid)  # 404 if lobby doesn't exist
    result: dict | None = None
    if req.passphrase:
        result = lookup_registrant_by_passphrase(reg["id"], req.passphrase)
    else:
        result = lookup_registrant_by_token(reg["id"], req.token)  # type: ignore[arg-type]
    if result is None:
        raise HTTPException(401, "Passphrase or token not found")
    return _login_out(reg, result)


@router.get("/{rid}/my-entry", response_model=RegistrantLoginOut)
def get_my_entry(rid: str, identity: ProfileIdentity | None = Depends(get_current_profile)) -> RegistrantLoginOut:
    """Return the authenticated Hub profile's own registration in this lobby.

    Matches by ``registrants.profile_id`` first, then by the profile's global
    passphrase (rows registered with the unified passphrase before linking),
    then — self-healing — by verified email: if the Hub profile's email
    (verified) matches an unlinked registrant's email in this lobby, link it
    now and return it. This covers registrations submitted *before* the
    player had a Hub profile (or before their email was verified), which the
    registration-time auto-link in ``register_player`` cannot catch
    retroactively; once healed, the fast ``profile_id`` path serves it going
    forward. Lets the registration page answer "am I already registered
    here?" from the profile JWT alone. 404 when none of the three match.
    """
    if identity is None:
        raise HTTPException(401, "Profile authentication required")

    reg = _get_registration(rid)
    fields = "player_id, player_name, passphrase, token, answers, registered_at"
    with get_db() as conn:
        row = conn.execute(
            f"SELECT {fields} FROM registrants WHERE registration_id = ? AND profile_id = ?",
            (reg["id"], identity.profile_id),
        ).fetchone()
        if row is None:
            profile_row = conn.execute(
                "SELECT passphrase, email, email_verified_at FROM player_profiles WHERE id = ?",
                (identity.profile_id,),
            ).fetchone()
            if profile_row is not None:
                row = conn.execute(
                    f"SELECT {fields} FROM registrants WHERE registration_id = ? AND passphrase = ?",
                    (reg["id"], profile_row["passphrase"]),
                ).fetchone()
                if row is None and profile_row["email"] and profile_row["email_verified_at"]:
                    row = conn.execute(
                        f"""SELECT {fields} FROM registrants
                             WHERE registration_id = ? AND profile_id IS NULL
                               AND LOWER(email) = LOWER(?)""",
                        (reg["id"], profile_row["email"]),
                    ).fetchone()
                    if row is not None:
                        conn.execute(
                            """UPDATE registrants SET profile_id = ?
                                WHERE registration_id = ? AND player_id = ? AND profile_id IS NULL""",
                            (identity.profile_id, reg["id"], row["player_id"]),
                        )
    if row is None:
        raise HTTPException(404, "No registration for this profile in this lobby")

    answers: dict = {}
    if row["answers"]:
        try:
            answers = json.loads(row["answers"])
        except (json.JSONDecodeError, ValueError):
            pass
    return _login_out(reg, {**dict(row), "answers": answers})


@router.patch("/{rid}/player-answers", response_model=RegistrantLoginOut)
async def player_update_answers(rid: str, req: RegistrantAnswersUpdateIn, request: Request) -> RegistrantLoginOut:
    """Allow a returning player to update their own answers by passphrase."""
    client_ip = _client_ip(request)
    _public_passphrase_rate_limiter.check(client_ip, "Too many update attempts — try again later")
    _public_passphrase_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    reg_id = reg["id"]

    if not reg["open"]:
        raise HTTPException(400, "Registration is closed")

    # Block updates for players already assigned to a tournament
    tids = _parse_tids(reg.get("converted_to_tids"))
    if tids:
        assigned_ids = _get_assigned_player_ids(tids)
        with get_db() as conn:
            row = conn.execute(
                "SELECT player_id FROM registrants WHERE registration_id = ? AND passphrase = ?",
                (reg_id, req.passphrase),
            ).fetchone()
        if row and row["player_id"] in assigned_ids:
            raise HTTPException(400, "You have already been assigned to a tournament")

    questions = _parse_questions(reg.get("questions"))
    _validate_answers(questions, req.answers)

    answers_json = json.dumps(req.answers) if req.answers else None
    changed_at = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        row = conn.execute(
            "SELECT player_id, player_name, answers FROM registrants WHERE registration_id = ? AND passphrase = ?",
            (reg_id, req.passphrase),
        ).fetchone()
        if row is None:
            raise HTTPException(401, "Passphrase not found")
        cur = conn.execute(
            "UPDATE registrants SET answers = ? WHERE registration_id = ? AND passphrase = ?",
            (answers_json, reg_id, req.passphrase),
        )
        if cur.rowcount == 0:
            raise HTTPException(401, "Passphrase not found")
        answers_logged = _record_answer_changes(
            conn,
            reg_id,
            row["player_id"],
            row["player_name"],
            questions,
            _parse_answers(row["answers"]),
            req.answers,
            changed_at,
        )
    if answers_logged:
        notify_global()

    result = lookup_registrant_by_passphrase(reg_id, req.passphrase)
    if result is None:
        raise HTTPException(401, "Passphrase not found")
    return _login_out(reg, result)


@router.post("/{rid}/player-cancel")
async def player_cancel_registration(rid: str, req: RegistrantLoginIn, request: Request) -> dict:
    """Allow a returning player to cancel their own registration by passphrase."""
    client_ip = _client_ip(request)
    _public_passphrase_rate_limiter.check(client_ip, "Too many cancellation attempts — try again later")
    _public_passphrase_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    reg_id = reg["id"]

    if not reg["open"]:
        raise HTTPException(400, "Registration is closed")

    # Block cancellation for players already assigned to a tournament
    tids = _parse_tids(reg.get("converted_to_tids"))
    if tids:
        assigned_ids = _get_assigned_player_ids(tids)
        with get_db() as conn:
            row = conn.execute(
                "SELECT player_id FROM registrants WHERE registration_id = ? AND passphrase = ?",
                (reg_id, req.passphrase),
            ).fetchone()
        if row and row["player_id"] in assigned_ids:
            raise HTTPException(400, "You have already been assigned to a tournament and cannot cancel")

    async with _get_registration_lock(reg_id):
        with get_db() as conn:
            cancelled = conn.execute(
                "SELECT player_id, player_name FROM registrants WHERE registration_id = ? AND passphrase = ?",
                (reg_id, req.passphrase),
            ).fetchone()
            if cancelled is None:
                raise HTTPException(401, "Passphrase not found")
            notices = _delete_registrant_row(conn, reg_id, cancelled["player_id"])
    _payments.on_participant_removed("registration", reg_id, cancelled["player_id"], actor="player")
    _send_notices(reg, notices or [])
    notify_signup_cancelled(reg, cancelled["player_name"])
    return {"ok": True}


@router.delete("/{rid}/alias")
async def delete_registration_alias(rid: str, user: User = Depends(require_not_demo)) -> dict:
    """Remove the alias from a registration."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    with get_db() as conn:
        conn.execute("UPDATE registrations SET alias = NULL WHERE id = ?", (reg["id"],))
    return {"ok": True}


# ────────────────────────────────────────────────────────────────────────────
# Per-registration email settings
# ────────────────────────────────────────────────────────────────────────────


def _get_reg_email_settings(reg: dict) -> LobbyEmailSettings:
    """Return the email settings for a registration lobby, falling back to defaults."""
    raw = reg.get("email_settings")
    if raw:
        try:
            return LobbyEmailSettings(**json.loads(raw))
        except (json.JSONDecodeError, ValueError, TypeError):
            pass
    return LobbyEmailSettings()


@router.get("/{rid}/email-settings")
def get_reg_email_settings(rid: str, user: User = Depends(get_current_user)) -> dict:
    """Return the current per-registration email customisation settings."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    return _get_reg_email_settings(reg).model_dump()


@router.patch("/{rid}/email-settings")
async def update_reg_email_settings(
    rid: str, req: LobbyEmailSettingsRequest, user: User = Depends(get_current_user)
) -> dict:
    """Partially update per-registration email customisation settings.

    Only supplied (non-null) fields are changed.
    """
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    current = _get_reg_email_settings(reg)
    patch = req.model_dump(exclude_none=True)
    updated = current.model_copy(update=patch)
    with get_db() as conn:
        conn.execute(
            "UPDATE registrations SET email_settings = ? WHERE id = ?",
            (json.dumps(updated.model_dump()), reg["id"]),
        )
    return updated.model_dump()


# ────────────────────────────────────────────────────────────────────────────
# Email endpoints
# ────────────────────────────────────────────────────────────────────────────


@router.post("/{rid}/send-email/{player_id}")
async def send_registrant_email(
    rid: str, player_id: str, request: Request, user: User = Depends(get_current_user)
) -> dict:
    """Send login credentials email to a single registrant."""
    if not email_is_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = _client_ip(request)
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM registrants WHERE registration_id = ? AND player_id = ?",
            (reg_id, player_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Registrant not found")

    email = row["email"] if row["email"] else ""
    if not email or not is_valid_email(email):
        raise HTTPException(422, "No valid email address on file for this player")

    es = _get_reg_email_settings(reg)
    subject, body = render_credentials_email(
        lobby_name=reg["name"],
        player_name=row["player_name"],
        passphrase=row["passphrase"],
        token=row["token"],
        lobby_alias=reg.get("alias"),
        lobby_id=reg_id,
        reply_to=es.reply_to,
        lang=row["lang"],
    )
    ok = await send_email(email, subject, body, sender_name=es.sender_name, reply_to=es.reply_to)
    if not ok:
        raise HTTPException(502, "Failed to send email — check server SMTP configuration")
    return {"sent": True}


@router.post("/{rid}/send-all-emails")
async def send_all_registrant_emails(rid: str, request: Request, user: User = Depends(get_current_user)) -> dict:
    """Send login credentials emails to all registrants that have a valid email address."""
    if not email_is_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = _client_ip(request)
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]

    registrants = _get_registrants(reg_id)
    es = _get_reg_email_settings(reg)
    skipped = 0
    jobs: list[tuple[str, str, str]] = []
    for r in registrants:
        email = r.get("email", "")
        if not email or not is_valid_email(email):
            skipped += 1
            continue
        subject, body = render_credentials_email(
            lobby_name=reg["name"],
            player_name=r["player_name"],
            passphrase=r["passphrase"],
            token=r["token"],
            lobby_alias=reg.get("alias"),
            lobby_id=reg_id,
            reply_to=es.reply_to,
            lang=r.get("lang", "en"),
        )
        jobs.append((email, subject, body))
    sent, failed = await _send_emails_bounded(jobs, es)

    return {"sent": sent, "skipped": skipped, "failed": failed}


@router.post("/{rid}/send-message-emails")
async def send_registration_message_emails(
    rid: str,
    request: Request,
    req: SendMessageEmailsRequest | None = None,
    user: User = Depends(get_current_user),
) -> dict:
    """Send organizer message email to registrants with a valid email address.

    With ``eligible_only=true`` in the body, only registrants passing the
    stored participant filter receive the message.
    """
    if not email_is_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = _client_ip(request)
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]

    message = (reg.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "No organizer message set for this registration")

    registrants = _get_registrants(reg_id)
    if req is not None and req.eligible_only:
        eligible = set(_eligible_player_ids(reg, registrants))
        registrants = [r for r in registrants if r["player_id"] in eligible]
    es = _get_reg_email_settings(reg)
    skipped = 0
    jobs: list[tuple[str, str, str]] = []
    for r in registrants:
        email = r.get("email", "")
        if not email or not is_valid_email(email):
            skipped += 1
            continue
        subject, body = render_organizer_message_email(
            lobby_name=reg["name"],
            player_name=r["player_name"],
            message=message,
            token=r["token"],
            lobby_alias=reg.get("alias"),
            lobby_id=reg_id,
            reply_to=es.reply_to,
            lang=r.get("lang", "en"),
        )
        jobs.append((email, subject, body))
    sent, failed = await _send_emails_bounded(jobs, es)

    return {"sent": sent, "skipped": skipped, "failed": failed}


@router.post("/{rid}/send-cancellation-email/{player_id}")
async def send_cancellation_email(
    rid: str, player_id: str, request: Request, user: User = Depends(get_current_user)
) -> dict:
    """Send a registration cancellation confirmation email to a specific player."""
    if not email_is_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = _client_ip(request)
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM registrants WHERE registration_id = ? AND player_id = ?",
            (reg_id, player_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Registrant not found")

    email = row["email"] if row["email"] else ""
    if not email or not is_valid_email(email):
        raise HTTPException(422, "No valid email address on file for this player")

    es = _get_reg_email_settings(reg)
    subject, body = render_cancellation_email(
        lobby_name=reg["name"],
        player_name=row["player_name"],
        lobby_alias=reg.get("alias"),
        lobby_id=reg_id,
        reply_to=es.reply_to,
        lang=row["lang"],
    )
    ok = await send_email(email, subject, body, sender_name=es.sender_name, reply_to=es.reply_to)
    if not ok:
        raise HTTPException(502, "Failed to send email — check server SMTP configuration")
    return {"sent": True}


@router.post("/{rid}/send-waitlist-email/{player_id}")
async def send_waitlist_email(
    rid: str, player_id: str, request: Request, user: User = Depends(get_current_user)
) -> dict:
    """Send a waitlist spot-available notification email to a specific player."""
    if not email_is_configured():
        raise HTTPException(400, "Email is not configured on this server")

    client_ip = _client_ip(request)
    _email_send_rate_limiter.check(client_ip, "Too many email send attempts — try again later")
    _email_send_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    _require_registration_editor(reg, user)
    reg_id = reg["id"]

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM registrants WHERE registration_id = ? AND player_id = ?",
            (reg_id, player_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Registrant not found")

    email = row["email"] if row["email"] else ""
    if not email or not is_valid_email(email):
        raise HTTPException(422, "No valid email address on file for this player")

    es = _get_reg_email_settings(reg)
    subject, body = render_waitlist_spot_email(
        lobby_name=reg["name"],
        player_name=row["player_name"],
        token=row["token"],
        lobby_alias=reg.get("alias"),
        lobby_id=reg_id,
        reply_to=es.reply_to,
        lang=row["lang"],
    )
    ok = await send_email(email, subject, body, sender_name=es.sender_name, reply_to=es.reply_to)
    if not ok:
        raise HTTPException(502, "Failed to send email — check server SMTP configuration")
    return {"sent": True}


# ────────────────────────────────────────────────────────────────────────────
# Returning-player recovery by name (organizer-approved claims)
# ────────────────────────────────────────────────────────────────────────────
#
# For a returning player who has no code and no email on record, we let them
# find their past participation by name — but name is neither secret nor unique,
# so a name match can NEVER auto-link (that would enable impersonation and
# corrupt ELO history).  Instead the player raises a *claim* that the organizer,
# who knows who actually played, approves.  The name search is scoped to the
# current lobby's club/community to limit who-played-what exposure.


def _name_matches(query: str, candidate: str) -> bool:
    """Token-prefix match: every query token is a prefix of some candidate token.

    Both arguments must already be normalized. "den bel" matches
    "denis belyakov"; "belya" matches too; "denisx" does not.
    """
    candidate_tokens = candidate.split()
    return all(any(ct.startswith(qt) for ct in candidate_tokens) for qt in query.split())


def _schedule_hub_provision(email: str, lang: str = "en") -> None:
    """Eagerly provision a durable Hub profile for a captured registrant email.

    Any player recorded with a valid email gets a (non-ghost) Hub profile —
    whether or not they ever set one up — so a durable identity exists and they
    can log in by email (magic link).  Only the identity is created here:
    participations are NOT linked, so an unverified email never auto-claims past
    participations (linking happens on email verification).  This is a cheap
    SELECT+INSERT, run inline; best-effort so it never fails the request.
    """
    clean = (email or "").strip()
    if not clean or not is_valid_email(clean):
        return
    try:
        from .routes_player_space import _find_or_create_profile_for_email  # noqa: PLC0415

        _find_or_create_profile_for_email(clean, lang, link_participations=False)
    except Exception:  # pragma: no cover - best-effort; never affect registration
        logger.warning("hub provisioning failed for a registrant email", exc_info=True)


def _hub_login_token_for_email(email: str, lang: str = "en") -> str | None:
    """Find-or-create a Hub profile for ``email`` and return a short-lived login token.

    Used to embed ``#hub_token=`` in transactional email links so that clicking
    one verifies the email and connects the participation to a durable identity.
    Returns ``None`` on any failure so email sending is never blocked.

    Local imports avoid module import-order coupling with the Hub routes.
    """
    try:
        from .routes_player_space import _find_or_create_profile_for_email
        from ..auth.security import create_profile_token
        from datetime import timedelta

        profile_id = _find_or_create_profile_for_email(email, lang)
        if not profile_id:
            return None
        return create_profile_token(profile_id, expires_delta=timedelta(hours=24))
    except Exception:  # pragma: no cover - defensive; never block email send
        return None


@router.post("/{rid}/find-by-name", response_model=list[ParticipationMatchOut])
async def find_participations_by_name(
    rid: str, req: FindByNameRequest, request: Request
) -> list[ParticipationMatchOut]:
    """Search past participations by name within this lobby's club/community.

    Accent-insensitive token-prefix matching (autosuggest-friendly: "den bel"
    finds "Denis Belyakov").  Returns a short list of ``name + event`` matches
    with no emails, no passphrases, and no out-of-scope players.  Participations
    already linked to a real Hub profile are included with ``already_linked=True``
    so the player understands why they cannot be claimed.

    A player linked to a *ghost* profile (internal ELO-tracking identity, no
    owner) may have played many events — every one of them is listed
    individually (tournaments first) so the player recognizes their history;
    claiming any single one raises a claim on the whole ghost (all
    participations + ELO merge into the claimant at once on approval). Ghost
    profiles with club/community ELO but no live participation row (purged
    secrets / deleted tournament) still surface as a single context-free match,
    so long-returning players stay findable.

    Tournament participations also survive their own ``player_secrets`` row
    disappearing (360-day purge, or the tournament was deleted outright): every
    participant is snapshotted into ``player_history`` at finish, with
    ``club_id``/``community_id`` denormalized onto that row so scope can still
    be checked once the tournament itself is gone. Covers unlinked players who
    never got a ghost profile, not just ghosts with ELO.
    """
    client_ip = _client_ip(request)
    _find_by_name_rate_limiter.check(client_ip, "Too many lookups — try again later")
    _find_by_name_rate_limiter.record(client_ip)

    reg = _get_registration(rid)
    community_id = reg.get("community_id") or "open"
    club_id = reg.get("club_id")
    target = _normalize_name(req.player_name)
    if len(target) < 2:
        return []

    matches: list[ParticipationMatchOut] = []
    ghosts_with_events: set[str] = set()

    def _participation_match(entity_type: str, entity_id: str, entity_name: str, row) -> ParticipationMatchOut:
        """Build a match for one participation row.

        Ghost-linked rows keep their real event identity for display but carry
        ``ghost_profile_id`` so the frontend routes the claim to the ghost merge.
        """
        profile_id = row["profile_id"]
        if profile_id and row["is_ghost"]:
            ghosts_with_events.add(profile_id)
            return ParticipationMatchOut(
                entity_type=entity_type,
                entity_id=entity_id,
                entity_name=entity_name,
                player_id=row["player_id"],
                player_name=row["player_name"],
                already_linked=False,
                sport=row["sport"],
                event_date=row["event_date"] or None,
                ghost_profile_id=profile_id,
            )
        return ParticipationMatchOut(
            entity_type=entity_type,
            entity_id=entity_id,
            entity_name=entity_name,
            player_id=row["player_id"],
            player_name=row["player_name"],
            already_linked=profile_id is not None,
            sport=row["sport"],
            event_date=row["event_date"] or None,
        )

    def _search_blocking() -> None:
        """Full participation scan + Python-side accent-insensitive matching.

        Runs in a worker thread: on a large club this walks thousands of
        rows per (debounced) autosuggest keystroke and must not stall the
        event loop.
        """
        with get_db() as conn:
            # Tournaments in the same club/community (scope lives on the tournaments
            # table, joined via tournament_id — player_secrets has no scope columns).
            if club_id:
                tourn_rows = conn.execute(
                    """
                    SELECT ps.tournament_id, ps.player_id, ps.player_name, ps.profile_id,
                           COALESCE(pp.is_ghost, 0) AS is_ghost,
                           t.name AS tname, t.sport AS sport, t.created_at AS event_date
                      FROM player_secrets ps
                      JOIN tournaments t ON t.id = ps.tournament_id
                      LEFT JOIN player_profiles pp ON pp.id = ps.profile_id
                     WHERE t.club_id = ?
                    """,
                    (club_id,),
                ).fetchall()
            else:
                tourn_rows = conn.execute(
                    """
                    SELECT ps.tournament_id, ps.player_id, ps.player_name, ps.profile_id,
                           COALESCE(pp.is_ghost, 0) AS is_ghost,
                           t.name AS tname, t.sport AS sport, t.created_at AS event_date
                      FROM player_secrets ps
                      JOIN tournaments t ON t.id = ps.tournament_id
                      LEFT JOIN player_profiles pp ON pp.id = ps.profile_id
                     WHERE t.community_id = ?
                    """,
                    (community_id,),
                ).fetchall()
            for row in tourn_rows:
                if _name_matches(target, _normalize_name(row["player_name"])):
                    matches.append(_participation_match("tournament", row["tournament_id"], row["tname"] or "", row))

            # Durable history for tournaments whose player_secrets row is gone —
            # purged 360 days after finish, or the tournament itself was deleted.
            # club_id/community_id are denormalized onto player_history at finish
            # time specifically so this scope check survives both. Excludes rows
            # already covered by tourn_rows above (still-live player_secrets).
            if club_id:
                hist_rows = conn.execute(
                    """
                    SELECT ph.entity_id AS tournament_id, ph.player_id, ph.player_name, ph.profile_id,
                           COALESCE(pp.is_ghost, 0) AS is_ghost,
                           ph.entity_name AS tname, ph.sport AS sport, ph.finished_at AS event_date
                      FROM player_history ph
                      LEFT JOIN player_profiles pp ON pp.id = ph.profile_id
                     WHERE ph.entity_type = 'tournament' AND ph.club_id = ?
                       AND NOT EXISTS (
                           SELECT 1 FROM player_secrets ps
                            WHERE ps.tournament_id = ph.entity_id AND ps.player_id = ph.player_id
                       )
                    """,
                    (club_id,),
                ).fetchall()
            else:
                hist_rows = conn.execute(
                    """
                    SELECT ph.entity_id AS tournament_id, ph.player_id, ph.player_name, ph.profile_id,
                           COALESCE(pp.is_ghost, 0) AS is_ghost,
                           ph.entity_name AS tname, ph.sport AS sport, ph.finished_at AS event_date
                      FROM player_history ph
                      LEFT JOIN player_profiles pp ON pp.id = ph.profile_id
                     WHERE ph.entity_type = 'tournament' AND ph.community_id = ?
                       AND NOT EXISTS (
                           SELECT 1 FROM player_secrets ps
                            WHERE ps.tournament_id = ph.entity_id AND ps.player_id = ph.player_id
                       )
                    """,
                    (community_id,),
                ).fetchall()
            for row in hist_rows:
                if _name_matches(target, _normalize_name(row["player_name"])):
                    matches.append(_participation_match("tournament", row["tournament_id"], row["tname"] or "", row))

            # Registration lobbies in the same club/community (scope on registrations).
            if club_id:
                reg_rows = conn.execute(
                    """
                    SELECT r.registration_id, r.player_id, r.player_name, r.profile_id,
                           COALESCE(pp.is_ghost, 0) AS is_ghost,
                           reg.name AS rname, reg.sport AS sport, r.registered_at AS event_date
                      FROM registrants r
                      JOIN registrations reg ON reg.id = r.registration_id
                      LEFT JOIN player_profiles pp ON pp.id = r.profile_id
                     WHERE reg.club_id = ?
                       AND r.registration_id != ?
                    """,
                    (club_id, reg["id"]),
                ).fetchall()
            else:
                reg_rows = conn.execute(
                    """
                    SELECT r.registration_id, r.player_id, r.player_name, r.profile_id,
                           COALESCE(pp.is_ghost, 0) AS is_ghost,
                           reg.name AS rname, reg.sport AS sport, r.registered_at AS event_date
                      FROM registrants r
                      JOIN registrations reg ON reg.id = r.registration_id
                      LEFT JOIN player_profiles pp ON pp.id = r.profile_id
                     WHERE reg.community_id = ?
                       AND r.registration_id != ?
                    """,
                    (community_id, reg["id"]),
                ).fetchall()
            for row in reg_rows:
                if _name_matches(target, _normalize_name(row["player_name"])):
                    matches.append(
                        _participation_match("registration", row["registration_id"], row["rname"] or "", row)
                    )

            # Ghost profiles with ELO history in this club/community — durable even
            # after their player_secrets rows are purged (360 days post-finish) or
            # their tournaments deleted, so long-returning players stay findable.
            if club_id:
                ghost_rows = conn.execute(
                    """
                    SELECT DISTINCT pp.id, pp.name
                      FROM profile_club_elo pce
                      JOIN player_profiles pp ON pp.id = pce.profile_id
                     WHERE pce.club_id = ? AND pp.is_ghost = 1
                    """,
                    (club_id,),
                ).fetchall()
            else:
                ghost_rows = conn.execute(
                    """
                    SELECT DISTINCT pp.id, pp.name
                      FROM profile_community_elo pce
                      JOIN player_profiles pp ON pp.id = pce.profile_id
                     WHERE pce.community_id = ? AND pp.is_ghost = 1
                    """,
                    (community_id,),
                ).fetchall()
            for row in ghost_rows:
                if row["id"] not in ghosts_with_events and _name_matches(target, _normalize_name(row["name"])):
                    matches.append(
                        ParticipationMatchOut(
                            entity_type="profile",
                            entity_id=row["id"],
                            entity_name="",
                            player_id=row["id"],
                            player_name=row["name"],
                            already_linked=False,
                            ghost_profile_id=row["id"],
                        )
                    )

    await asyncio.to_thread(_search_blocking)
    matches = drop_deleted(matches)

    # Exact-name matches first, claimable before already-linked, tournaments
    # before registrations before context-free profile rows; then cap so a
    # common name can't be used to enumerate a whole club.
    _type_rank = {"tournament": 0, "registration": 1, "profile": 2}
    matches.sort(
        key=lambda m: (
            _normalize_name(m.player_name) != target,
            m.already_linked,
            _type_rank.get(m.entity_type, 3),
        )
    )
    return matches[:20]


@router.post("/{rid}/claim-participation")
async def claim_participation(rid: str, req: ClaimParticipationRequest, request: Request) -> dict:
    """Raise a pending claim tying a name-matched participation to a Hub profile.

    Nothing is linked here — an organizer must approve the claim.  The claimant
    identifies their profile by passphrase (created/logged-in on this page).
    """
    client_ip = _client_ip(request)
    _public_passphrase_rate_limiter.check(client_ip, "Too many requests — try again later")
    _public_passphrase_rate_limiter.record(client_ip)

    reg = _get_registration(rid)

    profile = lookup_profile_by_passphrase(req.profile_passphrase.strip())
    if profile is None:
        raise HTTPException(401, "Player Hub profile not recognised")

    if req.entity_type not in ("tournament", "registration", "profile"):
        raise HTTPException(400, "Invalid entity type")

    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        # Verify the target participation exists and is still unclaimed.
        if req.entity_type == "profile":
            # Claim a whole ghost profile (internal tracking identity) — approval
            # merges its participations + ELO into the claimant's profile.
            prow = conn.execute(
                "SELECT name, is_ghost FROM player_profiles WHERE id = ? AND deleted_at IS NULL",
                (req.entity_id,),
            ).fetchone()
            if prow is None or not prow["is_ghost"]:
                raise HTTPException(404, "Participation not found")
            # One claim per ghost: normalize player_id to the ghost id so
            # matches shown with different event context dedupe to one claim.
            player_id = req.entity_id
            player_name = prow["name"] or ""
            entity_name = prow["name"] or ""
        else:
            if req.entity_type == "tournament":
                row = conn.execute(
                    "SELECT player_name, profile_id FROM player_secrets WHERE tournament_id = ? AND player_id = ?",
                    (req.entity_id, req.player_id),
                ).fetchone()
                entity_name_row = conn.execute("SELECT name FROM tournaments WHERE id = ?", (req.entity_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT player_name, profile_id FROM registrants WHERE registration_id = ? AND player_id = ?",
                    (req.entity_id, req.player_id),
                ).fetchone()
                entity_name_row = conn.execute(
                    "SELECT name FROM registrations WHERE id = ?", (req.entity_id,)
                ).fetchone()
            if row is None:
                raise HTTPException(404, "Participation not found")
            if is_deleted_name(conn, row["player_name"] or "") or (
                row["profile_id"] and is_deleted_profile(conn, row["profile_id"])
            ):
                raise HTTPException(404, "Participation not found")
            if row["profile_id"]:
                raise HTTPException(409, "This participation is already linked to a profile")
            player_id = req.player_id
            player_name = row["player_name"] or ""
            entity_name = (entity_name_row["name"] if entity_name_row else "") or ""

        # Avoid duplicate pending claims for the same participation by the same profile.
        dup = conn.execute(
            """SELECT 1 FROM participation_claims
               WHERE profile_id = ? AND entity_type = ? AND entity_id = ? AND player_id = ?
                 AND status = 'pending' LIMIT 1""",
            (profile["id"], req.entity_type, req.entity_id, player_id),
        ).fetchone()
        if dup:
            return {"ok": True, "status": "pending"}

        claim_id = uuid.uuid4().hex
        conn.execute(
            """INSERT INTO participation_claims
               (id, profile_id, entity_type, entity_id, entity_name, player_id, player_name,
                registration_id, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
            (
                claim_id,
                profile["id"],
                req.entity_type,
                req.entity_id,
                entity_name,
                player_id,
                player_name,
                reg["id"],
                now,
            ),
        )

    return {"ok": True, "status": "pending"}


@router.get("/{rid}/claims", response_model=list[ParticipationClaimOut])
def list_participation_claims(rid: str, user: User = Depends(get_current_user)) -> list[ParticipationClaimOut]:
    """Organizer: list pending participation claims raised from this lobby."""
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)

    out: list[ParticipationClaimOut] = []
    with get_db() as conn:
        rows = conn.execute(
            """SELECT c.*, p.name AS claimant_name, p.email AS claimant_email
                 FROM participation_claims c
                 LEFT JOIN player_profiles p ON p.id = c.profile_id
                WHERE c.registration_id = ? AND c.status = 'pending'
                ORDER BY c.created_at""",
            (reg["id"],),
        ).fetchall()
        for row in rows:
            out.append(
                ParticipationClaimOut(
                    id=row["id"],
                    profile_id=row["profile_id"],
                    entity_type=row["entity_type"],
                    entity_id=row["entity_id"],
                    entity_name=row["entity_name"] or "",
                    player_id=row["player_id"],
                    player_name=row["player_name"] or "",
                    claimant_name=row["claimant_name"] or "",
                    claimant_email=row["claimant_email"] or "",
                    status=row["status"],
                    created_at=row["created_at"],
                )
            )
    return out


@router.post("/{rid}/claims/{claim_id}/resolve")
async def resolve_participation_claim(
    rid: str, claim_id: str, approve: bool = Query(...), user: User = Depends(get_current_user)
) -> dict:
    """Organizer: approve or reject a pending participation claim.

    On approve, the claimed participation is linked to the claimant's profile
    (``profile_id`` set) and its history + ELO are backfilled, exactly as the
    passphrase-based ``/link`` flow does.  For ``entity_type="profile"`` claims
    the target is a ghost profile, which is merged wholesale (participations,
    history, ELO) into the claimant's profile.
    """
    reg = _get_registration(rid)
    _require_registration_editor(reg, user)

    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        claim = conn.execute(
            "SELECT * FROM participation_claims WHERE id = ? AND registration_id = ?",
            (claim_id, reg["id"]),
        ).fetchone()
        if claim is None:
            raise HTTPException(404, "Claim not found")
        if claim["status"] != "pending":
            raise HTTPException(409, "Claim already resolved")

        if not approve:
            conn.execute(
                "UPDATE participation_claims SET status = 'rejected', resolved_at = ?, resolved_by = ? WHERE id = ?",
                (now, user.username, claim_id),
            )
            return {"ok": True, "status": "rejected"}

    profile_id = claim["profile_id"]
    if claim["entity_type"] == "profile":
        # Merge the claimed ghost profile into the claimant's profile.  Uses
        # its own connections, so it runs outside the claim-row transaction.
        from .routes_admin_players import merge_ghost_into_profile

        if not merge_ghost_into_profile(profile_id, claim["entity_id"]):
            raise HTTPException(409, "This player record no longer exists — it may already have been merged")
        with get_db() as conn:
            conn.execute(
                "UPDATE participation_claims SET status = 'approved', resolved_at = ?, resolved_by = ? WHERE id = ?",
                (now, user.username, claim_id),
            )
    else:
        with get_db() as conn:
            # Link the participation only if still unclaimed.
            if claim["entity_type"] == "tournament":
                conn.execute(
                    "UPDATE player_secrets SET profile_id = ? WHERE tournament_id = ? AND player_id = ? AND profile_id IS NULL",
                    (profile_id, claim["entity_id"], claim["player_id"]),
                )
            else:
                conn.execute(
                    "UPDATE registrants SET profile_id = ? WHERE registration_id = ? AND player_id = ? AND profile_id IS NULL",
                    (profile_id, claim["entity_id"], claim["player_id"]),
                )
            conn.execute(
                "UPDATE participation_claims SET status = 'approved', resolved_at = ?, resolved_by = ? WHERE id = ?",
                (now, user.username, claim_id),
            )

    # Backfill history for the newly-linked participation; ELO is recalculated
    # by the flush after this request.
    # Local import avoids any module import-order coupling with the Hub routes.
    from .routes_player_space import _backfill_finished_secrets, _backfill_history_for_profile
    from .elo_recalc import mark_elo_dirty

    _backfill_history_for_profile(profile_id)
    _backfill_finished_secrets(profile_id)
    mark_elo_dirty([profile_id])

    return {"ok": True, "status": "approved"}
