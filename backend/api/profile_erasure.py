"""A player deletes their own Player Hub profile. Irreversible.

The person is replaced by an anonymous stand-in: a new profile row (``deleted_<hex>``,
``is_ghost = 1``, ``deleted_at`` set, name ``Anon XXXX``) takes over the participations and the
ratings, so matches, standings and the ratings of others do not change. Everything that says who
the person was is removed or replaced. The old id -> new id pair is never stored or logged.

Phases, in this order: 0 checks, 1 tournament objects (memory + pickle; idempotent, so a failure
here leaves a profile that can be deleted again), 2 the database in one transaction, 3 caches and
messages.

**A new place that stores a player name, email or code must be handled here.**
``tests/test_profile_erasure.py`` scans every table and pickle for what is left.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import secrets
import sqlite3
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel

from ..email import render_profile_deleted_email, send_email_background
from ..models import GPPhase, Match, Player
from ..tournaments.player_secrets import generate_passphrase, generate_token
from . import backup, state
from .db import get_db
from .elo_recalc import flush_elo_recalculation
from .helpers import _schema_cache
from .leaderboard_cache import invalidate_leaderboard_cache, invalidate_mini_card_cache
from .organizer_alerts import notify_signup_cancelled
from .payments_store import _apply_removal, _excluded_tournament_ids, get_registration_payment_settings
from .partner_store import PartnerNotice, release_player
from .player_merge import profile_tournament_ids
from .player_secret_store import _clear_all_secrets_caches
from .sse import notify_global, notify_tournament

logger = logging.getLogger(__name__)

# A running event without any activity for this long does not block a deletion for ever.
ABANDONED_DAYS = 60
_ANON_ALPHABET = state._TOURNAMENT_ID_ALPHABET.upper()
_PARTNER_COLUMNS = ("top_partners", "top_rivals", "all_partners", "all_rivals")
_TEAM_JOIN = " & "

_erase_lock = asyncio.Lock()

EventKind = Literal["tournament", "registration"]


class DeletionEvent(BaseModel):
    entity_type: EventKind
    entity_id: str
    name: str


class DeletionPayment(BaseModel):
    name: str
    amount_cents: int
    currency: str
    status: str


class DeletionPreview(BaseModel):
    """What a deletion would do, and what stands in its way."""

    blocking: list[DeletionEvent]
    sign_ups: list[DeletionEvent]
    open_payments: list[DeletionPayment]
    finished_events: int
    backup_days: int


@dataclass
class _Footprint:
    """Every place in events that belongs to one profile."""

    # tournament id -> the player ids of the person
    events: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    # tournament id -> ids of fixed teams without a roster whose entry names the person
    teams: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    # (tournament id, player or team id) -> the names stored for that entry
    names: dict[tuple[str, str], set[str]] = field(default_factory=lambda: defaultdict(set))
    registrants: list[dict[str, Any]] = field(default_factory=list)
    lobbies: dict[str, dict[str, Any]] = field(default_factory=dict)
    # (lobby id, player id) of the sign-ups that the deletion cancels
    cancel: set[tuple[str, str]] = field(default_factory=set)

    def person_ids(self) -> set[str]:
        ids = {r["player_id"] for r in self.registrants}
        return ids.union(*self.events.values()) if self.events else ids

    def tids(self) -> list[str]:
        return sorted({*self.events, *self.teams})


@dataclass(frozen=True)
class _Person:
    name: str
    email: str
    lang: str
    verified: bool


@dataclass
class _Outcome:
    # (lobby id, name) of each cancelled sign-up
    cancelled: list[tuple[str, str]]
    # (lobby id, messages) for partners whose pair ended with a cancelled sign-up
    partner_notices: list[tuple[str, list[PartnerNotice]]]
    tids: list[str]


# ────────────────────────────────────────────────────────────────────────────
# Tombstones
# ────────────────────────────────────────────────────────────────────────────


def is_deleted_profile(conn: sqlite3.Connection, profile_id: str) -> bool:
    row = conn.execute("SELECT deleted_at FROM player_profiles WHERE id = ?", (profile_id,)).fetchone()
    return row is not None and row["deleted_at"] is not None


def is_deleted_name(conn: sqlite3.Connection, name: str) -> bool:
    """Whether *name*, or a member of a team entry of that name, is the stand-in of a deleted profile."""
    parts = name.split(_TEAM_JOIN)
    marks = ",".join("?" * len(parts))
    return (
        conn.execute(
            f"SELECT 1 FROM player_profiles WHERE deleted_at IS NOT NULL AND name IN ({marks})",  # noqa: S608
            parts,
        ).fetchone()
        is not None
    )


def drop_deleted[T](matches: list[T]) -> list[T]:
    """Leave out the participations of deleted profiles, so that nobody can claim them."""
    with get_db() as conn:
        return [
            m
            for m in matches
            if not (m.ghost_profile_id and is_deleted_profile(conn, m.ghost_profile_id))
            and not is_deleted_name(conn, m.player_name)
        ]


# ────────────────────────────────────────────────────────────────────────────
# Footprint and preview
# ────────────────────────────────────────────────────────────────────────────


def _marks(values: Iterable[object]) -> str:
    return ",".join("?" for _ in values)


def _footprint(conn: sqlite3.Connection, profile_id: str) -> _Footprint:
    """Read on *conn* only: it also runs inside the deletion transaction."""
    from .routes_player_space import _placed_players  # noqa: PLC0415 — it imports this module
    from .routes_registration import _parse_tids  # noqa: PLC0415

    found = _Footprint()
    for row in conn.execute(
        """SELECT tournament_id AS tid, player_id, player_name FROM player_secrets WHERE profile_id = ?
           UNION ALL
           SELECT entity_id, player_id, player_name FROM player_history
            WHERE profile_id = ? AND entity_type = 'tournament'""",
        (profile_id, profile_id),
    ):
        found.events[row["tid"]].add(row["player_id"])
        found.names[(row["tid"], row["player_id"])].add(row["player_name"])

    own = [dict(r) for r in conn.execute("SELECT * FROM registrants WHERE profile_id = ?", (profile_id,))]
    ids = sorted({r["player_id"] for r in own}.union(*found.events.values()))
    # Sign-ups of the same player ids whose link was never written.
    unlinked = (
        [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM registrants WHERE profile_id IS NULL AND player_id IN ({_marks(ids)})",  # noqa: S608
                ids,
            )
        ]
        if ids
        else []
    )
    found.registrants = own + unlinked
    rids = sorted({r["registration_id"] for r in found.registrants})
    for row in conn.execute(f"SELECT * FROM registrations WHERE id IN ({_marks(rids)})", rids):  # noqa: S608
        found.lobbies[row["id"]] = dict(row)

    own_tids = set(profile_tournament_ids(conn, profile_id))
    for reg in found.registrants:
        lobby = found.lobbies.get(reg["registration_id"])
        if lobby is None:
            continue
        pid = reg["player_id"]
        tids = {*_parse_tids(lobby["converted_to_tids"]), *filter(None, [lobby["converted_to_tid"]])}
        placed = _placed_players(conn, tids, {pid})
        for tid, _ in placed:
            _add_unlinked_entry(conn, found, profile_id, tid, pid)
        team_entry = not placed and _add_team_entries(conn, found, profile_id, tids, reg)
        counts_as_placed = bool(placed) or team_entry or bool(tids & own_tids)
        if not counts_as_placed and not lobby["archived"] and reg["profile_id"] == profile_id:
            found.cancel.add((reg["registration_id"], pid))
    return found


def _entry_rows(conn: sqlite3.Connection, tid: str) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT player_id, player_name, profile_id, passphrase FROM player_secrets WHERE tournament_id = ?
           UNION ALL
           SELECT player_id, player_name, profile_id, NULL FROM player_history
            WHERE entity_type = 'tournament' AND entity_id = ?""",
        (tid, tid),
    ).fetchall()


