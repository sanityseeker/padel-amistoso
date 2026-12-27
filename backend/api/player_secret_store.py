"""
Persistence layer for player secrets.

Provides CRUD operations against the ``player_secrets`` table, fully
decoupled from the tournament pickle/BLOB storage.  Secrets are written
once at tournament creation and queried at player-auth time.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from types import SimpleNamespace

from ..models import EntityType

from ..models import GPPhase, Sport, TournamentType
from ..tournaments.player_secrets import PlayerSecret, generate_secrets_for_players
from ..tournaments.playoff import THIRD_PLACE_LABEL, bracket_matches
from .db import get_db

logger = logging.getLogger(__name__)

# ────────────────────────────────────────────────────────────────────────────
# In-memory caches — populated on first read, invalidated on every write.
# Eliminates a SQLite round-trip on every player-auth and opponent lookup.
# ────────────────────────────────────────────────────────────────────────────

_secrets_cache: dict[str, dict[str, dict]] = {}
_contacts_cache: dict[str, dict[str, str]] = {}


def invalidate_secrets_cache(tournament_id: str) -> None:
    """Drop cached secrets and contacts for *tournament_id*."""
    _secrets_cache.pop(tournament_id, None)
    _contacts_cache.pop(tournament_id, None)


def _clear_all_secrets_caches() -> None:
    """Drop all cached data (e.g. after a bulk purge)."""
    _secrets_cache.clear()
    _contacts_cache.clear()


# ────────────────────────────────────────────────────────────────────────────
# Write helpers
# ────────────────────────────────────────────────────────────────────────────


def create_secrets_for_tournament(
    tournament_id: str,
    players: list[dict[str, str]],
    contacts: dict[str, str] | None = None,
    emails: dict[str, str] | None = None,
    profile_ids: dict[str, str] | None = None,
) -> dict[str, PlayerSecret]:
    """Generate and persist secrets for every player in a tournament.

    Args:
        tournament_id: The tournament ID (legacy like ``"t5"`` or UUIDv7).
        players: List of dicts with ``"id"`` and ``"name"`` keys.
        contacts: Optional mapping of player_id → contact string. Missing
            entries default to an empty string.
        emails: Optional mapping of player_id → email address. Missing
            entries default to an empty string.
        profile_ids: Optional mapping of player_id → profile_id from an
            explicit hub-link selection on the creation screen.  These take
            priority over email-based auto-link.

    Returns:
        Mapping of player_id → ``PlayerSecret``.
    """
    player_ids = [p["id"] for p in players]
    secrets = generate_secrets_for_players(player_ids)
    name_map = {p["id"]: p["name"] for p in players}
    contact_map = contacts or {}
    email_map = emails or {}
    explicit_profile_map = profile_ids or {}

    # Build profile_id resolution: explicit hub-link selections first,
    # then fall back to email-based auto-link for remaining players.
    resolved_profile_ids: dict[str, str] = dict(explicit_profile_map)

    # Look up Player Hub profiles by email for players without an explicit profile_id.
    emails_to_lookup = {
        pid: email_val
        for pid, email_val in email_map.items()
        if pid not in resolved_profile_ids and email_val and email_val.strip()
    }
    if emails_to_lookup:
        unique_emails = {e.strip().lower() for e in emails_to_lookup.values()}
        with get_db() as conn:
            placeholders = ",".join("?" * len(unique_emails))
            rows = conn.execute(
                f"""SELECT id, LOWER(email) AS email
                    FROM player_profiles
                    WHERE LOWER(email) IN ({placeholders})
                      AND email_verified_at IS NOT NULL""",
                list(unique_emails),
            ).fetchall()
        profiles_by_email = {r["email"]: r["id"] for r in rows}
        for pid, email_val in emails_to_lookup.items():
            prof_id = profiles_by_email.get(email_val.strip().lower())
            if prof_id:
                resolved_profile_ids[pid] = prof_id

    with get_db() as conn:
        conn.executemany(
            """
            INSERT INTO player_secrets
                (tournament_id, player_id, player_name, passphrase, token, contact, email, profile_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tournament_id, player_id) DO UPDATE SET
                passphrase  = excluded.passphrase,
                token       = excluded.token,
                player_name = excluded.player_name,
                contact     = excluded.contact,
                email       = excluded.email,
                profile_id  = excluded.profile_id
            """,
            [
                (
                    tournament_id,
                    pid,
                    name_map.get(pid, ""),
                    sec.passphrase,
                    sec.token,
                    contact_map.get(pid, ""),
                    email_map.get(pid, ""),
                    resolved_profile_ids.get(pid),
                )
                for pid, sec in secrets.items()
            ],
        )

    invalidate_secrets_cache(tournament_id)
    return secrets


def _fold_playoff_match_stats(
    stats: dict[str, dict],
    playoff_matches: list,
    total: int,
    *,
    create_missing: bool = True,
) -> None:
    """Fold completed playoff match W/L/D and points into *stats* in-place.

    Args:
        stats: Mutable per-player stats dict to update.
        playoff_matches: Scored Match objects from the playoff bracket.
        total: ``total_players`` value used when creating new stat entries.
        create_missing: When ``True``, players encountered in *playoff_matches*
            that are absent from *stats* get a fresh zeroed entry.  Set to
            ``False`` to silently skip unknown players (used by pure-Playoff
            where the roster is pre-populated).
    """
    for m in playoff_matches:
        s1, s2 = int(m.score[0]), int(m.score[1])
        team1_ids = [p.id for p in (m.team1 or [])]
        team2_ids = [p.id for p in (m.team2 or [])]

        for pid in team1_ids:
            if pid not in stats:
                if not create_missing:
                    continue
                stats[pid] = {
                    "rank": None,
                    "total_players": total,
                    "wins": 0,
                    "losses": 0,
                    "draws": 0,
                    "points_for": 0,
                    "points_against": 0,
                }
            stats[pid]["points_for"] += s1
            stats[pid]["points_against"] += s2

        for pid in team2_ids:
            if pid not in stats:
                if not create_missing:
                    continue
                stats[pid] = {
                    "rank": None,
                    "total_players": total,
                    "wins": 0,
                    "losses": 0,
                    "draws": 0,
                    "points_for": 0,
                    "points_against": 0,
                }
            stats[pid]["points_for"] += s2
            stats[pid]["points_against"] += s1

        if s1 > s2:
            for pid in team1_ids:
                if pid in stats:
                    stats[pid]["wins"] += 1
            for pid in team2_ids:
                if pid in stats:
                    stats[pid]["losses"] += 1
        elif s2 > s1:
            for pid in team2_ids:
                if pid in stats:
                    stats[pid]["wins"] += 1
            for pid in team1_ids:
                if pid in stats:
                    stats[pid]["losses"] += 1
        else:
            for pid in team1_ids + team2_ids:
                if pid in stats:
                    stats[pid]["draws"] += 1


def _winner_ids_and_label(t: object) -> tuple[set[str], str]:
    """Return ``(winner player ids, stage label)`` for a tournament object.

    The label is ``"Champion"`` for a single winner and ``"Winner"`` when
    several equal winners were decided.
    """
    from .helpers import tournament_winners  # noqa: PLC0415  (helpers imports state -> this module)

    winners = tournament_winners(t) or []
    ids = {p.id for team in winners for p in team}
    return ids, ("Winner" if len(winners) > 1 else "Champion")


def _apply_playoff_stages(
    stats: dict[str, dict],
    playoff_matches: list,
    champion_ids: set[str],
    total: int,
    *,
    create_missing: bool = True,
    winner_label: str = "Champion",
) -> None:
    """Compute and write ``playoff_stage`` / ``playoff_stage_rank`` into *stats*.

    Args:
        stats: Mutable per-player stats dict to update.
        playoff_matches: Scored Match objects from the playoff bracket.
        champion_ids: Set of player IDs that won the tournament.
        total: ``total_players`` value used when creating new stat entries.
        create_missing: When ``True``, players from *playoff_matches* that are
            absent from *stats* get a fresh zeroed entry.
    """
    playoff_stage = _compute_playoff_stage_by_player(playoff_matches, champion_ids, winner_label)
    for pid, stage_data in playoff_stage.items():
        if pid not in stats:
            if not create_missing:
                continue
            stats[pid] = {
                "rank": None,
                "total_players": total,
                "wins": 0,
                "losses": 0,
                "draws": 0,
                "points_for": 0,
                "points_against": 0,
            }
        stats[pid]["playoff_stage"] = stage_data["playoff_stage"]
        stats[pid]["playoff_stage_rank"] = stage_data["playoff_stage_rank"]


def extract_history_stats(t_data: dict) -> dict[str, dict]:
    """Build a per-player stats snapshot from a live tournament data dict.

    Supports Mexicano, Pozo, Group-Playoff and pure Playoff tournaments.
    Returns an empty dict on any error so callers can proceed safely.

    Args:
        t_data: The value stored in ``_tournaments[tid]``, containing at
            minimum ``"type"`` and ``"tournament"`` keys.

    Returns:
        Mapping of ``player_id`` → dict with keys
        ``rank``, ``total_players``, ``wins``, ``losses``, ``draws``,
        ``points_for``, ``points_against``, and optionally
        ``playoff_stage``, ``playoff_stage_rank`` when a playoff bracket
        is present.
    """
    t = t_data.get("tournament")
    t_type = t_data.get("type", "")
    stats: dict[str, dict] = {}
    if t is None:
        return stats
    try:
        if t_type in (TournamentType.MEXICANO, TournamentType.POZO, "mex-playoff"):
            board = t.leaderboard()
            active = [e for e in board if not e.get("removed")]
            total = len(active)
            for entry in active:
                stats[entry["player_id"]] = {
                    "rank": entry.get("rank"),
                    "total_players": total,
                    "wins": entry.get("wins", 0),
                    "losses": entry.get("losses", 0),
                    "draws": entry.get("draws", 0),
                    "points_for": int(entry.get("total_points", 0)),
                    "points_against": 0,
                }

            # A Pozo has no places before its first complete round: everyone would be first.
            if t_type == TournamentType.POZO and t.current_round - bool(t.pending_matches()) < 1:
                for row in stats.values():
                    row["rank"] = None
            # Finished: the place is the result, so the winners of the final are first.
            if t_type == TournamentType.POZO:
                for line in t.final_places():
                    for pid in line.player_ids:
                        if pid in stats:
                            stats[pid]["rank"] = line.place

            # When a Mexicano tournament transitions into a playoff bracket,
            # fold in playoff W/L/D, points, and stage information.
            if getattr(t, "playoff_bracket", None) is not None:
                mex_match_ids = {m.id for m in t.all_matches()}  # Pozo: the ladder matches
                playoff_matches = [m for m in _collect_all_completed_matches(t) if m.id not in mex_match_ids]
                _fold_playoff_match_stats(stats, playoff_matches, total)
                champion_ids, winner_label = _winner_ids_and_label(t)
                _apply_playoff_stages(stats, playoff_matches, champion_ids, total, winner_label=winner_label)
        elif t_type == TournamentType.GROUP_PLAYOFF:
            all_standings = t.group_standings()
            # The same cross-group order as the play-off selection; a group's own order is never changed.
            rows = t.recommend_playoff_participants()
            total = len(rows)
            for i, row in enumerate(rows):
                stats[row["player_id"]] = {
                    "rank": i + 1,
                    "total_players": total,
                    "wins": row.get("wins", 0),
                    "losses": row.get("losses", 0),
                    "draws": row.get("draws", 0),
                    "points_for": row.get("points_for", 0),
                    "points_against": row.get("points_against", 0),
                }
            # Until the event ends, the place is the one in the player's own group, as its table shows it.
            if t.phase != GPPhase.FINISHED:
                for grp_rows in all_standings.values():
                    for i, row in enumerate(grp_rows):
                        stats[row["player_id"]].update(rank=i + 1, total_players=len(grp_rows))

            # Group standings only include group-stage matches. Fold in
            # completed playoff matches so history W/L/D and points reflect
            # the full tournament path.
            group_match_ids = {
                m.id for grp in (getattr(t, "groups", []) or []) for m in (getattr(grp, "matches", []) or [])
            }
            playoff_matches = [m for m in _collect_all_completed_matches(t) if m.id not in group_match_ids]
            _fold_playoff_match_stats(stats, playoff_matches, total)
            champion_ids, winner_label = _winner_ids_and_label(t)
            _apply_playoff_stages(stats, playoff_matches, champion_ids, total, winner_label=winner_label)
        elif t_type == TournamentType.PLAYOFF:
            champion_ids, winner_label = _winner_ids_and_label(t)
            all_players = [p for team in getattr(t, "original_teams", []) for p in team]
            total = len(all_players)
            for p in all_players:
                stats[p.id] = {
                    "rank": 1 if p.id in champion_ids else None,
                    "total_players": total,
                    "wins": 0,
                    "losses": 0,
                    "draws": 0,
                    "points_for": 0,
                    "points_against": 0,
                }

            matches = _collect_all_completed_matches(t)
            _fold_playoff_match_stats(stats, matches, total, create_missing=False)
            _apply_playoff_stages(stats, matches, champion_ids, total, create_missing=False, winner_label=winner_label)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not extract history stats: %s", exc)

    # Expand composite team stats to individual members so that Player Hub
    # histories are keyed by real (per-person) PIDs, not synthetic team PIDs.
    team_roster: dict[str, list[str]] = getattr(t, "team_roster", None) or {}
    for team_pid, member_ids in team_roster.items():
        team_entry = stats.get(team_pid)
        if team_entry:
            for mid in member_ids:
                if mid not in stats:
                    stats[mid] = dict(team_entry)

    return stats


def _collect_all_completed_matches(t: object) -> list:
    """Gather all scored Match objects from any tournament type.

    Handles Mexicano (``t.all_matches()``), Group-Playoff
    (``t.groups[i].matches`` + ``t.playoff_bracket``), and pure Playoff
    (``t.all_matches()``).  Deduplicates by match id.

    Args:
        t: Tournament domain object.

    Returns:
        Deduplicated list of Match objects that have a recorded score.
    """
    raw: list = []
    for g in getattr(t, "groups", []):
        raw.extend(getattr(g, "matches", []))
    if hasattr(t, "all_matches"):
        raw.extend(t.all_matches())
    pb = getattr(t, "playoff_bracket", None)
    if pb is not None:
        # ``all_matches`` is a property on double-elim / Espejo brackets but
        # absent on single-elim; bracket_matches() normalises both.
        raw.extend(bracket_matches(pb))
    seen: set[str] = set()
    result: list = []
    for m in raw:
        if m.id not in seen and m.score is not None:
            seen.add(m.id)
            result.append(m)
    return result


def _playoff_stage_rank(round_label: str) -> int:
    """Return a sortable rank where smaller means deeper playoff achievement."""
    label = (round_label or "").strip()
    if label in {"Champion", "Winner"}:
        return 0
    if label == "Grand Final Reset":  # legacy: no longer created, may exist in old tournaments
        return 1
    if label in {"Grand Final", "Final"}:
        return 2
    if label in {"Semi-Final", THIRD_PLACE_LABEL}:
        return 3
    if label == "Quarter-Final":
        return 4
    if label.startswith("Round of "):
        try:
            size = int(label.removeprefix("Round of "))
        except ValueError:
            return 999
        return 100 + size
    if label.startswith("Winners R"):
        try:
            idx = int(label.removeprefix("Winners R"))
        except ValueError:
            return 999
        return 200 - idx
    if label.startswith("Losers R"):
        try:
            idx = int(label.removeprefix("Losers R"))
        except ValueError:
            return 999
        return 300 - idx
    return 999


def _compute_playoff_stage_by_player(
    matches: list, champion_ids: set[str], winner_label: str = "Champion"
) -> dict[str, dict[str, str | int]]:
    """Compute best playoff stage reached for each player id.

    Winners (*champion_ids*) are all tied at rank 0 under *winner_label*
    (``"Champion"`` for one winner, ``"Winner"`` for several equal winners).
    The winner of a 3rd-place match is labelled ``"3rd Place"`` (the loser keeps
    the semi-final stage).
    """
    best: dict[str, dict[str, str | int]] = {}
    for m in matches:
        label = str(getattr(m, "round_label", "") or "").strip()
        if not label:
            continue
        if label == THIRD_PLACE_LABEL:
            score = getattr(m, "score", None)
            if score is None or score[0] == score[1]:
                continue
            third_team = (getattr(m, "team1", None) or []) if score[0] > score[1] else (getattr(m, "team2", None) or [])
            for p in third_team:
                prev = best.get(p.id)
                if prev is None or int(prev["playoff_stage_rank"]) >= 3:
                    best[p.id] = {"playoff_stage": THIRD_PLACE_LABEL, "playoff_stage_rank": 3}
            continue
        rank = _playoff_stage_rank(label)
        for p in [*(getattr(m, "team1", None) or []), *(getattr(m, "team2", None) or [])]:
            pid = p.id
            prev = best.get(pid)
            if prev is None or rank < int(prev["playoff_stage_rank"]):
                best[pid] = {
                    "playoff_stage": label,
                    "playoff_stage_rank": rank,
                }

    for pid in champion_ids:
        best[pid] = {
            "playoff_stage": winner_label,
            "playoff_stage_rank": 0,
        }
    return best


def _expand_team_matches(
    matches: list,
    team_roster: dict[str, list[str]],
    team_member_names: dict[str, list[str]],
) -> list:
    """Expand composite team Players to individual members in matches.

    In team mode, each match side contains a single synthetic Player whose
    id is in ``team_roster``.  This helper replaces those synthetic entries
    with one lightweight player-like object per real member so that
    partner/rival stats are computed for individuals.

    When *team_roster* is empty the original list is returned unchanged.

    Args:
        matches: Scored match objects with ``.team1``, ``.team2``,
            ``.score``, and ``.id`` attributes.
        team_roster: Mapping of composite team PID → individual member PIDs.
        team_member_names: Mapping of composite team PID → individual member names.

    Returns:
        List of match-like ``SimpleNamespace`` objects (or the originals if
        no expansion is needed).
    """
    if not team_roster:
        return matches
    expanded: list = []
    for m in matches:
        new_team1: list = []
        for p in m.team1:
            if p.id in team_roster:
                member_ids = team_roster[p.id]
                member_names = team_member_names.get(p.id, [p.name] * len(member_ids))
                for mid, mname in zip(member_ids, member_names):
                    new_team1.append(SimpleNamespace(id=mid, name=mname))
            else:
                new_team1.append(p)
        new_team2: list = []
        for p in m.team2:
            if p.id in team_roster:
                member_ids = team_roster[p.id]
                member_names = team_member_names.get(p.id, [p.name] * len(member_ids))
                for mid, mname in zip(member_ids, member_names):
                    new_team2.append(SimpleNamespace(id=mid, name=mname))
            else:
                new_team2.append(p)
        expanded.append(SimpleNamespace(team1=new_team1, team2=new_team2, score=m.score, id=m.id))
    return expanded


def extract_partner_rival_stats(t_data: dict) -> dict[str, dict]:
    """Build per-player teammate and rival stats from completed matches.

    Returns the top-3 best teammates (highest win % when paired together)
    and top-3 toughest rivals (lowest own win % when facing them) for each
    player in the tournament.

    Args:
        t_data: Tournament state dict with a ``"tournament"`` key.

    Returns:
        Mapping of player_id → ``{"top_partners": [...], "top_rivals": [...]}``.
        Each list entry is
        ``{"id": str, "name": str, "games": int, "wins": int, "win_pct": int}``.
        Returns an empty dict on any error.
    """
    t = t_data.get("tournament")
    if t is None:
        return {}
    try:
        # Walkovers were never played: no teammate or rival to credit.
        matches = [m for m in _collect_all_completed_matches(t) if not getattr(m, "walkover", False)]
        # Expand composite team players to individual members so that
        # partner/rival stats reflect real per-person relationships.
        team_roster: dict[str, list[str]] = getattr(t, "team_roster", None) or {}
        team_member_names: dict[str, list[str]] = getattr(t, "team_member_names", None) or {}
        matches = _expand_team_matches(matches, team_roster, team_member_names)
        _zero = lambda: {"name": "", "games": 0, "wins": 0}  # noqa: E731
        partners: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(_zero))
        rivals: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(_zero))

        for m in matches:
            s1, s2 = m.score
            for my_team, opp_team, i_win in (
                (m.team1, m.team2, s1 > s2),
                (m.team2, m.team1, s2 > s1),
            ):
                for p in my_team:
                    for partner in my_team:
                        if partner.id == p.id:
                            continue
                        e = partners[p.id][partner.id]
                        e["name"] = partner.name
                        e["games"] += 1
                        if i_win:
                            e["wins"] += 1
                    for rival in opp_team:
                        e = rivals[p.id][rival.id]
                        e["name"] = rival.name
                        e["games"] += 1
                        if i_win:
                            e["wins"] += 1

        def _entries(stat_map: dict) -> list[dict]:
            return [
                {
                    "id": oid,
                    "name": v["name"],
                    "games": v["games"],
                    "wins": v["wins"],
                    "win_pct": round(v["wins"] / v["games"] * 100) if v["games"] > 0 else 0,
                }
                for oid, v in stat_map.items()
                if v["games"] > 0
            ]

        result: dict[str, dict] = {}
        for pid in set(partners) | set(rivals):
            all_partners = sorted(_entries(dict(partners[pid])), key=lambda e: (-e["games"], -e["wins"], e["name"]))
            all_rivals = sorted(_entries(dict(rivals[pid])), key=lambda e: (-e["games"], -e["wins"], e["name"]))
            top_partners = sorted(
                all_partners,
                key=lambda e: (-e["win_pct"], -e["wins"], -e["games"]),
            )[:3]
            top_rivals = sorted(all_rivals, key=lambda e: (e["win_pct"], -e["games"]))[:3]
            result[pid] = {
                "top_partners": top_partners,
                "top_rivals": top_rivals,
                "all_partners": all_partners,
                "all_rivals": all_rivals,
            }
        return result
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not extract partner/rival stats: %s", exc)
        return {}


def upsert_live_stats(
    tournament_id: str,
    t_data: dict,
) -> None:
    """Write or update in-progress stats for linked Player Hub profiles.

    Called when a round completes (all current-round matches scored) so
    that players see their W/L/D progress in the Hub while the tournament
    is still running.  Only players who have linked a Hub profile get rows.

    In-progress rows use ``finished_at = ''`` (empty string) to distinguish
    them from real finished rows.  The existing primary key
    ``(profile_id, entity_type, entity_id)`` ensures each player has at most
    one row per tournament, and ``INSERT OR REPLACE`` overwrites the previous
    snapshot on every round completion.

    Args:
        tournament_id: The tournament whose stats should be snapshot.
        t_data: The value stored in ``_tournaments[tid]``.
    """
    entity_name = t_data.get("name", "")
    sport = t_data.get("sport", Sport.PADEL)
    ps = extract_history_stats(t_data)
    if not ps:
        return
    try:
        with get_db() as conn:
            linked = conn.execute(
                "SELECT profile_id, player_id, player_name"
                " FROM player_secrets"
                " WHERE tournament_id = ? AND profile_id IS NOT NULL AND finished_at IS NULL",
                (tournament_id,),
            ).fetchall()
            if not linked:
                return
            conn.executemany(
                """INSERT OR REPLACE INTO player_history
                   (profile_id, entity_type, entity_id, entity_name,
                    player_id, player_name, finished_at,
                    rank, total_players, wins, losses, draws, points_for, points_against,
                    sport, top_partners, top_rivals, all_partners, all_rivals,
                    playoff_stage, playoff_stage_rank)
                   VALUES (?, 'tournament', ?, ?, ?, ?, '',
                           ?, ?, ?, ?, ?, ?, ?,
                           ?, '[]', '[]', '[]', '[]', ?, ?)""",
                [
                    (
                        row["profile_id"],
                        tournament_id,
                        entity_name,
                        row["player_id"],
                        row["player_name"],
                        ps.get(row["player_id"], {}).get("rank"),
                        ps.get(row["player_id"], {}).get("total_players"),
                        ps.get(row["player_id"], {}).get("wins", 0),
                        ps.get(row["player_id"], {}).get("losses", 0),
                        ps.get(row["player_id"], {}).get("draws", 0),
                        ps.get(row["player_id"], {}).get("points_for", 0),
                        ps.get(row["player_id"], {}).get("points_against", 0),
                        sport,
                        ps.get(row["player_id"], {}).get("playoff_stage"),
                        ps.get(row["player_id"], {}).get("playoff_stage_rank"),
                    )
                    for row in linked
                ],
            )
    except sqlite3.Error as exc:
        logger.warning("Could not upsert live stats for %s: %s", tournament_id, exc)


def delete_secrets_for_tournament(
    tournament_id: str,
    *,
    entity_name: str = "",
    player_stats: dict[str, dict] | None = None,
    sport: str = Sport.PADEL,
    partner_rival_stats: dict[str, dict] | None = None,
    club_id: str | None = None,
    community_id: str = "open",
) -> None:
    """Mark tournament player secrets as finished and persist durable history.

    Every participant — linked to a Hub profile or not — is written to
    ``player_history`` (``profile_id`` is nullable there) so the record
    survives the 360-day ``player_secrets`` purge and even tournament deletion.
    An unlinked row's ``profile_id`` fills in later, in place, when the player
    claims or links it (see ``merge_ghost_into_profile`` /
    ``resolve_participation_claim``). The ``player_secrets`` rows are also
    preserved (with ``finished_at`` and snapshots) so the admin Players panel
    can still show participants after a tournament ends.

    Args:
        tournament_id: The tournament whose secrets should be purged.
        entity_name: Human-readable tournament name stored in the history row
            so it survives after the tournament itself is deleted.
        player_stats: Optional per-player stats snapshot produced by
            ``extract_history_stats``.  When provided, rank/W/L/D/points are
            persisted alongside the history row.
        sport: Sport string (``"padel"`` or ``"tennis"``) stored in the row.
        partner_rival_stats: Optional per-player partner/rival snapshot
            produced by ``extract_partner_rival_stats``.
        club_id: The tournament's club, denormalized onto the history row so
            an unlinked participant stays scope-checkable (find-by-name) even
            after the tournament row itself is gone.
        community_id: The tournament's community, same reason as ``club_id``.
    """
    from datetime import datetime, timezone

    finished_at = datetime.now(timezone.utc).isoformat()
    ps = player_stats or {}
    pr = partner_rival_stats or {}
    try:
        with get_db() as conn:
            participants = conn.execute(
                "SELECT profile_id, player_id, player_name FROM player_secrets WHERE tournament_id = ?",
                (tournament_id,),
            ).fetchall()
            if participants:
                # INSERT OR REPLACE rewrites the row: a player missing from the snapshot keeps the stored result.
                stored = {
                    r["player_id"]: dict(r)
                    for r in conn.execute(
                        "SELECT player_id, playoff_stage, playoff_stage_rank FROM player_history"
                        " WHERE entity_type = 'tournament' AND entity_id = ?",
                        (tournament_id,),
                    ).fetchall()
                }
                results = {
                    row["player_id"]: ps.get(row["player_id"]) or stored.get(row["player_id"], {})
                    for row in participants
                }
                conn.executemany(
                    """INSERT OR REPLACE INTO player_history
                       (profile_id, entity_type, entity_id, entity_name,
                        player_id, player_name, finished_at,
                        rank, total_players, wins, losses, draws, points_for, points_against,
                        sport, top_partners, top_rivals, all_partners, all_rivals,
                        club_id, community_id, playoff_stage, playoff_stage_rank)
                       VALUES (?, 'tournament', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            row["profile_id"],
                            tournament_id,
                            entity_name,
                            row["player_id"],
                            row["player_name"],
                            finished_at,
                            ps.get(row["player_id"], {}).get("rank"),
                            ps.get(row["player_id"], {}).get("total_players"),
                            ps.get(row["player_id"], {}).get("wins", 0),
                            ps.get(row["player_id"], {}).get("losses", 0),
                            ps.get(row["player_id"], {}).get("draws", 0),
                            ps.get(row["player_id"], {}).get("points_for", 0),
                            ps.get(row["player_id"], {}).get("points_against", 0),
                            sport,
                            json.dumps(pr.get(row["player_id"], {}).get("top_partners", [])),
                            json.dumps(pr.get(row["player_id"], {}).get("top_rivals", [])),
                            json.dumps(pr.get(row["player_id"], {}).get("all_partners", [])),
                            json.dumps(pr.get(row["player_id"], {}).get("all_rivals", [])),
                            club_id,
                            community_id,
                            results[row["player_id"]].get("playoff_stage"),
                            results[row["player_id"]].get("playoff_stage_rank"),
                        )
                        for row in participants
                    ],
                )
            # Stamp finished metadata for every player_secrets row so both linked
            # and unlinked participants remain visible in organizer views.
            rows = conn.execute(
                "SELECT player_id FROM player_secrets WHERE tournament_id = ?",
                (tournament_id,),
            ).fetchall()
            if rows:
                conn.executemany(
                    """UPDATE player_secrets
                       SET finished_at            = ?,
                           tournament_name        = ?,
                           finished_sport         = ?,
                           finished_stats         = ?,
                           finished_top_partners  = ?,
                           finished_top_rivals    = ?,
                           finished_all_partners  = ?,
                           finished_all_rivals    = ?
                       WHERE tournament_id = ? AND player_id = ?""",
                    [
                        (
                            finished_at,
                            entity_name,
                            sport,
                            json.dumps(ps.get(row["player_id"], {})),
                            json.dumps(pr.get(row["player_id"], {}).get("top_partners", [])),
                            json.dumps(pr.get(row["player_id"], {}).get("top_rivals", [])),
                            json.dumps(pr.get(row["player_id"], {}).get("all_partners", [])),
                            json.dumps(pr.get(row["player_id"], {}).get("all_rivals", [])),
                            tournament_id,
                            row["player_id"],
                        )
                        for row in rows
                    ],
                )
    except sqlite3.Error as exc:
        logger.warning("Could not delete player secrets for %s: %s", tournament_id, exc)
    finally:
        invalidate_secrets_cache(tournament_id)


