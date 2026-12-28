"""
Partner sign-up: who plays with whom inside one registration lobby.

Each registrant row holds that person's own choice (``partner_id``, ``partner_name``,
``partner_status``). A pair is two ``confirmed`` rows that point at each other. Reading is
defensive: a ``partner_id`` without a registrant, or ``confirmed`` without the matching row on
the other side, reads as ``left``, so a delete path that skips :func:`release_player` cannot
leave a half pair.

No function here commits or opens a connection: ``get_db()`` shares one connection per thread,
so the caller owns the transaction (and holds the lobby lock).
"""

from __future__ import annotations

import sqlite3
import unicodedata
from dataclasses import dataclass
from typing import Literal

from .schemas import PartnerChoiceOut, PartnerRequestOut, PartnerStateOut, RegistrantPartnerOut

NoticeKind = Literal["request", "confirmed", "declined", "left"]

_OWN_NAME = "You cannot name yourself."
_AMBIGUOUS = "Two players have this name. Ask the organizer to pair you."
_IN_PAIR = "End your current pair first."
_NO_REQUEST = "This request is no longer there."
_NOT_FOUND = "Registrant not found"


@dataclass(frozen=True)
class PartnerNotice:
    """One message to send after the transaction."""

    kind: NoticeKind
    player_id: str  # who gets the message
    other_name: str


class PartnerError(Exception):
    """A refused partner action; the route turns it into an ``HTTPException``."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def normalize_name(name: str) -> str:
    """Lowercase, collapse whitespace, and strip accents ("José" → "jose")."""
    folded = unicodedata.normalize("NFKD", name)
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return " ".join(stripped.strip().lower().split())


def _rows(conn: sqlite3.Connection, reg_id: str) -> dict[str, dict]:
    cursor = conn.execute(
        """SELECT player_id, player_name, partner_id, partner_name, partner_status
           FROM registrants WHERE registration_id = ? ORDER BY registered_at""",
        (reg_id,),
    )
    return {row["player_id"]: dict(row) for row in cursor.fetchall()}


def _row(rows: dict[str, dict], player_id: str) -> dict:
    row = rows.get(player_id)
    if row is None:
        raise PartnerError(404, _NOT_FOUND)
    return row


def _paired_with(rows: dict[str, dict], player_id: str) -> str | None:
    """The id of the other half of a real pair, else ``None``."""
    row = rows.get(player_id)
    if row is None or row["partner_status"] != "confirmed":
        return None
    other = rows.get(row["partner_id"])
    if other is None or other["partner_status"] != "confirmed" or other["partner_id"] != player_id:
        return None
    return other["player_id"]


def paired_ids(registrants: list[dict]) -> set[str]:
    """The players in a real pair, from full ``registrants`` rows."""
    rows = {r["player_id"]: r for r in registrants}
    return {pid for pid in rows if _paired_with(rows, pid) is not None}


def _read_choice(rows: dict[str, dict], player_id: str) -> RegistrantPartnerOut | None:
    """One row's own choice as it may be shown: live name, broken links read as ``left``."""
    row = rows[player_id]
    status = row["partner_status"]
    if not status:
        return None
    partner = rows.get(row["partner_id"]) if row["partner_id"] else None
    name = partner["player_name"] if partner else row["partner_name"] or ""
    broken_link = bool(row["partner_id"]) and partner is None
    if broken_link or (status == "confirmed" and _paired_with(rows, player_id) is None):
        return RegistrantPartnerOut(player_id=None, name=name, status="left")
    return RegistrantPartnerOut(player_id=partner["player_id"] if partner else None, name=name, status=status)


def _write(
    conn: sqlite3.Connection,
    rows: dict[str, dict],
    reg_id: str,
    player_id: str,
    status: str | None,
    partner_id: str | None = None,
    partner_name: str | None = None,
) -> None:
    conn.execute(
        """UPDATE registrants SET partner_id = ?, partner_name = ?, partner_status = ?
           WHERE registration_id = ? AND player_id = ?""",
        (partner_id, partner_name, status, reg_id, player_id),
    )
    rows[player_id].update(partner_id=partner_id, partner_name=partner_name, partner_status=status)