def _add_unlinked_entry(conn: sqlite3.Connection, found: _Footprint, profile_id: str, tid: str, pid: str) -> None:
    """An event of a sign-up of this profile whose entry was never linked to it."""
    rows = [r for r in _entry_rows(conn, tid) if r["player_id"] == pid]
    if any(r["profile_id"] not in (None, profile_id) for r in rows):
        return
    for row in rows:
        found.events[tid].add(pid)
        found.names[(tid, pid)].add(row["player_name"])


def _add_team_entries(
    conn: sqlite3.Connection, found: _Footprint, profile_id: str, tids: set[str], reg: dict[str, Any]
) -> bool:
    """Fixed teams of a converted lobby: one entry under its own id, named after the members.

    The entry shows the member's name, or (first member) carries their code.
    """
    name = reg["player_name"]
    added = False
    for tid in tids:
        for row in _entry_rows(conn, tid):
            parts = row["player_name"].split(_TEAM_JOIN)
            if row["profile_id"] not in (None, profile_id):
                continue
            if (len(parts) > 1 and name in parts) or row["passphrase"] == reg["passphrase"]:
                found.teams[tid].add(row["player_id"])
                found.names[(tid, row["player_id"])].add(row["player_name"])
                added = True
    return added


def _timestamp(value: object) -> float | None:
    if isinstance(value, int | float):
        return float(value)
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def _is_abandoned(conn: sqlite3.Connection, tid: str) -> bool:
    """No sign of life for ``ABANDONED_DAYS``. Without any date the event counts as alive."""
    data = state._tournaments[tid]
    tournament = data["tournament"]
    # The event date counts too: an event created long ahead is not abandoned before it is played.
    seen: list[object] = [data.get("created_at"), data.get("starts_at")]
    row = conn.execute("SELECT MAX(updated_at) AS at FROM player_elo_log WHERE tournament_id = ?", (tid,)).fetchone()
    seen.append(row["at"])
    for match in state.walk_tournament(tournament, Match):
        if match.score_history:
            seen.append(match.score_history[-1].get("timestamp"))
    for info in getattr(tournament, "_round_info", {}).values():
        seen += [info.window_start, info.deadline]
    dates = [at for value in seen if value and (at := _timestamp(value)) is not None]
    return bool(dates) and datetime.now(timezone.utc).timestamp() - max(dates) > ABANDONED_DAYS * 86400


