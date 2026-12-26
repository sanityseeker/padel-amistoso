"""
Group‑stage logic.

Supports variable number of players and groups.

Two match-generation modes:
  * **team_mode** (fixed teams) — ``generate_round_robin()`` creates all
    round-robin matches at once (fast, few matches).
  * **individual mode** — ``generate_next_round()`` creates one round at a
    time, rotating partnerships towards new ones, and opponents are selected by
    similar cumulative score (Mexicano-style).  The number of rounds until
    every partnership was used is not fixed.
"""

from __future__ import annotations

import itertools
import random
import string
from collections import defaultdict
from typing import TYPE_CHECKING

from ..models import Court, GroupStanding, Match, MatchStatus, Player
from . import pairing as pairing_mod
from .set_format import games_from_sets, match_decider
from .tiebreak import TieRule, rank_ids, side_result

if TYPE_CHECKING:
    from .court_preferences import CourtPlan


def _schedule_round_robin(players: list) -> list[list[tuple]]:
    """Schedule all-play-all matches using the polygon rotation method.

    Assigns every entry exactly one match per round (or a sit-out when the
    number of entries is odd).

    Args:
        players: Ordered list of participants.  May contain any hashable value;
            ``None`` is used internally as a bye placeholder.

    Returns:
        A list of rounds.  Each round is a list of ``(a, b)`` tuples where
        ``a`` and ``b`` are elements from *players*.  Bye matches are omitted.
    """
    n = len(players)
    has_bye = n % 2 == 1
    items: list = list(players) + ([None] if has_bye else [])
    total = len(items)

    rounds: list[list[tuple]] = []
    for _ in range(total - 1):
        round_pairs: list[tuple] = []
        for i in range(total // 2):
            a = items[i]
            b = items[total - 1 - i]
            if a is not None and b is not None:
                round_pairs.append((a, b))
        rounds.append(round_pairs)
        # Keep items[0] fixed; rotate items[1:] by moving the last element forward.
        items = [items[0]] + [items[-1]] + items[1:-1]

    return rounds


class Group:
    """One group of players playing a round-robin."""

    def __init__(self, name: str, players: list[Player], team_mode: bool = False):
        self.name = name
        self.players = list(players)
        self.team_mode = team_mode
        self.matches: list[Match] = []
        self._standings_cache: list[GroupStanding] | None = None

        # Partnership / opponent tracking for round-by-round generation.
        self._partner_history: dict[str, dict[str, int]] = pairing_mod.make_history(self.players)
        self._opponent_history: dict[str, dict[str, int]] = pairing_mod.make_history(self.players)
        self._used_partnerships: set[frozenset[str]] = set()
        self._round_count: int = 0
        self._sit_out_counts: dict[str, int] = {p.id: 0 for p in self.players}
        self._all_partnerships: set[frozenset[str]] = {
            frozenset([a.id, b.id]) for a, b in itertools.combinations(self.players, 2)
        }
        # Entries that withdrew but stay in ``players`` (their standings row
        # and played matches are kept).  Rotating-partner groups never pair
        # them again; every group sorts them last and never advances them.
        self.withdrawn_ids: set[str] = set()
        # How rows level on wins are ordered; the owning tournament may override it.
        self.tie_rule: TieRule = TieRule.HEAD_TO_HEAD

    def __getstate__(self) -> dict:
        return self.__dict__.copy()

    def __setstate__(self, state: dict) -> None:
        # Groups pickled before withdrawals existed.
        state.setdefault("withdrawn_ids", set())
        # Groups pickled before head-to-head keep their order; the tournament decides.
        state.setdefault("tie_rule", TieRule.DIFFERENCE)
        self.__dict__.update(state)

    @property
    def active_players(self) -> list[Player]:
        """Players who have not withdrawn, in group order."""
        withdrawn = self.withdrawn_ids
        return [p for p in self.players if p.id not in withdrawn]

    # ------------------------------------------------------------------ #
    # Match generation
    # ------------------------------------------------------------------ #

    def generate_round_robin(self) -> list[Match]:
        """
        Generate all‑play‑all matches.

        Padel is 2v2, so we generate all possible *team pairings* from the
        group's player pool.  With N players we form every unique pair of
        pairs (teams) ensuring no player appears on both sides.
        """
        players = self.players
        matches: list[Match] = []

        if self.team_mode:
            # Fixed-team mode: use round-robin scheduling so every team plays
            # exactly once per round.  This lets organizers run matches in order.
            for round_idx, pairs in enumerate(_schedule_round_robin(players), start=1):
                for t1, t2 in pairs:
                    matches.append(
                        Match(
                            team1=[t1],
                            team2=[t2],
                            round_number=round_idx,
                            round_label=f"Group {self.name} R{round_idx}",
                        )
                    )
        else:
            # All 2‑player combinations (possible teams)
            teams = list(itertools.combinations(players, 2))
            seen: set[frozenset] = set()

            for i, t1 in enumerate(teams):
                for t2 in teams[i + 1 :]:
                    # No overlapping players
                    if set(t1) & set(t2):
                        continue
                    key = frozenset([frozenset(t1), frozenset(t2)])
                    if key in seen:
                        continue
                    seen.add(key)
                    matches.append(
                        Match(
                            team1=list(t1),
                            team2=list(t2),
                            round_label=f"Group {self.name}",
                        )
                    )
            random.shuffle(matches)
        self.matches = matches
        self._standings_cache = None
        return matches

    def generate_next_round(self) -> list[Match]:
        """Generate one round of matches using Mexicano-style pairing.

        Each round:
          1. Rank players by cumulative score.
          2. Choose sit-outs if the group size isn't divisible by 4.
          3. Form groups of 4 from the remaining players.
          4. Use ``best_2v2_split`` to pick the most balanced 2v2
             pairing within each group, minimising score imbalance
             first and partner/opponent repeats second.

        Returns an empty list when all C(N, 2) partnerships have been
        covered.  Withdrawn players (``withdrawn_ids``) are never paired.
        When no match can be formed the round counter is not advanced.
        """
        if self.team_mode:
            raise RuntimeError("Use generate_round_robin() for team mode")

        if not self.has_more_rounds:
            return []

        # Current per-player scores from standings.
        scores: dict[str, float] = {p.id: 0.0 for p in self.players}
        for row in self.standings():
            scores[row.player.id] = float(row.points_for)

        ranked = sorted(self.active_players, key=lambda p: -scores[p.id])

        # Sit-outs (group size not divisible by 4).
        num_sit = len(ranked) % 4
        if num_sit:
            sitting = pairing_mod.choose_sit_outs(ranked, self._sit_out_counts, num_sit)
            for p in sitting:
                self._sit_out_counts[p.id] += 1
            sitting_ids = {p.id for p in sitting}
            playing = [p for p in ranked if p.id not in sitting_ids]
        else:
            playing = ranked

        # Form groups of 4 and pick best 2v2 splits.
        groups = [playing[i : i + 4] for i in range(0, len(playing), 4) if len(playing[i : i + 4]) == 4]
        if not groups:
            return []
        self._round_count += 1
        new_matches: list[Match] = []
        for group in groups:
            t1, t2 = pairing_mod.best_2v2_split(
                group,
                scores,
                self._partner_history,
                self._opponent_history,
            )
            m = Match(
                team1=t1,
                team2=t2,
                round_number=self._round_count,
                round_label=f"Group {self.name} R{self._round_count}",
            )
            new_matches.append(m)

            for team in [t1, t2]:
                if len(team) == 2:
                    self._used_partnerships.add(frozenset([team[0].id, team[1].id]))
            pairing_mod.update_history(t1, t2, self._partner_history, self._opponent_history)

        self.matches.extend(new_matches)
        self._standings_cache = None
        return new_matches

    @property
    def has_more_rounds(self) -> bool:
        """Whether there are still uncovered partnerships among active players.

        False once fewer than four players are active: no 2v2 match can be formed.
        """
        if self.team_mode:
            return False
        if len(self.active_players) < 4:
            return False
        return bool(self._all_partnerships - self._used_partnerships)

    # ------------------------------------------------------------------ #
    # Player management
    # ------------------------------------------------------------------ #

    def add_player(self, player: Player) -> list[Match]:
        """Add a new player to this group mid-tournament.

        For **team mode** (round-robin), immediately generates match stubs
        between the new player and every existing group member and appends them
        to ``self.matches``.  Returns the list of newly created matches so the
        caller can assign courts if needed.

        For **individual mode**, only updates the internal tracking structures
        (partner/opponent history, sit-out counts, all-partnerships set) so the
        player is included in the next call to ``generate_next_round()``.  Returns
        an empty list.

        Args:
            player: The new player to add.

        Returns:
            Newly created ``Match`` objects (team mode only; empty for individual mode).

        Raises:
            ValueError: If a player with the same ID already exists in this group.
        """
        if any(p.id == player.id for p in self.players):
            raise ValueError(f"Player '{player.name}' is already in group '{self.name}'")

        existing = list(self.players)
        existing_ids = [p.id for p in existing]

        # Extend partner / opponent history dictionaries.
        self._partner_history[player.id] = {pid: 0 for pid in existing_ids}
        self._opponent_history[player.id] = {pid: 0 for pid in existing_ids}
        for pid in existing_ids:
            self._partner_history[pid][player.id] = 0
            self._opponent_history[pid][player.id] = 0

        # Extend sit-out tracking.
        self._sit_out_counts[player.id] = 0

        # Register all new possible partnerships (never with a withdrawn player,
        # who is not paired again, or ``has_more_rounds`` would never end).
        for pid in existing_ids:
            if pid not in self.withdrawn_ids:
                self._all_partnerships.add(frozenset([player.id, pid]))

        self.players.append(player)
        self._standings_cache = None

        # Team mode: generate one match vs every existing member right away.
        new_matches: list[Match] = []
        if self.team_mode:
            # The new team plays one opponent per round, after the current last
            # round, so the court queue keeps every team's rounds in order.
            last_round = max((m.round_number for m in self.matches), default=0)
            for offset, existing_player in enumerate(existing, start=1):
                round_no = last_round + offset
                new_matches.append(
                    Match(
                        team1=[player],
                        team2=[existing_player],
                        round_number=round_no,
                        round_label=f"Group {self.name} R{round_no}",
                    )
                )
            self.matches.extend(new_matches)

        return new_matches

    # ------------------------------------------------------------------ #
    # Standings
    # ------------------------------------------------------------------ #

    def standings(self, up_to_round: int | None = None) -> list[GroupStanding]:
        """Compute the standings of this group, best first.

        Rows are ordered by wins (then fewer losses under head-to-head), ties by
        :func:`~.tiebreak.rank_ids`.  With *up_to_round* only the matches of
        rounds 1..*up_to_round* count.
        """
        table: dict[str, GroupStanding] = {p.id: GroupStanding(player=p) for p in self.players}

        done = [
            m
            for m in self.matches
            if m.status == MatchStatus.COMPLETED
            and m.score is not None
            and (up_to_round is None or 0 < m.round_number <= up_to_round)
        ]
        for m in done:
            if m.sets:
                # Sets format: use actual game totals for points (a match
                # tie-break decider counts as one game), but determine
                # wins/losses by sets won (not total games).
                games1, games2 = games_from_sets(m.sets, match_decider(m))
                sets1 = sum(1 for s in m.sets if s[0] > s[1])
                sets2 = sum(1 for s in m.sets if s[1] > s[0])
                if sets1 > sets2:
                    t1_won: bool | None = True
                elif sets2 > sets1:
                    t1_won = False
                else:
                    t1_won = None
                for p in m.team1:
                    _update_standing(
                        table[p.id],
                        scored=games1,
                        conceded=games2,
                        won=t1_won,
                        sets_won=sets1,
                        sets_lost=sets2,
                    )
                for p in m.team2:
                    _update_standing(
                        table[p.id],
                        scored=games2,
                        conceded=games1,
                        won=None if t1_won is None else not t1_won,
                        sets_won=sets2,
                        sets_lost=sets1,
                    )
            else:
                s1, s2 = m.score
                for p in m.team1:
                    _update_standing(table[p.id], scored=s1, conceded=s2)
                for p in m.team2:
                    _update_standing(table[p.id], scored=s2, conceded=s1)

        withdrawn = self.withdrawn_ids
        for row in table.values():
            row.withdrawn = row.player.id in withdrawn
        head_to_head = self.tie_rule == TieRule.HEAD_TO_HEAD
        # Withdrawn entries rank last and never share a mini table with active ones.
        primary = {pid: (not row.withdrawn, row.wins, -row.losses if head_to_head else 0) for pid, row in table.items()}
        # Without sets every set difference is 0, so points decide.
        overall = [
            {pid: row.sets_diff for pid, row in table.items()},
            {pid: row.point_diff for pid, row in table.items()},
            {pid: row.points_for for pid, row in table.items()},
        ]
        results = [r for m in done if (r := side_result(m)) is not None]
        standings = [table[pid] for pid in rank_ids(list(table), primary, results, overall, self.tie_rule)]
        if up_to_round is None:
            self._standings_cache = standings
        return standings

    def top_players(self, n: int) -> list[Player]:
        """Return the top *n* players by standings, skipping withdrawn entries."""
        st = [row for row in self.standings() if not row.withdrawn]
        return [row.player for row in st[:n]]


def _update_standing(
    row: GroupStanding,
    scored: int,
    conceded: int,
    won: bool | None = None,
    sets_won: int = 0,
    sets_lost: int = 0,
) -> None:
    """Update a single GroupStanding row with one completed match's result.

    Args:
        scored: Points/games scored by this player's team.
        conceded: Points/games conceded.
        won: Explicit win/loss flag.  When provided (sets format), this
            overrides the ``scored > conceded`` comparison so that the
            winner is always determined by sets won, not by total games.
            ``None`` falls back to the numeric comparison (simple format).
        sets_won: Sets won in this match (sets format only).
        sets_lost: Sets lost in this match (sets format only).
    """
    row.played += 1
    row.points_for += scored
    row.points_against += conceded
    row.sets_won += sets_won
    row.sets_lost += sets_lost

    is_win = won if won is not None else (scored > conceded)
    is_loss = (not won) if won is not None else (scored < conceded)

    if is_win:
        row.wins += 1
    elif is_loss:
        row.losses += 1
    else:
        row.draws += 1


def distribute_players_to_groups(
    players: list[Player],
    num_groups: int,
    shuffle: bool = True,
    team_mode: bool = False,
    group_names: list[str] | None = None,
    snake_draft: bool = False,
) -> list[Group]:
    """
    Distribute *players* as evenly as possible across *num_groups* groups.

    Args:
        group_names: Optional custom names for each group.  Falls back to
            ``A``, ``B``, ``C`` … when not provided or when shorter than
            *num_groups*.
        snake_draft: When True, uses snake-draft ordering (1→A, 2→B, 3→B, 4→A, …)
            to produce balanced groups.  Only meaningful when shuffle is False
            and players are pre-sorted (e.g. by strength).
    """
    if shuffle:
        players = list(players)
        random.shuffle(players)

    if snake_draft and not shuffle:
        # Snake-draft: distribute in zigzag order for balanced groups
        buckets: list[list[Player]] = [[] for _ in range(num_groups)]
        direction = 1
        g_idx = 0
        for p in players:
            buckets[g_idx].append(p)
            next_g = g_idx + direction
            if next_g >= num_groups or next_g < 0:
                direction *= -1
            else:
                g_idx = next_g

        groups: list[Group] = []
        for g in range(num_groups):
            default_name = string.ascii_uppercase[g]
            group_name = (
                group_names[g] if group_names and g < len(group_names) and group_names[g].strip() else default_name
            )
            groups.append(Group(name=group_name, players=buckets[g], team_mode=team_mode))
        return groups

    groups = []
    base_size = len(players) // num_groups
    remainder = len(players) % num_groups

    idx = 0
    for g in range(num_groups):
        size = base_size + (1 if g < remainder else 0)
        default_name = string.ascii_uppercase[g]
        group_name = group_names[g] if group_names and g < len(group_names) and group_names[g].strip() else default_name
        groups.append(Group(name=group_name, players=players[idx : idx + size], team_mode=team_mode))
        idx += size

    return groups


def _match_player_ids(m: Match) -> set[str]:
    """Return all player IDs participating in a match."""
    return {p.id for p in m.team1 + m.team2}


def assign_courts(
    matches: list[Match],
    courts: list[Court],
    *,
    court_offset: int = 0,
    plan: CourtPlan | None = None,
) -> list[Match]:
    """
    Assign courts to unassigned matches, distributing them across time slots.

    Algorithm
    ---------
    1. Build a compatibility graph (edges between matches that share no
       players and can therefore run simultaneously).
    2. For 2 courts, compute a **maximum matching** (augmenting-path) so
       that as many time slots as possible use both courts.  For ≥ 3 courts
       a greedy independent-set heuristic is used.
    3. Order the resulting slots: fuller slots first, tie-broken by a
       rest heuristic (minimise player overlap between consecutive slots).
    4. Assign physical courts round-robin within each slot, rotated by
       *court_offset*.

    Each assigned match gets ``slot_number`` set to its 0-based slot index.
    Matches that already have a court are left untouched.

    Parameters
    ----------
    court_offset:
        Rotate the court list by this many positions so that successive
        batches of assignments spread across all courts.
    plan:
        Preferred courts per group / bracket side.  Within each slot a match
        takes its own court first, then an unclaimed one, then any free one.
    """
    if not courts:
        return matches

    pool: list[Match] = [m for m in matches if m.court is None and m.team1 and m.team2]
    if not pool:
        return matches

    n_courts = len(courts)

    use_plan = plan is not None and plan.active

    # Phase 1 — partition pool into time-slots.
    slots = _partition_into_slots(pool, n_courts)
    if use_plan:
        slots = _partition_for_plan(pool, n_courts, plan, slots)

    # Phase 2 — order: fuller slots first, rest-aware within same-size tiers.
    slots = _order_slots(slots)

    # Phase 3 — assign courts and slot numbers.
    for slot_idx, group in enumerate(slots):
        if use_plan:
            k = (slot_idx + court_offset) % n_courts
            chosen = plan.pick(group, courts[k:] + courts[:k], rotate=slot_idx + court_offset)
        for i, m in enumerate(group):
            if use_plan:
                m.court = chosen[id(m)]
            else:
                m.court = courts[(slot_idx + i + court_offset) % n_courts]
            m.slot_number = slot_idx

    return matches


# ── Slot partitioning helpers ─────────────────────────────


def _partition_into_slots(pool: list[Match], n_courts: int) -> list[list[Match]]:
    """Split *pool* into groups of up to *n_courts* compatible matches.

    For ≤ 2 courts the result is optimal (maximum-matching).
    For more courts a greedy heuristic is used.
    """
    if n_courts <= 1 or not pool:
        return [[m] for m in pool]

    ps: dict[int, set[str]] = {id(m): _match_player_ids(m) for m in pool}

    # Build compatibility adjacency.
    compat: dict[int, set[int]] = {id(m): set() for m in pool}
    for i, m1 in enumerate(pool):
        for m2 in pool[i + 1 :]:
            if not (ps[id(m1)] & ps[id(m2)]):
                compat[id(m1)].add(id(m2))
                compat[id(m2)].add(id(m1))

    if n_courts == 2:
        return _matching_slots(pool, compat)

    # Greedy for n_courts ≥ 3.
    remaining = list(pool)
    random.shuffle(remaining)
    slots: list[list[Match]] = []
    used: set[int] = set()
    while len(used) < len(pool):
        group: list[Match] = []
        gp: set[str] = set()
        for m in remaining:
            if id(m) in used:
                continue
            if not (ps[id(m)] & gp):
                group.append(m)
                gp |= ps[id(m)]
                used.add(id(m))
                if len(group) >= n_courts:
                    break
        if not group:
            break
        slots.append(group)
    return slots


def _partition_for_plan(
    pool: list[Match],
    n_courts: int,
    plan: CourtPlan,
    baseline: list[list[Match]],
    attempts: int = 30,
) -> list[list[Match]]:
    """Re-partition so each slot holds no more matches of a group than it has own courts.

    Matches without own courts count against the unclaimed courts.  The
    result never uses more slots than *baseline* (the plain partition), so
    preferences never leave a court empty while a match could be played;
    among partitions with the fewest slots, the one that borrows least wins.
    """
    shared = "\0shared"
    n_unclaimed = sum(1 for c in plan.courts if c.id not in plan.claimed_ids)

    def bucket(m: Match) -> str:
        return plan.scope_of(m) if plan.preferred(m) else shared

    caps = {scope: len(cs) for scope, cs in plan.by_scope.items()}
    caps[shared] = n_unclaimed
    ps = {id(m): _match_player_ids(m) for m in pool}
    buckets = {id(m): bucket(m) for m in pool}

    def overflow(slots: list[list[Match]]) -> int:
        total = 0
        for group in slots:
            counts: defaultdict[str, int] = defaultdict(int)
            for m in group:
                counts[buckets[id(m)]] += 1
            total += sum(max(0, n - caps[b]) for b, n in counts.items())
        return total

    def attempt() -> list[list[Match]]:
        remaining = list(pool)
        random.shuffle(remaining)
        slots: list[list[Match]] = []
        while remaining:
            group: list[Match] = []
            taken: set[int] = set()
            gp: set[str] = set()
            counts: defaultdict[str, int] = defaultdict(int)
            # First matches that fit their own courts, then fill free courts with anything compatible.
            for strict in (True, False):
                for m in remaining:
                    if len(group) >= n_courts:
                        break
                    if id(m) in taken or ps[id(m)] & gp:
                        continue
                    b = buckets[id(m)]
                    if strict and counts[b] >= caps[b]:
                        continue
                    group.append(m)
                    taken.add(id(m))
                    gp |= ps[id(m)]
                    counts[b] += 1
            remaining = [m for m in remaining if id(m) not in taken]
            slots.append(group)
        return slots

    best = baseline
    best_key = (len(baseline), overflow(baseline))
    for _ in range(attempts):
        if best_key[1] == 0:
            break
        cand = attempt()
        key = (len(cand), overflow(cand))
        if key < best_key:
            best, best_key = cand, key
    return best


def _matching_slots(pool: list[Match], compat: dict[int, set[int]]) -> list[list[Match]]:
    """Maximum-matching on the compatibility graph → paired + singleton slots.

    Enumerates all compatible pairs and uses randomised greedy selection
    with restarts to find the largest set of non-overlapping pairs.
    Reliable for the small graph sizes typical of tournament scheduling.
    """
    by_id: dict[int, Match] = {id(m): m for m in pool}

    # Collect every compatible pair.
    all_pairs: list[tuple[int, int]] = []
    for i, m1 in enumerate(pool):
        mid1 = id(m1)
        for m2 in pool[i + 1 :]:
            mid2 = id(m2)
            if mid2 in compat.get(mid1, ()):
                all_pairs.append((mid1, mid2))

    best_matching: list[tuple[int, int]] = []
    max_possible = len(pool) // 2

    for _attempt in range(50):
        random.shuffle(all_pairs)
        used: set[int] = set()
        matching: list[tuple[int, int]] = []
        for a, b in all_pairs:
            if a not in used and b not in used:
                matching.append((a, b))
                used.add(a)
                used.add(b)
        if len(matching) > len(best_matching):
            best_matching = matching
        if len(best_matching) >= max_possible:
            break

    paired_ids: set[int] = set()
    slots: list[list[Match]] = []
    for a, b in best_matching:
        slots.append([by_id[a], by_id[b]])
        paired_ids.add(a)
        paired_ids.add(b)
    for m in pool:
        if id(m) not in paired_ids:
            slots.append([m])
    return slots


def _order_slots(slots: list[list[Match]]) -> list[list[Match]]:
    """Order slots: fuller first; within same-size tiers, minimise overlap."""
    if len(slots) <= 1:
        return slots

    tiers: defaultdict[int, list[list[Match]]] = defaultdict(list)
    for s in slots:
        tiers[len(s)].append(s)

    result: list[list[Match]] = []
    prev_players: set[str] = set()

    for size in sorted(tiers, reverse=True):
        remaining = list(tiers[size])
        while remaining:
            best_idx = 0
            best_overlap = float("inf")
            for i, slot in enumerate(remaining):
                overlap = sum(1 for m in slot for p in m.team1 + m.team2 if p.id in prev_players)
                if overlap < best_overlap:
                    best_overlap = overlap
                    best_idx = i
            chosen = remaining.pop(best_idx)
            result.append(chosen)
            prev_players = set()
            for m in chosen:
                prev_players |= _match_player_ids(m)

    return result