def store_playoff_results(tournament_id: str, player_stats: dict[str, dict]) -> None:
    """Fill in the play-off result on a tournament's history rows, leaving the other columns alone.

    For a tournament about to be deleted: rows written before the result was stored
    (and no longer backed by ``player_secrets``) can only take it from the live data.
    Errors are logged, never raised, so the delete goes on.
    """
    params = [
        (s["playoff_stage"], s.get("playoff_stage_rank"), tournament_id, player_id)
        for player_id, s in player_stats.items()
        if s.get("playoff_stage")
    ]
    if not params:
        return
    try:
        with get_db() as conn:
            conn.executemany(
                "UPDATE player_history SET playoff_stage = ?, playoff_stage_rank = ?"
                " WHERE entity_type = 'tournament' AND entity_id = ? AND player_id = ?",
                params,
            )
    except sqlite3.Error as exc:
        logger.warning("Could not store play-off results for %s: %s", tournament_id, exc)


SECRET_RETENTION_DAYS = 360


def purge_expired_secrets() -> None:
    """Delete finished player secrets older than ``SECRET_RETENTION_DAYS``.

    Called once on startup.  Secrets are preserved for 360 days after a
    tournament finishes so that unregistered players can still create a
    Player Hub profile and have their history backfilled.
    """
    from datetime import datetime, timezone

    cutoff = datetime.now(timezone.utc).isoformat()
    try:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM player_secrets WHERE finished_at IS NOT NULL AND finished_at < datetime(?, ?)",
                (cutoff, f"-{SECRET_RETENTION_DAYS} days"),
            )
        _clear_all_secrets_caches()
    except sqlite3.Error as exc:
        logger.warning("Could not purge expired player secrets: %s", exc)