def _is_blocking(conn: sqlite3.Connection, tid: str, ids: set[str]) -> bool:
    """The person still takes part in this running tournament."""
    data = state._tournaments.get(tid)
    if data is None or str(getattr(data["tournament"], "phase", "")) == GPPhase.FINISHED:
        return False
    active = ids - _excluded_tournament_ids(tid)
    if not active:
        return False
    unfinished = conn.execute(
        f"SELECT 1 FROM player_secrets WHERE tournament_id = ? AND finished_at IS NULL"  # noqa: S608
        f" AND player_id IN ({_marks(active)})",
        (tid, *active),
    ).fetchone()
    return unfinished is not None and not _is_abandoned(conn, tid)


def _event_name(conn: sqlite3.Connection, tid: str) -> str:
    data = state._tournaments.get(tid)
    if data is not None:
        return data.get("name", "")
    row = conn.execute(
        "SELECT entity_name FROM player_history WHERE entity_type = 'tournament' AND entity_id = ? LIMIT 1", (tid,)
    ).fetchone()
    return row["entity_name"] if row else ""


def _blocking(conn: sqlite3.Connection, found: _Footprint) -> list[DeletionEvent]:
    return [
        DeletionEvent(entity_type="tournament", entity_id=tid, name=_event_name(conn, tid))
        for tid in found.tids()
        if _is_blocking(conn, tid, found.events.get(tid, set()) | found.teams.get(tid, set()))
    ]


def _open_payments(conn: sqlite3.Connection, found: _Footprint) -> list[DeletionPayment]:
    """Money the organizer could no longer give back or check: reported, to refund, or paid for a
    sign-up that the deletion cancels."""
    ids = sorted(found.person_ids())
    if not ids:
        return []
    out: list[DeletionPayment] = []
    for row in conn.execute(
        f"SELECT * FROM registrant_payments WHERE player_id IN ({_marks(ids)})",  # noqa: S608
        ids,
    ):
        rid, tid = row["registration_id"], row["tournament_id"]
        cancelled = (rid, row["player_id"]) in found.cancel
        if row["status"] not in ("reported", "refund_due") and not (row["status"] == "paid" and cancelled):
            continue
        lobby = found.lobbies.get(rid)
        name = _event_name(conn, tid) if tid else (lobby or {}).get("name", "")
        amount, currency = row["amount_cents"], row["currency"]
        if (amount is None or not currency) and lobby is not None:
            settings = get_registration_payment_settings(lobby)
            amount, currency = amount if amount is not None else settings.fee_cents, currency or settings.currency
        out.append(
            DeletionPayment(name=name, amount_cents=amount or 0, currency=currency or "EUR", status=row["status"])
        )
    return out


