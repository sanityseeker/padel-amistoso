"""
SQLite database bootstrap for the backend.

All tables live in a single ``padel.db`` file under the configured DATA_DIR.
WAL mode is enabled for better concurrent-read performance — multiple readers
can proceed in parallel while a write is in progress.

Schema overview
---------------
tournaments
    Each row is one tournament.  The Python tournament object is stored as a
    pickle BLOB so we preserve the full domain model without a complex ORM
    mapping.  Scalar metadata (name, owner, alias, …) are real columns so
    they can be queried/filtered cheaply.

meta
    Key/value table for process-global counters (e.g. the tournament ID
    sequence number).

users
    One row per registered user.  Passwords are always stored as bcrypt
    hashes — never plaintext.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone

from ..config import DATA_DIR
from ..models import QuestionType

import json

DB_PATH = DATA_DIR / "padel.db"
SQLITE_TIMEOUT_SECS = float(os.environ.get("PADEL_SQLITE_TIMEOUT_SECS", "15"))
SQLITE_BUSY_TIMEOUT_MS = int(os.environ.get("PADEL_SQLITE_BUSY_TIMEOUT_MS", "15000"))
SQLITE_SYNCHRONOUS = os.environ.get("PADEL_SQLITE_SYNCHRONOUS", "NORMAL").upper()

_VALID_SYNCHRONOUS_LEVELS = {"OFF", "NORMAL", "FULL", "EXTRA"}

_DDL = """
CREATE TABLE IF NOT EXISTS communities (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    created_by  TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tournaments (
    id               TEXT    PRIMARY KEY,
    name             TEXT    NOT NULL,
    type             TEXT    NOT NULL,
    owner            TEXT    NOT NULL,
    public           INTEGER NOT NULL DEFAULT 1,
    alias            TEXT,
    tv_settings      TEXT,
    tournament_blob  BLOB    NOT NULL,
    version          INTEGER NOT NULL DEFAULT 0,
    sport            TEXT    NOT NULL DEFAULT 'padel',
    community_id     TEXT    NOT NULL DEFAULT 'open' REFERENCES communities(id),
    created_at       TEXT    NOT NULL DEFAULT '',
    season_id        TEXT,
    club_id          TEXT    REFERENCES clubs(id) ON DELETE SET NULL,
    admin_notes      TEXT,
    starts_at        TEXT,
    ends_at          TEXT,
    timezone         TEXT,
    location         TEXT,
    round_timer      TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_tournaments_alias
    ON tournaments (alias) WHERE alias IS NOT NULL;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT    PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS users (
    username             TEXT    PRIMARY KEY,
    password_hash        TEXT    NOT NULL,
    role                 TEXT    NOT NULL DEFAULT 'user',
    disabled             INTEGER NOT NULL DEFAULT 0,
    email                TEXT,
    default_community_id TEXT    NOT NULL DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS pending_auth_tokens (
    token_hash   TEXT    PRIMARY KEY,
    email        TEXT    NOT NULL,
    token_type   TEXT    NOT NULL,
    role         TEXT,
    expires_at   REAL    NOT NULL,
    used_at      REAL
);

CREATE INDEX IF NOT EXISTS idx_pat_email
    ON pending_auth_tokens (email);

CREATE TABLE IF NOT EXISTS tournament_shares (
    tournament_id TEXT NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    username      TEXT NOT NULL,
    PRIMARY KEY (tournament_id, username)
);

CREATE INDEX IF NOT EXISTS idx_tournament_shares_tid
    ON tournament_shares (tournament_id);

CREATE INDEX IF NOT EXISTS idx_tournament_shares_username
    ON tournament_shares (username);

CREATE TABLE IF NOT EXISTS player_secrets (
    tournament_id TEXT    NOT NULL,
    player_id     TEXT    NOT NULL,
    player_name   TEXT    NOT NULL DEFAULT '',
    passphrase    TEXT    NOT NULL,
    token         TEXT    NOT NULL,
    contact       TEXT    NOT NULL DEFAULT '',
    email         TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (tournament_id, player_id)
);

CREATE INDEX IF NOT EXISTS idx_ps_tournament
    ON player_secrets (tournament_id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_ps_token
    ON player_secrets (token);

CREATE TABLE IF NOT EXISTS registrations (
    id                TEXT    PRIMARY KEY,
    name              TEXT    NOT NULL,
    owner             TEXT    NOT NULL,
    open              INTEGER NOT NULL DEFAULT 1,
    join_code         TEXT,
    questions         TEXT,
    description       TEXT,
    message           TEXT,
    alias             TEXT    UNIQUE,
    converted_to_tid  TEXT,
    converted_to_tids TEXT    NOT NULL DEFAULT '[]',
    listed            INTEGER NOT NULL DEFAULT 0,
    archived          INTEGER NOT NULL DEFAULT 0,
    sport             TEXT    NOT NULL DEFAULT 'padel',
    auto_send_email   INTEGER NOT NULL DEFAULT 0,
    email_requirement TEXT    NOT NULL DEFAULT 'optional',
    participant_filter TEXT,
    admin_notes       TEXT,
    payment_settings  TEXT,
    community_id      TEXT    NOT NULL DEFAULT 'open' REFERENCES communities(id),
    club_id           TEXT    REFERENCES clubs(id) ON DELETE SET NULL,
    created_at        TEXT    NOT NULL,
    starts_at         TEXT,
    ends_at           TEXT,
    timezone          TEXT,
    location          TEXT,
    max_players       INTEGER
);

-- One row per automatic "your event is tomorrow" message. starts_at is part of the
-- key, so a moved event can remind again.
CREATE TABLE IF NOT EXISTS event_reminders_sent (
    entity_type TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    player_id   TEXT NOT NULL,
    starts_at   TEXT NOT NULL,
    sent_at     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (entity_type, entity_id, player_id, starts_at)
);

CREATE TABLE IF NOT EXISTS registrants (
    registration_id TEXT    NOT NULL REFERENCES registrations(id) ON DELETE CASCADE,
    player_id       TEXT    NOT NULL,
    player_name     TEXT    NOT NULL,
    passphrase      TEXT    NOT NULL,
    token           TEXT    NOT NULL,
    answers         TEXT,
    email           TEXT    NOT NULL DEFAULT '',
    registered_at   TEXT    NOT NULL,
    -- This player's own partner choice. A pair is two confirmed rows that point at each other.
    partner_id      TEXT,
    partner_name    TEXT,
    partner_status  TEXT,
    PRIMARY KEY (registration_id, player_id)
);

CREATE INDEX IF NOT EXISTS idx_reg_registrants
    ON registrants (registration_id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_reg_token
    ON registrants (token);

CREATE TABLE IF NOT EXISTS registration_answer_changes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    registration_id TEXT    NOT NULL,
    player_id       TEXT    NOT NULL,
    player_name     TEXT    NOT NULL,
    changed_at      TEXT    NOT NULL,
    changes         TEXT    NOT NULL,
    FOREIGN KEY (registration_id, player_id)
        REFERENCES registrants (registration_id, player_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_registration_answer_changes_latest
    ON registration_answer_changes (registration_id, id DESC);

-- The newest answer change each organizer has seen, per lobby. Newer changes
-- mark the lobby on that organizer's hub, on every device they use.
CREATE TABLE IF NOT EXISTS registration_answer_seen (
    registration_id TEXT    NOT NULL REFERENCES registrations(id) ON DELETE CASCADE,
    username        TEXT    NOT NULL,
    last_seen_id    INTEGER NOT NULL,
    cleared_id      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (registration_id, username)
);

CREATE TABLE IF NOT EXISTS registration_shares (
    registration_id TEXT NOT NULL REFERENCES registrations(id) ON DELETE CASCADE,
    username        TEXT NOT NULL,
    PRIMARY KEY (registration_id, username)
);

CREATE INDEX IF NOT EXISTS idx_registration_shares_rid
    ON registration_shares (registration_id);

CREATE INDEX IF NOT EXISTS idx_registration_shares_username
    ON registration_shares (username);

CREATE TABLE IF NOT EXISTS player_profiles (
    id          TEXT PRIMARY KEY,
    passphrase  TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL DEFAULT '',
    email       TEXT NOT NULL DEFAULT '',
    email_verified_at TEXT,
    contact     TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_player_profiles_passphrase
    ON player_profiles (passphrase);

CREATE TABLE IF NOT EXISTS player_history (
    -- Nullable: every participant gets a snapshot at tournament finish, linked
    -- or not, so the record survives player_secrets purge / tournament
    -- deletion; profile_id fills in later when the player claims/links.
    profile_id      TEXT,
    entity_type     TEXT NOT NULL,
    entity_id       TEXT NOT NULL,
    entity_name     TEXT NOT NULL DEFAULT '',
    player_id       TEXT NOT NULL,
    player_name     TEXT NOT NULL DEFAULT '',
    finished_at     TEXT NOT NULL,
    rank            INTEGER,
    total_players   INTEGER,
    wins            INTEGER NOT NULL DEFAULT 0,
    losses          INTEGER NOT NULL DEFAULT 0,
    draws           INTEGER NOT NULL DEFAULT 0,
    points_for      INTEGER NOT NULL DEFAULT 0,
    points_against  INTEGER NOT NULL DEFAULT 0,
    sport           TEXT    NOT NULL DEFAULT 'padel',
    top_partners    TEXT,
    top_rivals      TEXT,
    all_partners    TEXT,
    all_rivals      TEXT,
    -- How far the player got in the play-offs; the rank is the one from before them.
    playoff_stage      TEXT,
    playoff_stage_rank INTEGER,
    -- Denormalized from the tournament at snapshot time so an unlinked
    -- participant stays scope-checkable (for find-by-name) after the
    -- tournament row itself is purged/deleted.
    club_id         TEXT,
    community_id    TEXT NOT NULL DEFAULT 'open',
    -- player_id (not profile_id) is the stable key: it's unique per
    -- participation and never changes when profile_id transitions from NULL
    -- to a ghost/real profile.
    PRIMARY KEY (player_id, entity_type, entity_id)
);

CREATE INDEX IF NOT EXISTS idx_player_history_profile
    ON player_history (profile_id);

CREATE TABLE IF NOT EXISTS player_tournament_path_cache (
    profile_id         TEXT    NOT NULL,
    entity_id          TEXT    NOT NULL,
    player_id          TEXT    NOT NULL,
    tournament_version INTEGER NOT NULL,
    payload            TEXT    NOT NULL,
    updated_at         TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (profile_id, entity_id, player_id)
);

CREATE INDEX IF NOT EXISTS idx_player_path_cache_profile
    ON player_tournament_path_cache (profile_id);

CREATE TABLE IF NOT EXISTS push_subscriptions (
    tournament_id      TEXT NOT NULL,
    player_id          TEXT NOT NULL,
    endpoint           TEXT NOT NULL,
    subscription_json   TEXT NOT NULL,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (tournament_id, player_id)
);

CREATE INDEX IF NOT EXISTS idx_push_sub_tid
    ON push_subscriptions (tournament_id);

CREATE INDEX IF NOT EXISTS idx_push_sub_endpoint
    ON push_subscriptions (endpoint);

-- One browser of a Player Hub profile: it gets the notifications of every event of the profile.
CREATE TABLE IF NOT EXISTS profile_push_subscriptions (
    endpoint           TEXT PRIMARY KEY,
    profile_id         TEXT NOT NULL,
    subscription_json  TEXT NOT NULL,
    created_at         TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_profile_push_sub_profile
    ON profile_push_subscriptions (profile_id);

-- One browser of an organizer account. Separate from the player tables: one browser can be in both.
CREATE TABLE IF NOT EXISTS organizer_push_subscriptions (
    endpoint           TEXT PRIMARY KEY,
    username           TEXT NOT NULL,
    subscription_json  TEXT NOT NULL,
    lang               TEXT NOT NULL DEFAULT 'en',
    created_at         TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_organizer_push_user
    ON organizer_push_subscriptions (username);

-- Alert switches that differ from the default; a missing row or key means on.
CREATE TABLE IF NOT EXISTS organizer_alert_settings (
    username TEXT PRIMARY KEY,
    settings TEXT NOT NULL
);

-- Automatic payment reminders already sent: one per fee and due date.
CREATE TABLE IF NOT EXISTS payment_auto_reminders (
    entity_type        TEXT NOT NULL,
    entity_id          TEXT NOT NULL,
    player_id          TEXT NOT NULL,
    due_at             TEXT NOT NULL,
    sent_at            TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (entity_type, entity_id, player_id, due_at)
);

CREATE TABLE IF NOT EXISTS player_elo (
    tournament_id   TEXT    NOT NULL,
    player_id       TEXT    NOT NULL,
    sport           TEXT    NOT NULL DEFAULT 'padel',
    elo_before      REAL    NOT NULL,
    elo_after       REAL    NOT NULL,
    matches_played  INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT    NOT NULL,
    PRIMARY KEY (tournament_id, player_id, sport)
);

CREATE INDEX IF NOT EXISTS idx_player_elo_player
    ON player_elo (player_id, sport);

CREATE INDEX IF NOT EXISTS idx_player_elo_tournament
    ON player_elo (tournament_id);

CREATE TABLE IF NOT EXISTS player_elo_log (
    tournament_id   TEXT    NOT NULL,
    sport           TEXT    NOT NULL DEFAULT 'padel',
    match_id        TEXT    NOT NULL,
    player_id       TEXT    NOT NULL,
    match_order     INTEGER NOT NULL DEFAULT 0,
    elo_before      REAL    NOT NULL,
    elo_after       REAL    NOT NULL,
    elo_delta       REAL    NOT NULL,
    match_payload   TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    PRIMARY KEY (tournament_id, sport, match_id, player_id)
);

CREATE INDEX IF NOT EXISTS idx_player_elo_log_player
    ON player_elo_log (player_id, sport, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_player_elo_log_tournament
    ON player_elo_log (tournament_id, sport, updated_at DESC);

CREATE TABLE IF NOT EXISTS profile_community_elo (
    profile_id    TEXT NOT NULL,
    community_id  TEXT NOT NULL DEFAULT 'open',
    sport         TEXT NOT NULL DEFAULT 'padel',
    elo           REAL NOT NULL DEFAULT 1000,
    matches       INTEGER NOT NULL DEFAULT 0,
    tier_id       TEXT,
    PRIMARY KEY (profile_id, community_id, sport)
);

CREATE INDEX IF NOT EXISTS idx_profile_community_elo_community
    ON profile_community_elo (community_id, sport);

CREATE TABLE IF NOT EXISTS clubs (
    id             TEXT PRIMARY KEY,
    community_id   TEXT NOT NULL REFERENCES communities(id),
    name           TEXT NOT NULL,
    logo_path      TEXT,
    email_settings TEXT,
    slug           TEXT UNIQUE,
    created_by     TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_clubs_community_id
    ON clubs (community_id);

CREATE TABLE IF NOT EXISTS profile_club_elo (
    profile_id  TEXT    NOT NULL,
    club_id     TEXT    NOT NULL REFERENCES clubs(id) ON DELETE CASCADE,
    sport       TEXT    NOT NULL DEFAULT 'padel',
    elo         REAL    NOT NULL DEFAULT 1000,
    matches     INTEGER NOT NULL DEFAULT 0,
    tier_id     TEXT,
    hidden      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile_id, club_id, sport)
);

CREATE INDEX IF NOT EXISTS idx_profile_club_elo_club
    ON profile_club_elo (club_id, sport);

CREATE INDEX IF NOT EXISTS idx_profile_club_elo_profile
    ON profile_club_elo (profile_id, sport);

CREATE TABLE IF NOT EXISTS club_shares (
    club_id  TEXT NOT NULL REFERENCES clubs(id) ON DELETE CASCADE,
    username TEXT NOT NULL,
    PRIMARY KEY (club_id, username)
);

CREATE INDEX IF NOT EXISTS idx_club_shares_club
    ON club_shares (club_id);

CREATE INDEX IF NOT EXISTS idx_club_shares_username
    ON club_shares (username);

CREATE TABLE IF NOT EXISTS club_tiers (
    id       TEXT PRIMARY KEY,
    club_id  TEXT NOT NULL REFERENCES clubs(id) ON DELETE CASCADE,
    name     TEXT NOT NULL,
    sport    TEXT NOT NULL DEFAULT 'padel',
    base_elo REAL NOT NULL DEFAULT 1000,
    position INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_club_tiers_club
    ON club_tiers (club_id);

CREATE TABLE IF NOT EXISTS seasons (
    id                TEXT PRIMARY KEY,
    club_id           TEXT NOT NULL REFERENCES clubs(id) ON DELETE CASCADE,
    name              TEXT NOT NULL,
    active            INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT NOT NULL,
    frozen_standings  TEXT,
    archived_at       TEXT
);

CREATE INDEX IF NOT EXISTS idx_seasons_club
    ON seasons (club_id);

CREATE TABLE IF NOT EXISTS participation_claims (
    id            TEXT PRIMARY KEY,
    profile_id    TEXT NOT NULL,
    entity_type   TEXT NOT NULL,          -- 'tournament' | 'registration'
    entity_id     TEXT NOT NULL,          -- tournament_id or registration_id
    entity_name   TEXT NOT NULL DEFAULT '',
    player_id     TEXT NOT NULL,          -- the per-event player id being claimed
    player_name   TEXT NOT NULL DEFAULT '',
    registration_id TEXT,                 -- lobby the claim was raised from (for organizer routing)
    status        TEXT NOT NULL DEFAULT 'pending',  -- 'pending' | 'approved' | 'rejected'
    created_at    TEXT NOT NULL,
    resolved_at   TEXT,
    resolved_by   TEXT
);

CREATE INDEX IF NOT EXISTS idx_participation_claims_registration
    ON participation_claims (registration_id, status);

CREATE INDEX IF NOT EXISTS idx_participation_claims_profile
    ON participation_claims (profile_id, status);

-- Player payment tracking (phase 1). Rows are created lazily: a participant
-- without a row counts as "unpaid" while the lobby/tournament has a fee.
-- No FK cascade from registrants on purpose: payment state must survive
-- registrant removal, lobby deletion and lobby -> tournament conversion.
CREATE TABLE IF NOT EXISTS registrant_payments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    registration_id TEXT,
    tournament_id   TEXT,
    player_id       TEXT NOT NULL,
    player_name     TEXT,
    email           TEXT,
    status          TEXT NOT NULL CHECK (status IN ('unpaid','reported','paid','waived','refund_due','refunded')),
    amount_cents    INTEGER,
    currency        TEXT,
    method          TEXT,
    reference       TEXT,
    note            TEXT,
    updated_by      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_registrant_payments_reg
    ON registrant_payments (registration_id, player_id) WHERE registration_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_registrant_payments_tid
    ON registrant_payments (tournament_id, player_id) WHERE tournament_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS payment_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    payment_id  INTEGER NOT NULL,
    from_status TEXT,
    to_status   TEXT NOT NULL,
    actor       TEXT,
    at          TEXT NOT NULL,
    note        TEXT
);

CREATE INDEX IF NOT EXISTS idx_payment_events_payment
    ON payment_events (payment_id);

-- Tournament-level fee settings live outside the pickled tournament blob so
-- the in-memory state module stays untouched (see payments_store.py).
CREATE TABLE IF NOT EXISTS tournament_payment_settings (
    tournament_id   TEXT PRIMARY KEY,
    settings        TEXT NOT NULL,
    registration_id TEXT              -- lobby the tournament was converted from; outlives the lobby row
);
"""


def _normalized_synchronous_level(level: str) -> str:
    if level in _VALID_SYNCHRONOUS_LEVELS:
        return level
    return "NORMAL"


def _configure_connection(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
    conn.execute(f"PRAGMA synchronous = {_normalized_synchronous_level(SQLITE_SYNCHRONOUS)}")


def _utc_stamp(value: str | None) -> str:
    """An ISO UTC timestamp from a stored ``created_at`` (now when it is missing or unreadable)."""
    try:
        moment = datetime.fromisoformat(value or "")
    except ValueError:
        moment = datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _migrate_banners_to_announcements(conn: sqlite3.Connection) -> None:
    """Turn each tournament's old TV banner (``tv_settings.banner_text``) into a pinned announcement.

    The banner and the announcements both showed organizer Markdown at the top of the TV screen
    and the Player Hub event page, so the banner was folded into the announcements. Idempotent:
    the banner key is removed from ``tv_settings`` once it is moved.
    """
    rows = conn.execute(
        "SELECT id, tv_settings, announcements, created_at FROM tournaments WHERE tv_settings LIKE '%banner_text%'"
    ).fetchall()
    for tid, raw_settings, raw_items, created_at in rows:
        try:
            settings = json.loads(raw_settings)
        except (TypeError, ValueError):
            continue
        if not isinstance(settings, dict) or "banner_text" not in settings:
            continue
        text = str(settings.pop("banner_text") or "").strip()
        try:
            items = json.loads(raw_items) if raw_items else []
        except (TypeError, ValueError):
            items = []
        if not isinstance(items, list):
            items = []
        if text:
            stamp = _utc_stamp(created_at)
            items.insert(0, {"id": uuid.uuid4().hex[:12], "text": text, "created_at": stamp, "pinned": True})
        conn.execute(
            "UPDATE tournaments SET tv_settings = ?, announcements = ? WHERE id = ?",
            (json.dumps(settings), json.dumps(items) if items else None, tid),
        )


def init_db() -> None:
    """Create tables and enable WAL mode.

    Idempotent — safe to call on every startup.  Creates the data directory if
    it does not exist yet.
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH, timeout=SQLITE_TIMEOUT_SECS) as conn:
        _configure_connection(conn)
        conn.executescript(_DDL)
        # Migrate: add sport column if missing (existing DBs before multi-sport)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tournaments)").fetchall()}
        if "sport" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN sport TEXT NOT NULL DEFAULT 'padel'")
        if "assign_courts" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN assign_courts INTEGER NOT NULL DEFAULT 1")
        if "email_settings" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN email_settings TEXT")
        # Migrate: add contact column to player_secrets if missing
        ps_cols = {r[1] for r in conn.execute("PRAGMA table_info(player_secrets)").fetchall()}
        if ps_cols and "contact" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN contact TEXT NOT NULL DEFAULT ''")
        if ps_cols and "email" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN email TEXT NOT NULL DEFAULT ''")
        # Migrate: add registration columns if missing (existing DBs before lobby features)
        reg_cols = {r[1] for r in conn.execute("PRAGMA table_info(registrations)").fetchall()}
        if reg_cols:  # table exists
            for col in ("description", "message", "converted_to_tid", "alias"):
                if col not in reg_cols:
                    conn.execute(f"ALTER TABLE registrations ADD COLUMN {col} TEXT")
            if "listed" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN listed INTEGER NOT NULL DEFAULT 0")
            if "archived" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
            if "sport" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN sport TEXT NOT NULL DEFAULT 'padel'")
            if "auto_send_email" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN auto_send_email INTEGER NOT NULL DEFAULT 0")
            if "email_requirement" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN email_requirement TEXT NOT NULL DEFAULT 'optional'")
            if "email_settings" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN email_settings TEXT")
            if "participant_filter" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN participant_filter TEXT")
            if "admin_notes" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN admin_notes TEXT")
            if "payment_settings" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN payment_settings TEXT")
            if "partner_signup" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN partner_signup INTEGER NOT NULL DEFAULT 0")
            if "converted_to_tids" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN converted_to_tids TEXT NOT NULL DEFAULT '[]'")
                # Back-fill from the legacy single converted_to_tid column
                rows = conn.execute(
                    "SELECT id, converted_to_tid FROM registrations WHERE converted_to_tid IS NOT NULL"
                ).fetchall()
                for row in rows:
                    conn.execute(
                        "UPDATE registrations SET converted_to_tids = ? WHERE id = ?",
                        (json.dumps([row[1]]), row[0]),
                    )
            # Migrate level_type/level_label/level_required → questions JSON
            if "questions" not in reg_cols and "level_type" in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN questions TEXT")
                rows = conn.execute("SELECT id, level_type, level_label, level_required FROM registrations").fetchall()
                for row in rows:
                    rid, ltype, llabel, lreq = row
                    if ltype:
                        q = {
                            "key": "level",
                            "label": llabel or "Level",
                            "type": QuestionType.CHOICE if ltype == "category" else QuestionType.TEXT,
                            "required": bool(lreq),
                            "choices": [],
                        }
                        conn.execute(
                            "UPDATE registrations SET questions = ? WHERE id = ?",
                            (json.dumps([q]), rid),
                        )
            elif "questions" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN questions TEXT")
        # Migrate: create tournament_shares table if missing (existing DBs before sharing feature)
        share_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "tournament_shares" not in share_tables:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tournament_shares (
                    tournament_id TEXT NOT NULL,
                    username      TEXT NOT NULL,
                    PRIMARY KEY (tournament_id, username)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tournament_shares_tid ON tournament_shares (tournament_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tournament_shares_username ON tournament_shares (username)")
        # Migrate: create registration_shares table if missing
        if "registration_shares" not in share_tables:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS registration_shares (
                    registration_id TEXT NOT NULL,
                    username        TEXT NOT NULL,
                    PRIMARY KEY (registration_id, username)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_registration_shares_rid ON registration_shares (registration_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_registration_shares_username ON registration_shares (username)"
            )
        # Migrate registrants: level → answers JSON
        rnt_cols = {r[1] for r in conn.execute("PRAGMA table_info(registrants)").fetchall()}
        if rnt_cols:
            if "answers" not in rnt_cols and "level" in rnt_cols:
                conn.execute("ALTER TABLE registrants ADD COLUMN answers TEXT")
                rows = conn.execute("SELECT registration_id, player_id, level FROM registrants").fetchall()
                for row in rows:
                    reg_id, pid, level = row
                    if level:
                        conn.execute(
                            "UPDATE registrants SET answers = ? WHERE registration_id = ? AND player_id = ?",
                            (json.dumps({"level": level}), reg_id, pid),
                        )
            elif "answers" not in rnt_cols:
                conn.execute("ALTER TABLE registrants ADD COLUMN answers TEXT")
            if "email" not in rnt_cols:
                conn.execute("ALTER TABLE registrants ADD COLUMN email TEXT NOT NULL DEFAULT ''")
            if "profile_id" not in rnt_cols:
                conn.execute("ALTER TABLE registrants ADD COLUMN profile_id TEXT")
            for col in ("partner_id", "partner_name", "partner_status"):
                if col not in rnt_cols:
                    conn.execute(f"ALTER TABLE registrants ADD COLUMN {col} TEXT")
        # Migrate: add contact column to player_profiles if missing
        pp_cols = {r[1] for r in conn.execute("PRAGMA table_info(player_profiles)").fetchall()}
        if pp_cols and "contact" not in pp_cols:
            conn.execute("ALTER TABLE player_profiles ADD COLUMN contact TEXT NOT NULL DEFAULT ''")
        if pp_cols and "email_verified_at" not in pp_cols:
            conn.execute("ALTER TABLE player_profiles ADD COLUMN email_verified_at TEXT")
        # Migrate: add profile_id to player_secrets if missing
        if ps_cols and "profile_id" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN profile_id TEXT")
        # The rating scope CTE and the player card look participations up by profile.
        if ps_cols:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ps_profile ON player_secrets (profile_id)")
        # Migrate: keep finished secrets for 360 days so players can still claim them;
        # stats columns store the result snapshot so backfill works even after restart.
        if ps_cols and "finished_at" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN finished_at TEXT")
        if ps_cols and "tournament_name" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN tournament_name TEXT NOT NULL DEFAULT ''")
        if ps_cols and "finished_sport" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN finished_sport TEXT NOT NULL DEFAULT 'padel'")
        if ps_cols and "finished_stats" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN finished_stats TEXT")
        if ps_cols and "finished_top_partners" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN finished_top_partners TEXT")
        if ps_cols and "finished_top_rivals" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN finished_top_rivals TEXT")
        if ps_cols and "finished_all_partners" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN finished_all_partners TEXT")
        if ps_cols and "finished_all_rivals" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN finished_all_rivals TEXT")
        # Migrate: add stats columns to player_history if missing
        ph_cols = {r[1] for r in conn.execute("PRAGMA table_info(player_history)").fetchall()}
        if ph_cols:
            for col, ddl in [
                ("entity_name", "ALTER TABLE player_history ADD COLUMN entity_name TEXT NOT NULL DEFAULT ''"),
                ("rank", "ALTER TABLE player_history ADD COLUMN rank INTEGER"),
                ("total_players", "ALTER TABLE player_history ADD COLUMN total_players INTEGER"),
                ("wins", "ALTER TABLE player_history ADD COLUMN wins INTEGER NOT NULL DEFAULT 0"),
                ("losses", "ALTER TABLE player_history ADD COLUMN losses INTEGER NOT NULL DEFAULT 0"),
                ("draws", "ALTER TABLE player_history ADD COLUMN draws INTEGER NOT NULL DEFAULT 0"),
                ("points_for", "ALTER TABLE player_history ADD COLUMN points_for INTEGER NOT NULL DEFAULT 0"),
                ("points_against", "ALTER TABLE player_history ADD COLUMN points_against INTEGER NOT NULL DEFAULT 0"),
                ("sport", "ALTER TABLE player_history ADD COLUMN sport TEXT NOT NULL DEFAULT 'padel'"),
                ("top_partners", "ALTER TABLE player_history ADD COLUMN top_partners TEXT"),
                ("top_rivals", "ALTER TABLE player_history ADD COLUMN top_rivals TEXT"),
                ("all_partners", "ALTER TABLE player_history ADD COLUMN all_partners TEXT"),
                ("all_rivals", "ALTER TABLE player_history ADD COLUMN all_rivals TEXT"),
                ("elo_before", "ALTER TABLE player_history ADD COLUMN elo_before REAL"),
                ("elo_after", "ALTER TABLE player_history ADD COLUMN elo_after REAL"),
                # Denormalized from the tournament at snapshot time: once the
                # tournament row is gone (purged/deleted), this is the only
                # way to scope-check an unlinked participant's history against
                # a club/community for find-by-name discovery.
                ("club_id", "ALTER TABLE player_history ADD COLUMN club_id TEXT"),
                ("community_id", "ALTER TABLE player_history ADD COLUMN community_id TEXT NOT NULL DEFAULT 'open'"),
                ("playoff_stage", "ALTER TABLE player_history ADD COLUMN playoff_stage TEXT"),
                ("playoff_stage_rank", "ALTER TABLE player_history ADD COLUMN playoff_stage_rank INTEGER"),
            ]:
                if col not in ph_cols:
                    conn.execute(ddl)
            # Scope indexes for find-by-name discovery (created here, not in
            # _DDL, because club_id/community_id may be migration-added on
            # old DBs and executescript(_DDL) runs before the ALTERs above).
            conn.execute("CREATE INDEX IF NOT EXISTS idx_player_history_club ON player_history (club_id)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_player_history_community ON player_history (community_id, entity_type)"
            )
        # Migrate: add ELO columns to player_profiles if missing
        if pp_cols:
            for col, ddl in [
                ("elo_padel", "ALTER TABLE player_profiles ADD COLUMN elo_padel REAL NOT NULL DEFAULT 1000"),
                ("elo_tennis", "ALTER TABLE player_profiles ADD COLUMN elo_tennis REAL NOT NULL DEFAULT 1000"),
                (
                    "elo_padel_matches",
                    "ALTER TABLE player_profiles ADD COLUMN elo_padel_matches INTEGER NOT NULL DEFAULT 0",
                ),
                (
                    "elo_tennis_matches",
                    "ALTER TABLE player_profiles ADD COLUMN elo_tennis_matches INTEGER NOT NULL DEFAULT 0",
                ),
                ("k_factor_override", "ALTER TABLE player_profiles ADD COLUMN k_factor_override INTEGER"),
            ]:
                if col not in pp_cols:
                    conn.execute(ddl)
        # Migrate: add lang column to registrants, player_secrets, player_profiles
        if rnt_cols and "lang" not in rnt_cols:
            conn.execute("ALTER TABLE registrants ADD COLUMN lang TEXT NOT NULL DEFAULT 'en'")
        if ps_cols and "lang" not in ps_cols:
            conn.execute("ALTER TABLE player_secrets ADD COLUMN lang TEXT NOT NULL DEFAULT 'en'")
        if pp_cols and "lang" not in pp_cols:
            conn.execute("ALTER TABLE player_profiles ADD COLUMN lang TEXT NOT NULL DEFAULT 'en'")
        # Migrate: seed the default 'open' community and add community_id to tournaments
        existing_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "communities" in existing_tables:
            open_row = conn.execute("SELECT 1 FROM communities WHERE id = 'open'").fetchone()
            if open_row is None:
                conn.execute(
                    "INSERT INTO communities (id, name, created_by, created_at) VALUES (?, ?, NULL, datetime('now'))",
                    ("open", "Open"),
                )
        if "community_id" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN community_id TEXT NOT NULL DEFAULT 'open'")
        # Ensure index exists (safe to run always; handled here because CREATE INDEX in _DDL
        # would fail on old DBs where the column was added via migration rather than DDL)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tournaments_community ON tournaments (community_id)")
        # Migrate: add community_id to registrations if missing
        reg_cols = {r[1] for r in conn.execute("PRAGMA table_info(registrations)").fetchall()}
        if reg_cols and "community_id" not in reg_cols:
            conn.execute("ALTER TABLE registrations ADD COLUMN community_id TEXT NOT NULL DEFAULT 'open'")
        # Migrate: add default_community_id to users if missing
        user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if user_cols and "default_community_id" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN default_community_id TEXT NOT NULL DEFAULT 'open'")
        # Migrate: seed profile_community_elo from flat player_profiles ELO columns
        if "profile_community_elo" in existing_tables and pp_cols:
            pce_count = conn.execute("SELECT COUNT(*) FROM profile_community_elo").fetchone()[0]
            if pce_count == 0:
                conn.execute(
                    "INSERT OR IGNORE INTO profile_community_elo (profile_id, community_id, sport, elo, matches)"
                    " SELECT id, 'open', 'padel', elo_padel, elo_padel_matches"
                    " FROM player_profiles WHERE elo_padel_matches > 0"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO profile_community_elo (profile_id, community_id, sport, elo, matches)"
                    " SELECT id, 'open', 'tennis', elo_tennis, elo_tennis_matches"
                    " FROM player_profiles WHERE elo_tennis_matches > 0"
                )
        # Migrate: add created_at and season_id to tournaments if missing
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tournaments)").fetchall()}
        if "created_at" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE tournaments SET created_at = datetime('now') WHERE created_at = ''")
        if "season_id" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN season_id TEXT")
        # Migrate: add club_id to tournaments (denormalized from seasons.club_id so a
        # tournament can belong to a club without being attached to a specific season).
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tournaments)").fetchall()}
        if "club_id" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN club_id TEXT REFERENCES clubs(id) ON DELETE SET NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tournaments_club ON tournaments (club_id)")
        # Migrate: private organizer notepad on tournaments. Written only by the
        # notes routes, never by the save_tournament upsert.
        if "admin_notes" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN admin_notes TEXT")
        # Migrate: round countdown (JSON). Written only by the timer routes, never
        # by the save_tournament upsert.
        if "round_timer" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN round_timer TEXT")
        # Migrate: organizer announcements (JSON list), written by the save_tournament upsert.
        if "announcements" not in cols:
            conn.execute("ALTER TABLE tournaments ADD COLUMN announcements TEXT")
        _migrate_banners_to_announcements(conn)
        # Migrate: date, time and place of tournaments and lobbies, and the lobby player limit.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tournaments)").fetchall()}
        for col in ("starts_at", "ends_at", "timezone", "location"):
            if col not in cols:
                conn.execute(f"ALTER TABLE tournaments ADD COLUMN {col} TEXT")
        reg_cols = {r[1] for r in conn.execute("PRAGMA table_info(registrations)").fetchall()}
        if reg_cols:
            for col in ("starts_at", "ends_at", "timezone", "location"):
                if col not in reg_cols:
                    conn.execute(f"ALTER TABLE registrations ADD COLUMN {col} TEXT")
            if "max_players" not in reg_cols:
                conn.execute("ALTER TABLE registrations ADD COLUMN max_players INTEGER")
        # Migrate: add season_id to registrations if missing
        reg_cols = {r[1] for r in conn.execute("PRAGMA table_info(registrations)").fetchall()}
        if reg_cols and "season_id" not in reg_cols:
            conn.execute("ALTER TABLE registrations ADD COLUMN season_id TEXT")
        # Migrate: add club_id to registrations (same rationale as tournaments).
        reg_cols = {r[1] for r in conn.execute("PRAGMA table_info(registrations)").fetchall()}
        if reg_cols and "club_id" not in reg_cols:
            conn.execute("ALTER TABLE registrations ADD COLUMN club_id TEXT REFERENCES clubs(id) ON DELETE SET NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_registrations_club ON registrations (club_id)")
        # Backfill: derive club_id from season_id where it is set but club_id is not.
        # Safe to re-run; only updates rows that need it.
        conn.execute(
            """
            UPDATE tournaments
               SET club_id = (
                   SELECT s.club_id FROM seasons s WHERE s.id = tournaments.season_id
               )
             WHERE club_id IS NULL AND season_id IS NOT NULL
            """
        )
        conn.execute(
            """
            UPDATE registrations
               SET club_id = (
                   SELECT s.club_id FROM seasons s WHERE s.id = registrations.season_id
               )
             WHERE club_id IS NULL AND season_id IS NOT NULL
            """
        )
        # Migrate: add tier_id to profile_community_elo if missing
        pce_cols = {r[1] for r in conn.execute("PRAGMA table_info(profile_community_elo)").fetchall()}
        if pce_cols and "tier_id" not in pce_cols:
            conn.execute("ALTER TABLE profile_community_elo ADD COLUMN tier_id TEXT")
        # Migrate: add frozen_standings + archived_at to seasons (snapshot on archive)
        season_cols = {r[1] for r in conn.execute("PRAGMA table_info(seasons)").fetchall()}
        if season_cols and "frozen_standings" not in season_cols:
            conn.execute("ALTER TABLE seasons ADD COLUMN frozen_standings TEXT")
        if season_cols and "archived_at" not in season_cols:
            conn.execute("ALTER TABLE seasons ADD COLUMN archived_at TEXT")
        # Migrate: add sport + base_elo to club_tiers (replaces base_elo_padel/base_elo_tennis)
        ct_cols = {r[1] for r in conn.execute("PRAGMA table_info(club_tiers)").fetchall()}
        if ct_cols and "sport" not in ct_cols:
            conn.execute("ALTER TABLE club_tiers ADD COLUMN sport TEXT NOT NULL DEFAULT 'padel'")
        if ct_cols and "base_elo" not in ct_cols:
            # Seed from base_elo_padel if it existed, otherwise default 1000
            if "base_elo_padel" in ct_cols:
                conn.execute("ALTER TABLE club_tiers ADD COLUMN base_elo REAL NOT NULL DEFAULT 1000")
                conn.execute("UPDATE club_tiers SET base_elo = base_elo_padel")
            else:
                conn.execute("ALTER TABLE club_tiers ADD COLUMN base_elo REAL NOT NULL DEFAULT 1000")
        # Migrate: add email_settings column to clubs if missing
        club_cols = {r[1] for r in conn.execute("PRAGMA table_info(clubs)").fetchall()}
        if club_cols and "email_settings" not in club_cols:
            conn.execute("ALTER TABLE clubs ADD COLUMN email_settings TEXT")
        # Migrate: add slug column to clubs if missing (subdomain routing)
        if club_cols and "slug" not in club_cols:
            conn.execute("ALTER TABLE clubs ADD COLUMN slug TEXT")
        # Migrate: add landing-page customisation columns to clubs
        if club_cols and "description" not in club_cols:
            conn.execute("ALTER TABLE clubs ADD COLUMN description TEXT")
        if club_cols and "pinned_tournament_ids" not in club_cols:
            conn.execute("ALTER TABLE clubs ADD COLUMN pinned_tournament_ids TEXT")
        # Always ensure the unique index on slug exists (works for fresh and migrated DBs)
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_clubs_slug ON clubs (slug) WHERE slug IS NOT NULL")
        # Migrate: add is_ghost column to player_profiles if missing
        pp_cols2 = {r[1] for r in conn.execute("PRAGMA table_info(player_profiles)").fetchall()}
        if pp_cols2 and "is_ghost" not in pp_cols2:
            conn.execute("ALTER TABLE player_profiles ADD COLUMN is_ghost INTEGER NOT NULL DEFAULT 0")
        # Migrate: deleted_at marks the anonymous stand-in of a deleted profile (see profile_erasure).
        if pp_cols2 and "deleted_at" not in pp_cols2:
            conn.execute("ALTER TABLE player_profiles ADD COLUMN deleted_at TEXT")
        # Migrate: create club_shares table if missing
        all_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "club_shares" not in all_tables:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS club_shares (
                    club_id  TEXT NOT NULL REFERENCES clubs(id) ON DELETE CASCADE,
                    username TEXT NOT NULL,
                    PRIMARY KEY (club_id, username)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_club_shares_club ON club_shares (club_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_club_shares_username ON club_shares (username)")
        # Migrate: rebuild clubs table to remove UNIQUE constraint on community_id (multi-club support)
        club_indexes = conn.execute("PRAGMA index_list('clubs')").fetchall()
        has_unique_community_id = any(
            bool(idx[2])  # column 2 = unique flag
            and any(
                info[2] == "community_id"  # column 2 = column name
                for info in conn.execute(f"PRAGMA index_info('{idx[1]}')").fetchall()
            )
            for idx in club_indexes
        )
        if has_unique_community_id:
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute("DROP TABLE IF EXISTS clubs_migration_new")
            conn.execute(
                """
                CREATE TABLE clubs_migration_new (
                    id             TEXT PRIMARY KEY,
                    community_id   TEXT NOT NULL REFERENCES communities(id),
                    name           TEXT NOT NULL,
                    logo_path      TEXT,
                    email_settings TEXT,
                    slug           TEXT UNIQUE,
                    created_by     TEXT NOT NULL,
                    created_at     TEXT NOT NULL
                )
                """
            )
            # Existing rows may or may not have a slug column depending on which
            # migration ran first; copy it when present.
            existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(clubs)").fetchall()}
            if "slug" in existing_cols:
                conn.execute(
                    """
                    INSERT INTO clubs_migration_new
                    SELECT id, community_id, name, logo_path, email_settings, slug, created_by,
                           COALESCE(created_at, datetime('now')) AS created_at
                    FROM clubs
                    """
                )
            else:
                conn.execute(
                    """
                    INSERT INTO clubs_migration_new (
                        id, community_id, name, logo_path, email_settings, created_by, created_at
                    )
                    SELECT id, community_id, name, logo_path, email_settings, created_by,
                           COALESCE(created_at, datetime('now')) AS created_at
                    FROM clubs
                    """
                )
            conn.execute("DROP TABLE clubs")
            conn.execute("ALTER TABLE clubs_migration_new RENAME TO clubs")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_clubs_community_id ON clubs (community_id)")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_clubs_slug ON clubs (slug) WHERE slug IS NOT NULL")
            conn.execute("PRAGMA foreign_keys = ON")
        # Migrate: create profile_club_elo table if missing
        all_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "profile_club_elo" not in all_tables:
            conn.execute(
                """
                CREATE TABLE profile_club_elo (
                    profile_id  TEXT    NOT NULL,
                    club_id     TEXT    NOT NULL REFERENCES clubs(id) ON DELETE CASCADE,
                    sport       TEXT    NOT NULL DEFAULT 'padel',
                    elo         REAL    NOT NULL DEFAULT 1000,
                    matches     INTEGER NOT NULL DEFAULT 0,
                    tier_id     TEXT,
                    hidden      INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (profile_id, club_id, sport)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_profile_club_elo_club ON profile_club_elo (club_id, sport)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_profile_club_elo_profile ON profile_club_elo (profile_id, sport)"
            )

        # Migrate: remember the source lobby of converted tournaments on the tournament side, so the
        # shared lobby payment row is still found after the lobby (and its converted_to_tids) is deleted.
        pay_set_cols = {r[1] for r in conn.execute("PRAGMA table_info(tournament_payment_settings)").fetchall()}
        if "registration_id" not in pay_set_cols:
            conn.execute("ALTER TABLE tournament_payment_settings ADD COLUMN registration_id TEXT")
            for reg_id, tids_raw in conn.execute(
                "SELECT id, converted_to_tids FROM registrations WHERE converted_to_tids != '[]'"
            ).fetchall():
                try:
                    converted = json.loads(tids_raw)
                except (json.JSONDecodeError, ValueError):
                    continue
                for converted_tid in converted:
                    conn.execute(
                        """INSERT INTO tournament_payment_settings (tournament_id, settings, registration_id)
                           VALUES (?, '{}', ?)
                           ON CONFLICT(tournament_id) DO UPDATE SET
                               registration_id = COALESCE(registration_id, excluded.registration_id)""",
                        (converted_tid, reg_id),
                    )

        # Migrate: the organizer's "cleared up to" marker for lobby answer changes
        seen_cols = {r[1] for r in conn.execute("PRAGMA table_info(registration_answer_seen)").fetchall()}
        if "cleared_id" not in seen_cols:
            conn.execute("ALTER TABLE registration_answer_seen ADD COLUMN cleared_id INTEGER NOT NULL DEFAULT 0")

        # Migrate: add hidden column to profile_club_elo if missing
        club_elo_cols = {r[1] for r in conn.execute("PRAGMA table_info(profile_club_elo)").fetchall()}
        if "hidden" not in club_elo_cols:
            conn.execute("ALTER TABLE profile_club_elo ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")

        # Migrate: add manual adjustment tracking columns to player_elo_log if missing
        elo_log_cols = {r[1] for r in conn.execute("PRAGMA table_info(player_elo_log)").fetchall()}
        if "is_manual" not in elo_log_cols:
            conn.execute("ALTER TABLE player_elo_log ADD COLUMN is_manual INTEGER NOT NULL DEFAULT 0")
        if "adjustment_reason" not in elo_log_cols:
            conn.execute("ALTER TABLE player_elo_log ADD COLUMN adjustment_reason TEXT")
        if "adjusted_by" not in elo_log_cols:
            conn.execute("ALTER TABLE player_elo_log ADD COLUMN adjusted_by TEXT")
        # Per-club rating chain (see api/club_elo.py); NULL outside club tournaments.
        if "club_elo_before" not in elo_log_cols:
            conn.execute("ALTER TABLE player_elo_log ADD COLUMN club_elo_before REAL")
        if "club_elo_after" not in elo_log_cols:
            conn.execute("ALTER TABLE player_elo_log ADD COLUMN club_elo_after REAL")
        if "club_matches_after" not in elo_log_cols:
            conn.execute("ALTER TABLE player_elo_log ADD COLUMN club_matches_after INTEGER")
        if "club_identity" not in elo_log_cols:
            conn.execute("ALTER TABLE player_elo_log ADD COLUMN club_identity TEXT")
        # Owner of a manual club rating row.  A manual rating belongs to the profile, not to
        # whichever tournament participation it was keyed on, so unlinking, relinking or merging
        # participations never moves it.  NULL on match rows.
        if "profile_id" not in elo_log_cols:
            conn.execute("ALTER TABLE player_elo_log ADD COLUMN profile_id TEXT")
        # Backfill manual rows written before the column existed (idempotent): the profile
        # whose id or linked tournament player id the row was keyed on.
        conn.execute(
            """
            UPDATE player_elo_log SET profile_id = COALESCE(
                (SELECT pp.id FROM player_profiles pp WHERE pp.id = player_elo_log.player_id),
                (SELECT ps.profile_id FROM player_secrets ps
                  WHERE ps.player_id = player_elo_log.player_id AND ps.profile_id IS NOT NULL LIMIT 1),
                (SELECT ph.profile_id FROM player_history ph
                  WHERE ph.player_id = player_elo_log.player_id AND ph.entity_type = 'tournament'
                    AND ph.profile_id IS NOT NULL LIMIT 1)
            )
            WHERE is_manual = 1 AND profile_id IS NULL
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_player_elo_log_manual_profile"
            " ON player_elo_log (profile_id, sport) WHERE is_manual = 1"
        )
        # A player's latest club row, read when rating each new club match.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_player_elo_log_club_identity"
            " ON player_elo_log (club_identity, sport, updated_at DESC)"
        )

        if "profile_club_elo" not in all_tables:
            # Backfill existing club data: copy community ELO into club-local ELO for each existing club
            conn.execute(
                """
                INSERT OR IGNORE INTO profile_club_elo (profile_id, club_id, sport, elo, matches, tier_id)
                SELECT pce.profile_id, cl.id, pce.sport, pce.elo, pce.matches, pce.tier_id
                FROM profile_community_elo pce
                JOIN clubs cl ON cl.community_id = pce.community_id
                """
            )

        # Migrate: player_history used to require profile_id and key on it —
        # meaning unlinked participants never got a durable snapshot and were
        # lost once player_secrets purged them 360 days after finish (or their
        # tournament was deleted). Rebuild with profile_id nullable and the PK
        # switched to player_id (stable and unique per participation, unlike
        # profile_id which starts NULL and may later be set by a claim/link).
        ph_cols = conn.execute("PRAGMA table_info(player_history)").fetchall()
        if ph_cols and any(c[1] == "profile_id" and c[3] == 1 for c in ph_cols):
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute("DROP TABLE IF EXISTS player_history_migration_new")
            conn.execute(
                """
                CREATE TABLE player_history_migration_new (
                    profile_id      TEXT,
                    entity_type     TEXT NOT NULL,
                    entity_id       TEXT NOT NULL,
                    entity_name     TEXT NOT NULL DEFAULT '',
                    player_id       TEXT NOT NULL,
                    player_name     TEXT NOT NULL DEFAULT '',
                    finished_at     TEXT NOT NULL,
                    rank            INTEGER,
                    total_players   INTEGER,
                    wins            INTEGER NOT NULL DEFAULT 0,
                    losses          INTEGER NOT NULL DEFAULT 0,
                    draws           INTEGER NOT NULL DEFAULT 0,
                    points_for      INTEGER NOT NULL DEFAULT 0,
                    points_against  INTEGER NOT NULL DEFAULT 0,
                    sport           TEXT    NOT NULL DEFAULT 'padel',
                    top_partners    TEXT,
                    top_rivals      TEXT,
                    all_partners    TEXT,
                    all_rivals      TEXT,
                    elo_before      REAL,
                    elo_after       REAL,
                    club_id         TEXT,
                    community_id    TEXT NOT NULL DEFAULT 'open',
                    playoff_stage      TEXT,
                    playoff_stage_rank INTEGER,
                    PRIMARY KEY (player_id, entity_type, entity_id)
                )
                """
            )
            # The ALTER-loop above already guarantees every one of these
            # columns exists on the pre-rebuild table, regardless of how old
            # it is — carry them all over, or a restart would silently wipe
            # elo_before/elo_after/club_id/community_id/playoff_* back to NULL/default.
            conn.execute(
                """
                INSERT INTO player_history_migration_new
                SELECT profile_id, entity_type, entity_id, entity_name, player_id, player_name,
                       finished_at, rank, total_players, wins, losses, draws, points_for, points_against,
                       sport, top_partners, top_rivals, all_partners, all_rivals,
                       elo_before, elo_after, club_id, community_id, playoff_stage, playoff_stage_rank
                FROM player_history
                """
            )
            conn.execute("DROP TABLE player_history")
            conn.execute("ALTER TABLE player_history_migration_new RENAME TO player_history")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_player_history_profile ON player_history (profile_id)")
            conn.execute("PRAGMA foreign_keys = ON")


# ── Co-editor / sharing helpers ─────────────────────────────────────────────

# In-memory caches — populated on first access, invalidated on writes.
# Eliminates a SQLite round-trip on every _require_editor_access() call.
_co_editor_cache: dict[str, list[str]] = {}
_reg_co_editor_cache: dict[str, list[str]] = {}


def clear_co_editor_caches() -> None:
    """Forget every cached co-editor list (tournaments, lobbies, clubs)."""
    _co_editor_cache.clear()
    _reg_co_editor_cache.clear()
    _club_co_editor_cache.clear()


def get_co_editors(tournament_id: str) -> list[str]:
    """Return a list of usernames that have co-editor access to *tournament_id*.

    Results are cached in memory; the cache is invalidated by
    ``add_co_editor`` / ``remove_co_editor``.
    """
    cached = _co_editor_cache.get(tournament_id)
    if cached is not None:
        return cached
    with get_db() as conn:
        rows = conn.execute(
            "SELECT username FROM tournament_shares WHERE tournament_id = ? ORDER BY username",
            (tournament_id,),
        ).fetchall()
    result = [row["username"] for row in rows]
    _co_editor_cache[tournament_id] = result
    return result


def invalidate_co_editor_cache(tournament_id: str) -> None:
    """Drop the cached co-editor list for *tournament_id*."""
    _co_editor_cache.pop(tournament_id, None)


def get_shared_tournament_ids(username: str) -> list[str]:
    """Return tournament IDs where *username* has been granted co-editor access."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT tournament_id FROM tournament_shares WHERE username = ?",
            (username,),
        ).fetchall()
    return [row["tournament_id"] for row in rows]


def add_co_editor(tournament_id: str, username: str) -> None:
    """Grant *username* co-editor access to *tournament_id* (idempotent).

    Invalidates the in-memory cache for this tournament.
    """
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tournament_shares (tournament_id, username) VALUES (?, ?)",
            (tournament_id, username),
        )
    invalidate_co_editor_cache(tournament_id)


def remove_co_editor(tournament_id: str, username: str) -> None:
    """Revoke co-editor access for *username* on *tournament_id*.

    Invalidates the in-memory cache for this tournament.
    """
    with get_db() as conn:
        conn.execute(
            "DELETE FROM tournament_shares WHERE tournament_id = ? AND username = ?",
            (tournament_id, username),
        )
    invalidate_co_editor_cache(tournament_id)


# ── Registration co-editor / sharing helpers ─────────────────────────────────


def get_registration_co_editors(registration_id: str) -> list[str]:
    """Return a list of usernames that have co-editor access to *registration_id*.

    Results are cached in memory; the cache is invalidated by
    ``add_registration_co_editor`` / ``remove_registration_co_editor``.
    """
    cached = _reg_co_editor_cache.get(registration_id)
    if cached is not None:
        return cached
    with get_db() as conn:
        rows = conn.execute(
            "SELECT username FROM registration_shares WHERE registration_id = ? ORDER BY username",
            (registration_id,),
        ).fetchall()
    result = [row["username"] for row in rows]
    _reg_co_editor_cache[registration_id] = result
    return result


def invalidate_reg_co_editor_cache(registration_id: str) -> None:
    """Drop the cached co-editor list for *registration_id*."""
    _reg_co_editor_cache.pop(registration_id, None)


def get_shared_registration_ids(username: str) -> list[str]:
    """Return registration IDs where *username* has been granted co-editor access."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT registration_id FROM registration_shares WHERE username = ?",
            (username,),
        ).fetchall()
    return [row["registration_id"] for row in rows]


def add_registration_co_editor(registration_id: str, username: str) -> None:
    """Grant *username* co-editor access to *registration_id* (idempotent).

    Invalidates the in-memory cache for this registration.
    """
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO registration_shares (registration_id, username) VALUES (?, ?)",
            (registration_id, username),
        )
    invalidate_reg_co_editor_cache(registration_id)


def remove_registration_co_editor(registration_id: str, username: str) -> None:
    """Revoke co-editor access for *username* on *registration_id*.

    Invalidates the in-memory cache for this registration.
    """
    with get_db() as conn:
        conn.execute(
            "DELETE FROM registration_shares WHERE registration_id = ? AND username = ?",
            (registration_id, username),
        )
    invalidate_reg_co_editor_cache(registration_id)


# ── Club co-editor / sharing helpers ─────────────────────────────────────────

_club_co_editor_cache: dict[str, list[str]] = {}


def get_club_co_editors(club_id: str) -> list[str]:
    """Return a list of usernames that have co-editor access to *club_id*.

    Results are cached in memory; the cache is invalidated by
    ``add_club_co_editor`` / ``remove_club_co_editor``.
    """
    cached = _club_co_editor_cache.get(club_id)
    if cached is not None:
        return cached
    with get_db() as conn:
        rows = conn.execute(
            "SELECT username FROM club_shares WHERE club_id = ? ORDER BY username",
            (club_id,),
        ).fetchall()
    result = [row["username"] for row in rows]
    _club_co_editor_cache[club_id] = result
    return result


def invalidate_club_co_editor_cache(club_id: str) -> None:
    """Drop the cached co-editor list for *club_id*."""
    _club_co_editor_cache.pop(club_id, None)


def get_shared_club_ids(username: str) -> list[str]:
    """Return club IDs where *username* has been granted co-editor access."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT club_id FROM club_shares WHERE username = ?",
            (username,),
        ).fetchall()
    return [row["club_id"] for row in rows]


def add_club_co_editor(club_id: str, username: str) -> None:
    """Grant *username* co-editor access to *club_id* (idempotent).

    Invalidates the in-memory cache for this club.
    """
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO club_shares (club_id, username) VALUES (?, ?)",
            (club_id, username),
        )
    invalidate_club_co_editor_cache(club_id)


def remove_club_co_editor(club_id: str, username: str) -> None:
    """Revoke co-editor access for *username* on *club_id*.

    Invalidates the in-memory cache for this club.
    """
    with get_db() as conn:
        conn.execute(
            "DELETE FROM club_shares WHERE club_id = ? AND username = ?",
            (club_id, username),
        )
    invalidate_club_co_editor_cache(club_id)


@contextmanager
def get_db() -> Generator[sqlite3.Connection, None, None]:
    """Yield an open SQLite connection; commit on success, rollback on error.

    Connections are cached in a thread-local so PRAGMAs (WAL, foreign_keys,
    busy_timeout, synchronous) are only run once per thread instead of on
    every call.  The cached connection is automatically invalidated when
    ``DB_PATH`` changes (e.g. between tests) or after a connection error.

    Usage::

        with get_db() as conn:
            conn.execute("INSERT INTO …", (…,))
    """
    conn = _get_thread_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ── Thread-local connection pool ─────────────────────────────────────────────

_thread_local = threading.local()


def _get_thread_connection() -> sqlite3.Connection:
    """Return the thread-local SQLite connection, creating it if needed."""
    db_path = str(DB_PATH)
    conn: sqlite3.Connection | None = getattr(_thread_local, "conn", None)
    cached_path: str | None = getattr(_thread_local, "conn_path", None)
    if conn is not None and cached_path == db_path:
        return conn
    # Close stale connection if DB_PATH changed (e.g. between tests).
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    conn = sqlite3.connect(db_path, timeout=SQLITE_TIMEOUT_SECS)
    conn.row_factory = sqlite3.Row
    _configure_connection(conn)
    _thread_local.conn = conn
    _thread_local.conn_path = db_path
    return conn


def close_thread_db() -> None:
    """Close and discard the thread-local connection (if any).

    Call this during test teardown or when shutting down a thread pool to
    avoid leaked file handles.
    """
    conn: sqlite3.Connection | None = getattr(_thread_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    _thread_local.conn = None
    _thread_local.conn_path = None