def _decline_other_requests(
    conn: sqlite3.Connection, rows: dict[str, dict], reg_id: str, pair: tuple[str, str]
) -> list[PartnerNotice]:
    """Every pending request to one of *pair* is answered: that player plays with somebody else."""
    notices = []
    for pid, row in list(rows.items()):
        target = row["partner_id"]
        if pid in pair or row["partner_status"] != "pending" or target not in pair:
            continue
        target_name = rows[target]["player_name"]
        _write(conn, rows, reg_id, pid, "declined", partner_name=target_name)
        notices.append(PartnerNotice("declined", pid, target_name))
    return notices


def _confirm(
    conn: sqlite3.Connection, rows: dict[str, dict], reg_id: str, asker: str, answerer: str
) -> list[PartnerNotice]:
    """Make the pair; *asker* named first and gets the message."""
    _write(conn, rows, reg_id, asker, "confirmed", answerer, rows[answerer]["player_name"])
    _write(conn, rows, reg_id, answerer, "confirmed", asker, rows[asker]["player_name"])
    return [
        PartnerNotice("confirmed", asker, rows[answerer]["player_name"]),
        *_decline_other_requests(conn, rows, reg_id, (asker, answerer)),
    ]


def find_by_name(conn: sqlite3.Connection, reg_id: str, name: str, *, exclude: str | None) -> str | None:
    """The registrant a typed name means: first ignoring case, then also accents and spacing."""
    rows = _rows(conn, reg_id)
    rows.pop(exclude or "", None)
    for fold in (lambda value: value.strip().casefold(), normalize_name):
        wanted = fold(name)
        matches = [pid for pid, row in rows.items() if fold(row["player_name"]) == wanted]
        if len(matches) > 1:
            raise PartnerError(400, _AMBIGUOUS)
        if matches:
            return matches[0]
    return None


def resolve_partner(
    conn: sqlite3.Connection, reg_id: str, *, own_name: str, name: str, exclude: str | None
) -> str | None:
    """Check a typed partner name and return the registrant it means, if that person signed up."""
    if name.strip().casefold() == own_name.strip().casefold():
        raise PartnerError(400, _OWN_NAME)
    found = find_by_name(conn, reg_id, name, exclude=exclude)
    if found is None and normalize_name(name) == normalize_name(own_name):
        raise PartnerError(400, _OWN_NAME)
    return found


def name_partner(conn: sqlite3.Connection, reg_id: str, player_id: str, name: str) -> list[PartnerNotice]:
    """A player names a partner. Naming somebody who already named you makes the pair."""
    rows = _rows(conn, reg_id)
    own = _row(rows, player_id)
    target = resolve_partner(conn, reg_id, own_name=own["player_name"], name=name, exclude=player_id)
    if _paired_with(rows, player_id) is not None:
        raise PartnerError(409, _IN_PAIR)
    if target is not None:
        other = rows[target]
        if other["partner_status"] == "pending" and other["partner_id"] == player_id:
            return _confirm(conn, rows, reg_id, target, player_id)
    if own["partner_status"] == "pending" and own["partner_id"] == target:
        if target is not None or normalize_name(own["partner_name"] or "") == normalize_name(name):
            return []
    shown = rows[target]["player_name"] if target else name.strip()
    _write(conn, rows, reg_id, player_id, "pending", target, shown)
    return [PartnerNotice("request", target, own["player_name"])] if target else []


def answer_request(
    conn: sqlite3.Connection, reg_id: str, player_id: str, requester_id: str, accept: bool
) -> list[PartnerNotice]:
    """*player_id* confirms or declines the request of *requester_id*."""
    rows = _rows(conn, reg_id)
    own = _row(rows, player_id)
    requester = rows.get(requester_id)
    if requester is None or requester["partner_status"] != "pending" or requester["partner_id"] != player_id:
        raise PartnerError(404, _NO_REQUEST)
    if not accept:
        _write(conn, rows, reg_id, requester_id, "declined", partner_name=own["player_name"])
        return [PartnerNotice("declined", requester_id, own["player_name"])]
    if _paired_with(rows, player_id) is not None:
        raise PartnerError(409, _IN_PAIR)
    return _confirm(conn, rows, reg_id, requester_id, player_id)