def build_preview(profile_id: str) -> DeletionPreview:
    with get_db() as conn:
        found = _footprint(conn, profile_id)
        blocking = _blocking(conn, found)
        sign_ups = [
            DeletionEvent(entity_type="registration", entity_id=rid, name=found.lobbies[rid]["name"])
            for rid, _ in sorted(found.cancel)
        ]
        blocked = {e.entity_id for e in blocking}
        return DeletionPreview(
            blocking=blocking,
            sign_ups=sign_ups,
            open_payments=_open_payments(conn, found),
            finished_events=len([tid for tid in found.tids() if tid not in blocked]),
            backup_days=math.ceil(backup._BACKUP_KEEP * backup._BACKUP_INTERVAL_HOURS / 24),
        )


def _refuse(blocking: list[DeletionEvent], open_payments: list[DeletionPayment], accept: bool) -> None:
    if blocking:
        raise HTTPException(409, "You are in a running event")
    if open_payments and not accept:
        raise HTTPException(409, "Some payments are not settled")


# ────────────────────────────────────────────────────────────────────────────
# Phase 1: tournament objects
# ────────────────────────────────────────────────────────────────────────────


def _replace_names(text: str, old: set[str], new: str) -> str:
    """Replace each whole old name inside *text* (longest first)."""
    for name in sorted(old, key=len, reverse=True):
        if name:
            text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", lambda _: new, text)
    return text


def _scrub_tournament(tid: str, ids: set[str], team_ids: set[str], known: set[str], new_name: str) -> dict[str, str]:
    """Rename the person in the tournament object. Ids, scores and order stay.

    Returns ``{player or team id: new display name}`` for the stored copies of the names.
    """
    tournament = state._tournaments[tid]["tournament"]
    players = state.walk_tournament(tournament, Player)
    roster: dict[str, list[str]] = getattr(tournament, "team_roster", None) or {}
    member_names: dict[str, list[str]] = getattr(tournament, "team_member_names", None) or {}

    old = set(known) | {p.name for p in players if p.id in ids}
    for team_id, members in roster.items():
        old |= {name for mid, name in zip(members, member_names.get(team_id) or []) if mid in ids}
    old -= {new_name, ""}

    composite: dict[str, str] = {}
    for team_id, members in roster.items():
        if not ids & set(members):
            continue
        names = member_names.get(team_id) or []
        before = _TEAM_JOIN.join(names)
        for i, mid in enumerate(members[: len(names)]):
            if mid in ids:
                names[i] = new_name
        current = next((p.name for p in players if p.id == team_id), before)
        composite[team_id] = _TEAM_JOIN.join(names) if current == before else _replace_names(current, old, new_name)
    for player in players:
        if player.id in team_ids and player.id not in composite:
            composite[player.id] = _replace_names(player.name, old, new_name)

    for player in players:
        if player.id in ids:
            player.name = new_name
        elif player.id in composite:
            player.name = composite[player.id]
    for names in (getattr(tournament, "group_assignments", None) or {}).values():
        names[:] = [new_name if n in old else n for n in names]
    entries = ids | set(composite)
    flag_sets = [info.unavailable_flags for info in getattr(tournament, "_round_info", {}).values()]
    flag_sets += list(getattr(tournament, "_pending_flags", {}).values())
    for flags in flag_sets:
        for entry in entries & set(flags):
            flags[entry].note = ""
    # Cached pairing proposals hold names as text; they are built again on demand.
    getattr(tournament, "_pending_proposals", {}).clear()

    if not state.persist_tournament_blob(tid):
        raise HTTPException(500, "Could not delete the profile. Try again.")
    return {**{pid: new_name for pid in ids}, **composite}


async def _scrub_tournaments(found: _Footprint, new_name: str) -> dict[str, dict[str, str]]:
    renames: dict[str, dict[str, str]] = {}
    for tid in found.tids():
        ids, team_ids = found.events.get(tid, set()), found.teams.get(tid, set())
        known = {n for pid in ids for n in found.names.get((tid, pid), set())}
        if tid in state._tournaments:
            async with state.get_tournament_lock(tid):
                with get_db() as conn:
                    if _is_blocking(conn, tid, ids | team_ids):
                        raise HTTPException(409, "You are in a running event")
                renames[tid] = await asyncio.to_thread(_scrub_tournament, tid, ids, team_ids, known, new_name)
        else:
            renames[tid] = {pid: new_name for pid in ids}
        # Entries of this event that the object does not hold (deleted tournament, team entry).
        for team_id in team_ids - set(renames[tid]):
            for name in found.names[(tid, team_id)]:
                renames[tid][team_id] = _replace_names(name, known, new_name)
    return renames