def regenerate_secret(tournament_id: str, player_id: str) -> PlayerSecret | None:
    """Regenerate passphrase and token for a single player.

    Returns the new ``PlayerSecret`` or ``None`` if the row does not exist.
    """
    from ..tournaments.player_secrets import generate_passphrase, generate_token

    new = PlayerSecret(passphrase=generate_passphrase(), token=generate_token())
    with get_db() as conn:
        cur = conn.execute(
            """
            UPDATE player_secrets SET passphrase = ?, token = ?
            WHERE tournament_id = ? AND player_id = ?
            """,
            (new.passphrase, new.token, tournament_id, player_id),
        )
        if cur.rowcount == 0:
            return None
    invalidate_secrets_cache(tournament_id)
    return new


# ────────────────────────────────────────────────────────────────────────────
# Read / lookup helpers
# ────────────────────────────────────────────────────────────────────────────


def add_player_secret(
    tournament_id: str,
    player_id: str,
    player_name: str,
    passphrase: str,
    token: str,
) -> None:
    """Insert a single player's secret into the player_secrets table.

    Args:
        tournament_id: The tournament the player belongs to.
        player_id: Unique player hex ID.
        player_name: Display name.
        passphrase: Human-readable passphrase.
        token: URL token for QR-code login.
    """
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO player_secrets (tournament_id, player_id, player_name, passphrase, token, contact)
            VALUES (?, ?, ?, ?, ?, '')
            ON CONFLICT(tournament_id, player_id) DO UPDATE SET
                passphrase  = excluded.passphrase,
                token       = excluded.token,
                player_name = excluded.player_name
            """,
            (tournament_id, player_id, player_name, passphrase, token),
        )
    invalidate_secrets_cache(tournament_id)


def remove_player_secret(tournament_id: str, player_id: str) -> bool:
    """Delete a single player's secret row.

    Returns:
        True if a row was deleted, False if it did not exist.
    """
    with get_db() as conn:
        cur = conn.execute(
            "DELETE FROM player_secrets WHERE tournament_id = ? AND player_id = ?",
            (tournament_id, player_id),
        )
    invalidate_secrets_cache(tournament_id)
    return cur.rowcount > 0


def get_secrets_for_tournament(tournament_id: str) -> dict[str, dict]:
    """Return all secrets for a tournament as ``{player_id: {name, passphrase, token, contact, email, profile_id, lang}}``.

    Results are cached in memory; the cache is invalidated by any write
    operation on the same tournament's secrets.
    """
    cached = _secrets_cache.get(tournament_id)
    if cached is not None:
        return cached
    try:
        with get_db() as conn:
            # ``finished_at`` is set when the tournament ends (see
            # ``delete_secrets_for_tournament``) but the rows are preserved on
            # purpose so organizer-side surfaces (admin Player Codes panel,
            # bulk emails, QR/regenerate endpoints) keep working after the
            # tournament finishes. Do not filter on it here.
            rows = conn.execute(
                "SELECT player_id, player_name, passphrase, token, contact, email, profile_id, lang"
                " FROM player_secrets WHERE tournament_id = ?",
                (tournament_id,),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("Could not load secrets for %s: %s", tournament_id, exc)
        return {}
    result = {
        row["player_id"]: {
            "name": row["player_name"],
            "passphrase": row["passphrase"],
            "token": row["token"],
            "contact": row["contact"] or "",
            "email": row["email"] if "email" in row.keys() else "",
            "profile_id": row["profile_id"] if "profile_id" in row.keys() else None,
            "lang": row["lang"] if "lang" in row.keys() else "en",
        }
        for row in rows
    }
    _secrets_cache[tournament_id] = result
    return result


def update_contact(tournament_id: str, player_id: str, contact: str) -> bool:
    """Update the contact string for a single player.

    Args:
        tournament_id: The tournament ID.
        player_id: The player ID.
        contact: New contact value (may be empty).

    Returns:
        ``True`` if the row was found and updated, ``False`` otherwise.
    """
    try:
        with get_db() as conn:
            cur = conn.execute(
                "UPDATE player_secrets SET contact = ? WHERE tournament_id = ? AND player_id = ?",
                (contact, tournament_id, player_id),
            )
            return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("Could not update contact for %s/%s: %s", tournament_id, player_id, exc)
        return False
    finally:
        invalidate_secrets_cache(tournament_id)


def update_lang(tournament_id: str, player_id: str, lang: str) -> bool:
    """Update the email language preference for a single player.

    Args:
        tournament_id: The tournament ID.
        player_id: The player ID.
        lang: New language code (``"en"`` or ``"es"``).

    Returns:
        ``True`` if the row was found and updated, ``False`` otherwise.
    """
    try:
        with get_db() as conn:
            cur = conn.execute(
                "UPDATE player_secrets SET lang = ? WHERE tournament_id = ? AND player_id = ?",
                (lang, tournament_id, player_id),
            )
            return cur.rowcount > 0
    except sqlite3.Error as exc:
        logger.warning("Could not update lang for %s/%s: %s", tournament_id, player_id, exc)
        return False
    finally:
        invalidate_secrets_cache(tournament_id)


def update_email(tournament_id: str, player_id: str, email: str) -> dict:
    """Update the email address for a single player and auto-link a Player Hub profile.

    If the email matches an existing ``player_profiles`` row the ``profile_id``
    is set on the secret so the tournament appears in that player's Player Hub
    immediately.  When the email is empty or matches no profile the
    ``profile_id`` is cleared (unlinked).

    Args:
        tournament_id: The tournament ID.
        player_id: The player ID.
        email: New email address (may be empty to clear).

    Returns:
        Dict with keys ``updated`` (bool) and ``profile_linked`` (bool).
    """
    try:
        with get_db() as conn:
            profile_id: str | None = None
            profile_name: str | None = None
            profile_contact: str | None = None
            if email:
                row = conn.execute(
                    """
                                        SELECT id, name, contact
                                            FROM player_profiles
                                         WHERE LOWER(email) = LOWER(?)
                                             AND email_verified_at IS NOT NULL
                                        """,
                    (email,),
                ).fetchone()
                if row:
                    profile_id = row["id"]
                    profile_name = row["name"]
                    profile_contact = row["contact"]
            if profile_id is not None:
                cur = conn.execute(
                    """
                    UPDATE player_secrets
                    SET email = ?, profile_id = ?, player_name = ?, contact = ?
                    WHERE tournament_id = ? AND player_id = ?
                    """,
                    (email, profile_id, profile_name, profile_contact, tournament_id, player_id),
                )
            else:
                cur = conn.execute(
                    "UPDATE player_secrets SET email = ?, profile_id = ? WHERE tournament_id = ? AND player_id = ?",
                    (email, profile_id, tournament_id, player_id),
                )
            return {
                "updated": cur.rowcount > 0,
                "profile_linked": profile_id is not None,
                "player_name": profile_name,
                "contact": profile_contact,
            }
    except sqlite3.Error as exc:
        logger.warning("Could not update email for %s/%s: %s", tournament_id, player_id, exc)
        return {"updated": False, "profile_linked": False, "player_name": None, "contact": None}
    finally:
        invalidate_secrets_cache(tournament_id)


def get_contacts_for_tournament(tournament_id: str) -> dict[str, str]:
    """Return a ``{player_id: contact}`` mapping for all players in a tournament.

    Results are cached in memory; the cache is invalidated by any write
    operation on the same tournament's secrets.
    """
    cached = _contacts_cache.get(tournament_id)
    if cached is not None:
        return cached
    try:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT player_id, contact FROM player_secrets WHERE tournament_id = ?",
                (tournament_id,),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("Could not load contacts for %s: %s", tournament_id, exc)
        return {}
    result = {row["player_id"]: row["contact"] or "" for row in rows}
    _contacts_cache[tournament_id] = result
    return result


def lookup_by_passphrase(tournament_id: str, passphrase: str) -> dict | None:
    """Find a player by passphrase within a tournament.

    Returns ``{"player_id": ..., "player_name": ...}`` or ``None``.
    Checks both direct tournament secrets and the global profile passphrase
    (unified auth fallback for players who linked via Player Hub).
    """
    try:
        with get_db() as conn:
            # Direct match: the player's tournament-specific passphrase
            row = conn.execute(
                "SELECT player_id, player_name FROM player_secrets WHERE tournament_id = ? AND passphrase = ?",
                (tournament_id, passphrase),
            ).fetchone()
            if row is not None:
                return {"player_id": row["player_id"], "player_name": row["player_name"]}

            # Global passphrase fallback: passphrase belongs to a profile and
            # that profile has a linked row in player_secrets for this tournament.
            profile_row = conn.execute(
                "SELECT id FROM player_profiles WHERE passphrase = ?",
                (passphrase,),
            ).fetchone()
            if profile_row is None:
                return None

            linked_row = conn.execute(
                "SELECT player_id, player_name FROM player_secrets WHERE tournament_id = ? AND profile_id = ?",
                (tournament_id, profile_row["id"]),
            ).fetchone()
            if linked_row is None:
                return None
            return {"player_id": linked_row["player_id"], "player_name": linked_row["player_name"]}
    except sqlite3.Error as exc:
        logger.warning("Passphrase lookup failed for %s: %s", tournament_id, exc)
        return None


def lookup_registrant_by_passphrase(registration_id: str, passphrase: str) -> dict | None:
    """Find a registrant in a lobby by passphrase.

    Checks both the registrant's own passphrase and the global profile
    passphrase (unified auth fallback for players who linked via Player Hub).

    Returns ``{"player_id", "player_name", "passphrase", "token", "answers", "registered_at"}``
    or ``None`` if not found.
    """
    try:
        with get_db() as conn:
            # Direct match: the registrant's own passphrase
            row = conn.execute(
                "SELECT player_id, player_name, passphrase, token, answers, registered_at"
                " FROM registrants WHERE registration_id = ? AND passphrase = ?",
                (registration_id, passphrase),
            ).fetchone()

            # Global passphrase fallback: passphrase belongs to a profile and
            # that profile has a linked registrant row in this lobby.
            if row is None:
                profile_row = conn.execute(
                    "SELECT id FROM player_profiles WHERE passphrase = ?",
                    (passphrase,),
                ).fetchone()
                if profile_row is not None:
                    row = conn.execute(
                        "SELECT player_id, player_name, passphrase, token, answers, registered_at"
                        " FROM registrants WHERE registration_id = ? AND profile_id = ?",
                        (registration_id, profile_row["id"]),
                    ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("Registrant passphrase lookup failed for %s: %s", registration_id, exc)
        return None
    if row is None:
        return None
    import json as _json

    answers: dict = {}
    if row["answers"]:
        try:
            answers = _json.loads(row["answers"])
        except (json.JSONDecodeError, ValueError):
            pass
    return {
        "player_id": row["player_id"],
        "player_name": row["player_name"],
        "passphrase": row["passphrase"],
        "token": row["token"],
        "answers": answers,
        "registered_at": row["registered_at"],
    }


def lookup_registrant_by_token(registration_id: str, token: str) -> dict | None:
    """Find a registrant in a lobby by their unique token.

    Returns ``{"player_id", "player_name", "passphrase", "token", "answers", "registered_at"}``
    or ``None`` if not found.
    """
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT player_id, player_name, passphrase, token, answers, registered_at"
                " FROM registrants WHERE registration_id = ? AND token = ?",
                (registration_id, token),
            ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("Registrant token lookup failed for %s: %s", registration_id, exc)
        return None
    if row is None:
        return None
    import json as _json

    answers: dict = {}
    if row["answers"]:
        try:
            answers = _json.loads(row["answers"])
        except (json.JSONDecodeError, ValueError):
            pass
    return {
        "player_id": row["player_id"],
        "player_name": row["player_name"],
        "passphrase": row["passphrase"],
        "token": row["token"],
        "answers": answers,
        "registered_at": row["registered_at"],
    }


def lookup_by_token(token: str) -> dict | None:
    """Find a player by their unique URL token (used for QR code auth).

    Returns ``{"tournament_id": ..., "player_id": ..., "player_name": ...}`` or ``None``.
    """
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT tournament_id, player_id, player_name FROM player_secrets WHERE token = ?",
                (token,),
            ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("Token lookup failed: %s", exc)
        return None
    if row is None:
        return None
    return {
        "tournament_id": row["tournament_id"],
        "player_id": row["player_id"],
        "player_name": row["player_name"],
    }


def lookup_profile_by_passphrase(passphrase: str) -> dict | None:
    """Look up a Player Hub profile by its global passphrase.

    Also handles the case where a player uses their tournament passphrase
    (from ``player_secrets``) to log in, provided that ``player_secrets``
    row is linked to a non-ghost profile.

    Returns ``{"id": ..., "name": ..., "email": ..., "created_at": ...}`` or ``None``.
    """
    try:
        with get_db() as conn:
            row = conn.execute(
                """
                SELECT id, passphrase, name, email, email_verified_at, contact, created_at
                  FROM player_profiles
                 WHERE passphrase = ?
                """,
                (passphrase,),
            ).fetchone()
            if row is not None:
                return dict(row)

            # Fallback: tournament participant passphrase linked to a real (non-ghost) profile.
            secret_row = conn.execute(
                """
                SELECT pp.id, pp.passphrase, pp.name, pp.email,
                       pp.email_verified_at, pp.contact, pp.created_at
                  FROM player_secrets ps
                  JOIN player_profiles pp ON pp.id = ps.profile_id
                 WHERE ps.passphrase = ? AND pp.is_ghost = 0
                 LIMIT 1
                """,
                (passphrase,),
            ).fetchone()
            if secret_row is not None:
                return dict(secret_row)

            # Fallback: lobby registrant passphrase linked to a real (non-ghost) profile.
            registrant_row = conn.execute(
                """
                SELECT pp.id, pp.passphrase, pp.name, pp.email,
                       pp.email_verified_at, pp.contact, pp.created_at
                  FROM registrants r
                  JOIN player_profiles pp ON pp.id = r.profile_id
                 WHERE r.passphrase = ? AND pp.is_ghost = 0
                 LIMIT 1
                """,
                (passphrase,),
            ).fetchone()
            if registrant_row is not None:
                return dict(registrant_row)
    except sqlite3.Error as exc:
        logger.warning("Profile passphrase lookup failed: %s", exc)
        return None
    return None


def resolve_passphrase(passphrase: str) -> dict:
    """Resolve a passphrase against hub profiles, tournaments, and registrations.

    Returns a dict with ``"type"`` being one of:
    - ``"profile"`` — passphrase belongs to a Player Hub profile.
    - ``"participation"`` — passphrase found in tournament or registration participations
      (but no hub profile exists). Includes ``"matches"`` list.
    - ``"not_found"`` — passphrase not recognised anywhere.
    """
    try:
        with get_db() as conn:
            # 1. Check hub profiles first
            profile_row = conn.execute(
                "SELECT id FROM player_profiles WHERE passphrase = ?",
                (passphrase,),
            ).fetchone()
            if profile_row is not None:
                return {"type": "profile"}

            # 1b. Participant/registrant passphrase linked to a real (non-ghost) hub profile
            # also resolves as a profile login (mirrors the TV-side fallback in
            # ``lookup_by_passphrase`` that lets users authenticate to a tournament
            # using their hub passphrase even when it differs from the participant code).
            linked_profile_row = conn.execute(
                """
                SELECT 1
                  FROM player_secrets ps
                  JOIN player_profiles pp ON pp.id = ps.profile_id
                 WHERE ps.passphrase = ? AND pp.is_ghost = 0
                 UNION ALL
                SELECT 1
                  FROM registrants r
                  JOIN player_profiles pp ON pp.id = r.profile_id
                 WHERE r.passphrase = ? AND pp.is_ghost = 0
                 LIMIT 1
                """,
                (passphrase, passphrase),
            ).fetchone()
            if linked_profile_row is not None:
                return {"type": "profile"}

            # 2. Check tournament participations
            matches: list[dict] = []
            tournament_rows = conn.execute(
                """
                SELECT ps.tournament_id, ps.player_id, ps.player_name, t.name AS tournament_name
                FROM player_secrets ps
                JOIN tournaments t ON t.id = ps.tournament_id
                WHERE ps.passphrase = ?
                """,
                (passphrase,),
            ).fetchall()
            for row in tournament_rows:
                matches.append(
                    {
                        "entity_type": EntityType.TOURNAMENT,
                        "entity_id": row["tournament_id"],
                        "entity_name": row["tournament_name"],
                        "player_name": row["player_name"],
                    }
                )

            # 3. Check registration participations
            registration_rows = conn.execute(
                """
                SELECT r.registration_id, r.player_id, r.player_name, reg.name AS registration_name
                FROM registrants r
                JOIN registrations reg ON reg.id = r.registration_id
                WHERE r.passphrase = ?
                """,
                (passphrase,),
            ).fetchall()
            for row in registration_rows:
                matches.append(
                    {
                        "entity_type": EntityType.REGISTRATION,
                        "entity_id": row["registration_id"],
                        "entity_name": row["registration_name"],
                        "player_name": row["player_name"],
                    }
                )

            if matches:
                return {"type": "participation", "matches": matches}

            return {"type": "not_found"}
    except sqlite3.Error as exc:
        logger.warning("Passphrase resolve failed: %s", exc)
        return {"type": "not_found"}