def remove_partner(conn: sqlite3.Connection, reg_id: str, player_id: str) -> list[PartnerNotice]:
    """Clear the player's own choice; a confirmed partner is told the pair ended."""
    rows = _rows(conn, reg_id)
    own = _row(rows, player_id)
    partner = _paired_with(rows, player_id)
    _write(conn, rows, reg_id, player_id, None)
    if partner is None:
        return []
    _write(conn, rows, reg_id, partner, "left", partner_name=own["player_name"])
    return [PartnerNotice("left", partner, own["player_name"])]


def bind_name(conn: sqlite3.Connection, reg_id: str, player_id: str, player_name: str) -> list[PartnerNotice]:
    """Give waiting requests for a not-yet-signed-up name their player. One ``request`` notice each."""
    rows = _rows(conn, reg_id)
    wanted = normalize_name(player_name)
    notices = []
    for pid, row in list(rows.items()):
        if pid == player_id or row["partner_status"] != "pending" or row["partner_id"]:
            continue
        if normalize_name(row["partner_name"] or "") != wanted:
            continue
        _write(conn, rows, reg_id, pid, "pending", player_id, player_name)
        notices.append(PartnerNotice("request", player_id, row["player_name"]))
    return notices


def set_pair(conn: sqlite3.Connection, reg_id: str, player_id: str, partner_id: str | None) -> None:
    """The organizer pairs two players without consent, or (``None``) ends a pair or choice."""
    rows = _rows(conn, reg_id)
    _row(rows, player_id)
    if partner_id is None:
        partner = _paired_with(rows, player_id)
        _write(conn, rows, reg_id, player_id, None)
        if partner is not None:
            _write(conn, rows, reg_id, partner, None)
        return
    _row(rows, partner_id)
    pair = (player_id, partner_id)
    for pid in pair:
        previous = _paired_with(rows, pid)
        if previous is not None and previous not in pair:
            _write(conn, rows, reg_id, previous, "left", partner_name=rows[pid]["player_name"])
    _write(conn, rows, reg_id, player_id, "confirmed", partner_id, rows[partner_id]["player_name"])
    _write(conn, rows, reg_id, partner_id, "confirmed", player_id, rows[player_id]["player_name"])
    _decline_other_requests(conn, rows, reg_id, pair)


def release_player(
    conn: sqlite3.Connection, reg_id: str, player_id: str, player_name: str, *, erase_as: str | None = None
) -> list[PartnerNotice]:
    """Take a player out of every partner link of a lobby. Call it BEFORE deleting the row.

    Rows that point at the player become ``left`` and the player's own choice is cleared.
    ``partner_name`` of another row is the only place that can hold this player's name. It keeps
    the name by default; with *erase_as* (profile deletion) every such copy is replaced.
    """
    rows = _rows(conn, reg_id)
    partner = _paired_with(rows, player_id)
    kept_name = erase_as or player_name
    for pid, row in list(rows.items()):
        if pid == player_id:
            continue
        if row["partner_id"] == player_id:
            _write(conn, rows, reg_id, pid, "left", partner_name=kept_name)
        elif (
            erase_as
            and not row["partner_id"]
            and row["partner_status"]
            and normalize_name(row["partner_name"] or "") == normalize_name(player_name)
        ):
            _write(conn, rows, reg_id, pid, row["partner_status"], partner_name=erase_as)
    if player_id in rows:
        _write(conn, rows, reg_id, player_id, None)
    return [PartnerNotice("left", partner, player_name)] if partner else []


def partner_state(conn: sqlite3.Connection, reg_id: str, player_id: str) -> PartnerStateOut:
    """What one player sees: their own choice and the requests waiting for them."""
    rows = _rows(conn, reg_id)
    _row(rows, player_id)
    choice = _read_choice(rows, player_id)
    return PartnerStateOut(
        partner=PartnerChoiceOut(name=choice.name, status=choice.status, registered=choice.player_id is not None)
        if choice
        else None,
        requests=[
            PartnerRequestOut(player_id=pid, player_name=row["player_name"])
            for pid, row in rows.items()
            if row["partner_status"] == "pending" and row["partner_id"] == player_id
        ],
    )


def admin_partners(registrants: list[dict]) -> dict[str, RegistrantPartnerOut]:
    """Every registrant's choice for the organizer, from full ``registrants`` rows."""
    rows = {r["player_id"]: r for r in registrants}
    return {pid: choice for pid in rows if (choice := _read_choice(rows, pid)) is not None}