# ────────────────────────────────────────────────────────────────────────────
# Phase 2: database
# ────────────────────────────────────────────────────────────────────────────


def _rename_partners(raw: str | None, rename: dict[str, str]) -> str | None:
    """A partner/rival list with the new names, or ``None`` when nothing in it changes."""
    try:
        items = json.loads(raw or "")
    except ValueError:
        return None
    changed = False
    for item in items if isinstance(items, list) else []:
        if item.get("id") in rename and item.get("name") != rename[item["id"]]:
            item["name"] = rename[item["id"]]
            changed = True
    return json.dumps(items) if changed else None


def _rename_in_event(conn: sqlite3.Connection, tid: str, rename: dict[str, str]) -> None:
    """The names that other players' rows and the match logs of one tournament keep of the person."""
    for table, key, prefix in (
        ("player_history", "entity_id", ""),
        ("player_secrets", "tournament_id", "finished_"),
    ):
        columns = [prefix + c for c in _PARTNER_COLUMNS]
        rows = conn.execute(
            f"SELECT rowid AS rid, {', '.join(columns)} FROM {table} WHERE {key} = ?",  # noqa: S608
            (tid,),
        ).fetchall()
        for row in rows:
            for column in columns:
                renamed = _rename_partners(row[column], rename)
                if renamed is not None:
                    conn.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (renamed, row["rid"]))  # noqa: S608
    for entry_id in rename:
        rows = conn.execute(
            "SELECT rowid AS rid, match_payload FROM player_elo_log"
            " WHERE tournament_id = ? AND instr(match_payload, ?)",
            (tid, entry_id),
        ).fetchall()
        for row in rows:
            payload = json.loads(row["match_payload"])
            for side in ("team1", "team2"):
                for player in payload.get(side) or []:
                    if player.get("player_id") in rename:
                        player["player_name"] = rename[player["player_id"]]
            conn.execute(
                "UPDATE player_elo_log SET match_payload = ? WHERE rowid = ?", (json.dumps(payload), row["rid"])
            )


def _scrub_entries(
    conn: sqlite3.Connection,
    profile_id: str,
    new_id: str,
    found: _Footprint,
    renames: dict[str, dict[str, str]],
) -> None:
    """``player_secrets`` and ``player_history`` rows of the person and of their team entries."""
    own_codes = {r["passphrase"] for r in found.registrants} | {r["token"] for r in found.registrants}
    for tid, rename in renames.items():
        ids = found.events.get(tid, set())
        for entry_id in ids | found.teams.get(tid, set()):
            name, person = rename[entry_id], entry_id in ids
            secret = conn.execute(
                "SELECT profile_id, passphrase, token FROM player_secrets WHERE tournament_id = ? AND player_id = ?",
                (tid, entry_id),
            ).fetchone()
            if secret is not None:
                # A team entry keeps its code unless it is the code of the deleted player.
                new_code = person or bool(own_codes & {secret["passphrase"], secret["token"]})
                conn.execute(
                    """UPDATE player_secrets SET player_name = ?, profile_id = ?, passphrase = ?, token = ?
                        WHERE tournament_id = ? AND player_id = ?""",
                    (
                        name,
                        new_id if secret["profile_id"] == profile_id else secret["profile_id"],
                        generate_passphrase() if new_code else secret["passphrase"],
                        generate_token() if new_code else secret["token"],
                        tid,
                        entry_id,
                    ),
                )
            conn.execute(
                """UPDATE player_history SET player_name = ?,
                       profile_id = CASE WHEN profile_id = ? THEN ? ELSE profile_id END
                    WHERE entity_type = 'tournament' AND entity_id = ? AND player_id = ?""",
                (name, profile_id, new_id, tid, entry_id),
            )
            if not person:
                continue
            conn.execute(
                """UPDATE player_secrets SET email = '', contact = '', lang = 'en',
                       finished_top_partners = '[]', finished_top_rivals = '[]',
                       finished_all_partners = '[]', finished_all_rivals = '[]'
                    WHERE tournament_id = ? AND player_id = ?""",
                (tid, entry_id),
            )
            conn.execute(
                """UPDATE player_history SET top_partners = '[]', top_rivals = '[]',
                       all_partners = '[]', all_rivals = '[]'
                    WHERE entity_type = 'tournament' AND entity_id = ? AND player_id = ?""",
                (tid, entry_id),
            )
        _rename_in_event(conn, tid, rename)
    # Rows without a participation left (never expected, but the old id must not survive).
    conn.execute("DELETE FROM player_secrets WHERE profile_id = ?", (profile_id,))
    conn.execute("DELETE FROM player_history WHERE profile_id = ?", (profile_id,))


def _scrub_registrants(
    conn: sqlite3.Connection, new_id: str, new_name: str, found: _Footprint, old_names: set[str]
) -> tuple[list[tuple[str, str]], list[tuple[str, list[PartnerNotice]]]]:
    """Cancel the open sign-ups and anonymise the others.

    Returns ``(lobby id, old name)`` of the cancelled ones, and the messages to their partners.
    """
    cancelled: list[tuple[str, str]] = []
    partner_notices: list[tuple[str, list[PartnerNotice]]] = []
    for reg in found.registrants:
        key = (reg["registration_id"], reg["player_id"])
        # Before the row goes. A declined request keeps the name as text, also one from before a rename.
        notices = release_player(conn, *key, reg["player_name"], erase_as=new_name)
        for old in old_names - {reg["player_name"]}:
            release_player(conn, *key, old, erase_as=new_name)
        conn.execute("DELETE FROM registration_answer_changes WHERE registration_id = ? AND player_id = ?", key)
        if key in found.cancel:
            payment = conn.execute(
                "SELECT * FROM registrant_payments WHERE registration_id = ? AND player_id = ?", key
            ).fetchone()
            if payment is not None:
                _apply_removal(conn, payment, "player", "participant removed")
            conn.execute("DELETE FROM registrants WHERE registration_id = ? AND player_id = ?", key)
            cancelled.append((reg["registration_id"], reg["player_name"]))
            partner_notices.append((reg["registration_id"], notices))
            continue
        conn.execute(
            """UPDATE registrants SET profile_id = CASE WHEN profile_id IS NULL THEN NULL ELSE ? END,
                   player_name = ?, passphrase = ?, token = ?, email = '', answers = NULL, lang = 'en'
                WHERE registration_id = ? AND player_id = ?""",
            (new_id, new_name, generate_passphrase(), generate_token(), *key),
        )
    return cancelled, partner_notices


def _scrub_payments(
    conn: sqlite3.Connection,
    new_name: str,
    found: _Footprint,
    renames: dict[str, dict[str, str]],
    old_names: set[str],
) -> None:
    """Amounts, status, method and dates stay; who paid and any free text go."""
    ids = sorted(found.person_ids())
    if ids:
        rows = conn.execute(
            f"SELECT id, player_name FROM registrant_payments WHERE player_id IN ({_marks(ids)})",  # noqa: S608
            ids,
        ).fetchall()
        old_names |= {r["player_name"] for r in rows if r["player_name"] and r["player_name"] != new_name}
        for row in rows:
            conn.execute(
                """UPDATE registrant_payments SET player_name = ?, email = NULL, reference = NULL, note = NULL
                    WHERE id = ?""",
                (new_name, row["id"]),
            )
            conn.execute("UPDATE payment_events SET note = NULL WHERE payment_id = ?", (row["id"],))
    for tid, team_ids in found.teams.items():
        for team_id in team_ids:
            conn.execute(
                "UPDATE registrant_payments SET player_name = ? WHERE tournament_id = ? AND player_id = ?",
                (renames[tid][team_id], tid, team_id),
            )

    # Rows of others that name this player as the payer.
    rids, tids = sorted(found.lobbies), found.tids()
    where = f"(registration_id IN ({_marks(rids)}) OR tournament_id IN ({_marks(tids)}))"
    events = f"payment_id IN (SELECT id FROM registrant_payments WHERE {where})"
    for old in old_names:
        was, now = f"Paid by {old}", f"Paid by {new_name}"
        actor, new_actor = f"player:{old}", f"player:{new_name}"
        conn.execute(
            f"UPDATE registrant_payments SET note = ?, reference = NULL WHERE note = ? AND {where}",  # noqa: S608
            (now, was, *rids, *tids),
        )
        conn.execute(
            f"UPDATE registrant_payments SET updated_by = ? WHERE updated_by = ? AND {where}",  # noqa: S608
            (new_actor, actor, *rids, *tids),
        )
        conn.execute(
            f"UPDATE payment_events SET note = ? WHERE note = ? AND {events}",  # noqa: S608
            (now, was, *rids, *tids),
        )
        conn.execute(
            f"UPDATE payment_events SET actor = ? WHERE actor = ? AND {events}",  # noqa: S608
            (new_actor, actor, *rids, *tids),
        )


def _rename_in_seasons(conn: sqlite3.Connection, profile_id: str, new_id: str, new_name: str) -> None:
    rows = conn.execute(
        "SELECT id, frozen_standings FROM seasons WHERE instr(frozen_standings, ?)", (profile_id,)
    ).fetchall()
    for row in rows:
        standings = json.loads(row["frozen_standings"])
        for entries in standings.values():
            for entry in entries:
                if entry.get("profile_id") == profile_id:
                    entry["profile_id"], entry["player_name"] = new_id, new_name
        conn.execute("UPDATE seasons SET frozen_standings = ? WHERE id = ?", (json.dumps(standings), row["id"]))


def _erase_database(
    profile_id: str,
    new_id: str,
    new_name: str,
    renames: dict[str, dict[str, str]],
    accept_open_payments: bool,
) -> _Outcome:
    """One transaction. Call no helper here that opens ``get_db()`` itself: it would commit half."""
    with get_db() as conn:
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("BEGIN IMMEDIATE")
        found = _footprint(conn, profile_id)
        if set(found.tids()) - set(renames):
            raise HTTPException(409, "Your events changed. Try again.")
        _refuse([], _open_payments(conn, found), accept_open_payments)
        old = conn.execute("SELECT * FROM player_profiles WHERE id = ? AND is_ghost = 0", (profile_id,)).fetchone()
        if old is None:
            raise HTTPException(404, "Profile not found")

        old_names = {old["name"]} | {n for names in found.names.values() for n in names}
        old_names |= {r["player_name"] for r in found.registrants}
        # A team entry's stored name is not the person's own name.
        old_names = {n for n in old_names if n and _TEAM_JOIN not in n and n != new_name}

        today = datetime.now(timezone.utc).date().isoformat()
        conn.execute(
            """INSERT INTO player_profiles
                   (id, passphrase, name, email, contact, lang, is_ghost, created_at, deleted_at,
                    elo_padel, elo_padel_matches, elo_tennis, elo_tennis_matches, k_factor_override)
               VALUES (?, ?, ?, '', '', 'en', 1, ?, ?, ?, ?, ?, ?, ?)""",
            (
                new_id,
                secrets.token_hex(16),
                new_name,
                today,
                today,
                old["elo_padel"],
                old["elo_padel_matches"],
                old["elo_tennis"],
                old["elo_tennis_matches"],
                old["k_factor_override"],
            ),
        )
        _scrub_entries(conn, profile_id, new_id, found, renames)

        conn.execute(
            "UPDATE player_elo_log SET adjustment_reason = NULL WHERE is_manual = 1 AND profile_id = ?", (profile_id,)
        )
        conn.execute(
            "UPDATE player_elo_log SET player_id = ? WHERE is_manual = 1 AND player_id = ?", (new_id, profile_id)
        )
        conn.execute("UPDATE player_elo_log SET profile_id = ? WHERE profile_id = ?", (new_id, profile_id))
        conn.execute("UPDATE player_elo_log SET club_identity = ? WHERE club_identity = ?", (new_id, profile_id))
        conn.execute("UPDATE profile_community_elo SET profile_id = ? WHERE profile_id = ?", (new_id, profile_id))
        conn.execute("UPDATE profile_club_elo SET profile_id = ? WHERE profile_id = ?", (new_id, profile_id))

        cancelled, partner_notices = _scrub_registrants(conn, new_id, new_name, found, old_names)
        _scrub_payments(conn, new_name, found, renames, old_names)

        ids = sorted(found.person_ids())
        tids = found.tids()
        conn.execute(
            f"DELETE FROM participation_claims WHERE profile_id = ? OR player_id IN ({_marks([profile_id, *ids])})",  # noqa: S608
            (profile_id, profile_id, *ids),
        )
        conn.execute("DELETE FROM profile_push_subscriptions WHERE profile_id = ?", (profile_id,))
        for tid in tids:
            for pid in found.events.get(tid, set()):
                conn.execute("DELETE FROM push_subscriptions WHERE tournament_id = ? AND player_id = ?", (tid, pid))
        # Cached paths of others name this player too.
        conn.execute("DELETE FROM player_tournament_path_cache WHERE profile_id = ?", (profile_id,))
        conn.execute(f"DELETE FROM player_tournament_path_cache WHERE entity_id IN ({_marks(tids)})", tids)  # noqa: S608
        _rename_in_seasons(conn, profile_id, new_id, new_name)

        # Rows of the same verified address without a profile: the address goes, the name stays
        # (it may be another person who used that address).
        if old["email"] and old["email_verified_at"]:
            address = old["email"].lower()
            conn.execute(
                "UPDATE player_secrets SET email = '' WHERE profile_id IS NULL AND LOWER(email) = ?", (address,)
            )
            conn.execute("UPDATE registrants SET email = '' WHERE profile_id IS NULL AND LOWER(email) = ?", (address,))
            conn.execute(
                """UPDATE registrant_payments SET email = NULL WHERE LOWER(email) = ? AND player_id NOT IN (
                       SELECT player_id FROM registrants WHERE profile_id IS NOT NULL
                       UNION SELECT player_id FROM player_secrets WHERE profile_id IS NOT NULL)""",
                (address,),
            )
        conn.execute("DELETE FROM player_profiles WHERE id = ?", (profile_id,))
    return _Outcome(cancelled=cancelled, partner_notices=partner_notices, tids=tids)


# ────────────────────────────────────────────────────────────────────────────
# The deletion
# ────────────────────────────────────────────────────────────────────────────


def _new_name() -> str:
    with get_db() as conn:
        while True:
            name = "Anon " + "".join(secrets.choice(_ANON_ALPHABET) for _ in range(4))
            if conn.execute("SELECT 1 FROM player_profiles WHERE name = ?", (name,)).fetchone() is None:
                return name


def _check(profile_id: str, accept_open_payments: bool) -> tuple[_Person, _Footprint]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT name, email, email_verified_at, lang FROM player_profiles WHERE id = ? AND is_ghost = 0",
            (profile_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Profile not found")
        found = _footprint(conn, profile_id)
        _refuse(_blocking(conn, found), _open_payments(conn, found), accept_open_payments)
    person = _Person(row["name"], row["email"] or "", row["lang"] or "en", bool(row["email_verified_at"]))
    return person, found


async def erase_profile(profile_id: str, *, accept_open_payments: bool) -> None:
    """Delete the profile. 409 while the player is in a running event, or (without the flag) with
    payments that are not settled."""
    from .routes_player_space import _PATH_CACHE_MEM  # noqa: PLC0415 — it imports this module
    from .routes_registration import _get_registration_lock, _send_notices  # noqa: PLC0415

    async with _erase_lock:
        await flush_elo_recalculation()
        person, found = await asyncio.to_thread(_check, profile_id, accept_open_payments)
        new_id = f"deleted_{uuid.uuid4().hex}"
        new_name = await asyncio.to_thread(_new_name)

        renames = await _scrub_tournaments(found, new_name)

        locks = [_get_registration_lock(rid) for rid in sorted(found.lobbies)]
        held: list[asyncio.Lock] = []
        try:
            for lock in locks:
                await lock.acquire()
                held.append(lock)
            outcome = await asyncio.to_thread(
                _erase_database, profile_id, new_id, new_name, renames, accept_open_payments
            )
        finally:
            for lock in held:
                lock.release()

    _clear_all_secrets_caches()
    invalidate_leaderboard_cache()
    invalidate_mini_card_cache()
    _PATH_CACHE_MEM.clear()
    _schema_cache.clear()
    for tid in outcome.tids:
        if tid in state._tournaments:
            state.bump_tournament_version(tid)
            notify_tournament(tid)
    notify_global()
    for rid, name in outcome.cancelled:
        notify_signup_cancelled({"id": rid}, name)
    for rid, notices in outcome.partner_notices:
        _send_notices(found.lobbies[rid], notices)
    if person.verified and person.email:
        subject, body = render_profile_deleted_email(name=person.name, lang=person.lang)
        send_email_background(person.email, subject, body)
    logger.info("Deleted a player profile: %d event(s), %d sign-up(s)", len(outcome.tids), len(outcome.cancelled))
