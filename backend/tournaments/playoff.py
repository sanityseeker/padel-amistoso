"""
Play‑off bracket logic — single‑elimination and double‑elimination.

Players are seeded (list order = seed order, index 0 = top seed).
Byes are inserted automatically when the bracket size is not a power of 2.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from ..models import Court, Match, MatchStatus, Player, reset_match_result
from .errors import MatchClearBlocked


# ────────────────────────────────────────────────────────────────────────────
# Bracket topology — pure-structural description, no Player objects
# ────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class MatchRef:
    """Lightweight reference to a bracket match (structural info only)."""

    id: str
    round_label: str
    round_number: int
    pair_index: int


@dataclass(frozen=True, slots=True)
class AdvancementEdge:
    """A wired advancement between two bracket matches."""

    from_id: str
    to_id: str
    to_slot: int  # 0 = team1, 1 = team2 of the target match
    is_loser: bool  # True → loser of from_match goes here; False → winner


@dataclass
class BracketTopology:
    """
    Pure-structural description of a double-elimination bracket.

    Carries no ``Player`` objects — only match references and wiring edges.
    The visualisation layer uses this as its single source of truth for
    bracket shape, replacing the previously duplicated layout logic that
    lived in ``bracket_schema.py``.
    """

    bracket_size: int
    winners_rounds: list[list[MatchRef]]  # outer = round index; inner = matches in that round
    losers_rounds: list[list[MatchRef]]  # same layout for the losers bracket
    grand_final: MatchRef
    advancement_edges: list[AdvancementEdge] = field(default_factory=list)


# ────────────────────────────────────────────────────────────────────────────
# Helpers
# ────────────────────────────────────────────────────────────────────────────


def _next_power_of_two(n: int) -> int:
    return 1 << (n - 1).bit_length()


THIRD_PLACE_LABEL = "3rd Place"
MIN_TEAMS_THIRD_PLACE = 4


def max_power_of_two_winners(n_teams: int) -> int:
    """Largest power-of-two winner count a single-elimination bracket of *n_teams* supports."""
    if n_teams < 2:
        return 1
    return max(1, _next_power_of_two(n_teams) // 2)


def valid_num_winners(n_teams: int) -> list[int]:
    """All winner counts accepted for *n_teams* (powers of two, plus 3 via the 3rd-place match)."""
    out: list[int] = []
    n = 1
    limit = max_power_of_two_winners(n_teams)
    while n <= limit:
        out.append(n)
        n *= 2
    if n_teams >= MIN_TEAMS_THIRD_PLACE:
        out.append(3)
    return sorted(out)


def validate_num_winners(n_teams: int, num_winners: int = 1, third_place: bool = False) -> None:
    """Validate the multi-winner / third-place options for a **single-elimination** bracket.

    Raises ``ValueError`` with a user-facing message when the combination is invalid.
    """
    if num_winners < 1:
        raise ValueError("Number of winners must be at least 1")
    if third_place and n_teams < MIN_TEAMS_THIRD_PLACE:
        raise ValueError(f"A 3rd-place match needs at least {MIN_TEAMS_THIRD_PLACE} teams")
    if num_winners == 3:
        if n_teams < MIN_TEAMS_THIRD_PLACE:
            raise ValueError(f"3 winners need at least {MIN_TEAMS_THIRD_PLACE} teams (semi-finals + 3rd-place match)")
        if not third_place:
            raise ValueError("3 winners require the 3rd-place match")
        return
    if num_winners > 1 and third_place:
        raise ValueError("The 3rd-place match can only be combined with 1 or 3 winners")
    if num_winners & (num_winners - 1):
        raise ValueError("Number of winners must be 1, 3 or a power of two")
    if num_winners > max_power_of_two_winners(n_teams):
        raise ValueError(f"Too many winners ({num_winners}) for {n_teams} teams")


def _make_seed_order(n: int) -> list[int]:
    """
    Standard interleaved bracket seeding for *n* slots (power of 2).

    Returns a list of length *n* where result[i] is the **input-rank index**
    placed at bracket position *i*.  This produces the classic ATP draw:
    for 8 slots → R1 match-ups are seed1v8, seed4v5, seed2v7, seed3v6.
    """
    if n == 1:
        return [0]
    prev = _make_seed_order(n // 2)
    result: list[int] = []
    for s in prev:
        result.append(s)
        result.append(n - 1 - s)
    return result


# ────────────────────────────────────────────────────────────────────────────
# Bracket node
# ────────────────────────────────────────────────────────────────────────────


class BracketSlot:
    """
    A slot in the bracket tree.  Either holds a known team (list[Player])
    or is TBD (waiting for a feeder match result).
    """

    def __init__(
        self,
        team: list[Player] | None = None,
        source_match_id: str | None = None,
        use_loser: bool = False,
    ):
        self.team = team
        self.source_match_id = source_match_id  # match whose result feeds here
        self.use_loser = use_loser  # if True, take the loser of source match


# ────────────────────────────────────────────────────────────────────────────
# Single‑elimination bracket
# ────────────────────────────────────────────────────────────────────────────


class SingleEliminationBracket:
    """Generates and manages a single‑elimination bracket."""

    # Class-level defaults so pickles from before these attributes existed load.
    num_winners: int = 1
    third_place: bool = False
    third_place_match: Match | None = None

    def __init__(self, teams: list[list[Player]], num_winners: int = 1, third_place: bool = False):
        """
        *teams*: list of teams ordered by seed (index 0 = best seed).
        Each team is a list[Player] (length 2 for padel doubles).

        *num_winners*: how many (equal) winners the bracket produces.  The
        bracket is truncated at build time: 1 = full bracket, 2 = stop after
        the semi-finals, 4 = after the quarter-finals, ...  ``3`` plays up to
        the semi-finals plus the 3rd-place match (requires *third_place*).

        *third_place*: add a match between the two semi-final losers.
        """
        if num_winners != 1 or third_place:
            validate_num_winners(len(teams), num_winners, third_place)
        self.original_teams = list(teams)
        self.num_winners = num_winners
        self.third_place = third_place
        self.third_place_match = None
        self.matches: list[Match] = []
        self._match_map: dict[str, Match] = {}
        self._next_match: dict[str, tuple[str, int]] = {}  # match_id -> (next_match_id, slot 0 or 1)
        self._loser_next: dict[str, tuple[str, int]] = {}  # semi match_id -> (3rd-place match id, slot)
        # One entry per cutoff slot: ("match", match_id) or ("team", team) for a bye team.
        self._winner_slots: list[tuple[str, object]] = []
        self._final_id: str | None = None
        self._generate()

    # ------------------------------------------------------------------ #

    def _generate(self):
        teams = self.original_teams
        n = len(teams)
        bracket_size = _next_power_of_two(n)

        # Seed into bracket positions — seed_order[i] gives the input rank
        # placed at bracket position i (same semantics as bracket_schema.py).
        seed_order = _make_seed_order(bracket_size)
        seeded: list[list[Player] | None] = [
            teams[seed_order[i]] if seed_order[i] < n else None for i in range(bracket_size)
        ]

        full_depth = int(math.log2(bracket_size))
        round_labels = self._round_labels(full_depth)
        # Truncate: N winners (power of two) stop log2(N) rounds early; N=3 stops after the semis.
        nw = self.num_winners
        cut = 1 if nw == 3 else int(math.log2(nw))
        num_rounds = full_depth - cut

        # Track bracket state per round using logical positions.
        # positions[r] = list of teams at each bracket slot
        #   - a team list  → known team (from seeding or bye advancement)
        #   - None          → TBD (waiting for a match result)
        # match_at[r][pair_idx] = the Match object for that pair, if created
        positions: list[list[list[Player] | None]] = [list(seeded)]
        match_at: list[dict[int, Match]] = []

        for r in range(num_rounds):
            curr = positions[-1]
            num_pairs = len(curr) // 2
            next_pos: list[list[Player] | None] = [None] * num_pairs
            round_matches: dict[int, Match] = {}

            for p_idx in range(num_pairs):
                t1, t2 = curr[2 * p_idx], curr[2 * p_idx + 1]

                # Byes only apply in round 0 (the seeding round).
                # In later rounds, None means "TBD from an earlier match",
                # so we must always create a match.
                if r == 0:
                    if t1 is not None and t2 is None:
                        next_pos[p_idx] = t1
                        continue
                    elif t1 is None and t2 is not None:
                        next_pos[p_idx] = t2
                        continue
                    elif t1 is None and t2 is None:
                        # true double-bye — no team here at all
                        continue

                match = Match(
                    team1=t1 or [],
                    team2=t2 or [],
                    round_number=r + 1,
                    round_label=round_labels[r],
                    pair_index=p_idx,
                )
                round_matches[p_idx] = match
                self._match_map[match.id] = match
                self.matches.append(match)
                # next_pos[p_idx] stays None → TBD

            match_at.append(round_matches)
            positions.append(next_pos)

        # Build advancement using bracket positions:
        #   Match at pair_idx in round r  →  match at pair_idx//2 in round r+1,
        #   filling slot (pair_idx % 2)  (0 = team1, 1 = team2).
        for r in range(num_rounds - 1):
            for pair_idx, match in match_at[r].items():
                next_pair = pair_idx // 2
                slot = pair_idx % 2
                if next_pair in match_at[r + 1]:
                    next_match = match_at[r + 1][next_pair]
                    self._next_match[match.id] = (next_match.id, slot)

        # Cutoff layout: who is decided by which match (or by a bye).
        last = num_rounds - 1
        for p_idx, bye_team in enumerate(positions[num_rounds] if num_rounds > 0 else []):
            if p_idx in match_at[last]:
                self._winner_slots.append(("match", match_at[last][p_idx].id))
            elif bye_team is not None:
                self._winner_slots.append(("team", bye_team))

        if nw != 3 and self.matches:
            self._final_id = self.matches[-1].id if nw == 1 else None

        if self.third_place:
            # Semi-final round: the round just before the (possibly absent) final.
            semi_r = full_depth - 2
            semis = [match_at[semi_r][i] for i in sorted(match_at[semi_r])]
            tp = Match(
                team1=[],
                team2=[],
                round_number=full_depth,
                round_label=THIRD_PLACE_LABEL,
                pair_index=1,
            )
            self.third_place_match = tp
            self._match_map[tp.id] = tp
            self.matches.append(tp)
            for slot, semi in enumerate(semis[:2]):
                self._loser_next[semi.id] = (tp.id, slot)
            if nw == 3:
                self._winner_slots = [("match", semi.id) for semi in semis[:2]] + [("match", tp.id)]

    @staticmethod
    def _round_labels(num_rounds: int) -> list[str]:
        labels: list[str] = []
        for r in range(num_rounds):
            remaining = num_rounds - r
            if remaining == 1:
                labels.append("Final")
            elif remaining == 2:
                labels.append("Semi-Final")
            elif remaining == 3:
                labels.append("Quarter-Final")
            else:
                labels.append(f"Round of {2**remaining}")
        return labels

    # ------------------------------------------------------------------ #
    # Result handling
    # ------------------------------------------------------------------ #

    def record_result(
        self,
        match_id: str,
        score: tuple[int, int],
        sets: list[tuple[int, int]] | None = None,
    ):
        m = self._match_map[match_id]
        m.score = score
        m.sets = sets
        m.status = MatchStatus.COMPLETED

        winner = m.winner_team
        if winner is None:
            raise ValueError("Play-off matches cannot end in a draw")

        # Advance winner into next match
        if match_id in self._next_match:
            next_id, slot = self._next_match[match_id]
            nm = self._match_map[next_id]
            if slot == 0:
                nm.team1 = winner
            else:
                nm.team2 = winner

        # Semi-final loser drops into the 3rd-place match.
        loser_next = getattr(self, "_loser_next", None) or {}
        if match_id in loser_next:
            next_id, slot = loser_next[match_id]
            nm = self._match_map[next_id]
            loser = m.loser_team
            if slot == 0:
                nm.team1 = loser or []
            else:
                nm.team2 = loser or []

    def clear_result(self, match_id: str) -> None:
        """Revert *match_id* to unplayed, emptying the slots it fed.

        Raises ``MatchClearBlocked`` (before mutating anything) when a downstream
        match was already played.
        """
        m = self._match_map[match_id]
        targets: list[tuple[str, int]] = []
        if match_id in self._next_match:
            targets.append(self._next_match[match_id])
        loser_next = getattr(self, "_loser_next", None) or {}
        if match_id in loser_next:
            targets.append(loser_next[match_id])
        for next_id, _slot in targets:
            nm = self._match_map[next_id]
            if nm.status == MatchStatus.COMPLETED or nm.score is not None:
                raise MatchClearBlocked("A later match already used this result; clear that one first")
        for next_id, slot in targets:
            nm = self._match_map[next_id]
            if slot == 0:
                nm.team1 = []
            else:
                nm.team2 = []
            nm.court = None
        reset_match_result(m)

    def pending_matches(self) -> list[Match]:
        """Return matches not yet completed *and* with both teams filled in."""
        return [m for m in self.matches if m.status != MatchStatus.COMPLETED and m.team1 and m.team2]

    def _final_match(self) -> Match | None:
        """The final (legacy brackets: the last match)."""
        final_id = getattr(self, "_final_id", None)
        if final_id is not None:
            return self._match_map.get(final_id)
        if not self.matches:
            return None
        return self.matches[-1]

    def _third_place_done(self) -> bool:
        tp = getattr(self, "third_place_match", None)
        return tp is None or tp.status == MatchStatus.COMPLETED

    def _seed_index(self, team: list[Player]) -> int:
        key = tuple(p.id for p in team)
        for i, t in enumerate(self.original_teams):
            if tuple(p.id for p in t) == key:
                return i
        return len(self.original_teams)

    def winners(self) -> list[list[Player]] | None:
        """All (equal) winners once every cutoff slot is decided, else ``None``.

        Ordered by original seed -- there is no ranking among them.  With a
        3rd-place match configured alongside a single winner, the bracket is
        only complete once that match has been played too.
        """
        slots = getattr(self, "_winner_slots", None)
        if not slots:
            # Legacy pickle (or empty bracket): old single-champion behaviour.
            final = self._final_match()
            champ = final.winner_team if final else None
            return [champ] if champ else None
        teams: list[list[Player]] = []
        for kind, ref in slots:
            if kind == "team":
                teams.append(ref)  # type: ignore[arg-type]
            else:
                winner = self._match_map[ref].winner_team  # type: ignore[index]
                if not winner:
                    return None
                teams.append(winner)
        if not self._third_place_done():
            return None
        teams.sort(key=self._seed_index)
        return teams

    def is_complete(self) -> bool:
        """Whether the whole bracket (including any 3rd-place match) is decided."""
        return self.winners() is not None

    def champion(self) -> list[Player] | None:
        """The single winner (``None`` until decided, and always ``None`` when more than 1 winner)."""
        if getattr(self, "num_winners", 1) != 1:
            return None
        final = self._final_match()
        return final.winner_team if final else None

    def third_place_team(self) -> list[Player] | None:
        """Winner of the 3rd-place match, if one exists and is decided."""
        tp = getattr(self, "third_place_match", None)
        return tp.winner_team if tp is not None else None


# ────────────────────────────────────────────────────────────────────────────
# Double‑elimination bracket
# ────────────────────────────────────────────────────────────────────────────


class DoubleEliminationBracket:
    """
    Double‑elimination: a team must lose twice to be eliminated.

    Internally this manages a *winners bracket* and a *losers bracket*,
    with a single grand final. The grand final is played exactly once; its
    winner is the champion regardless of which bracket they came from.

    The losers bracket is built **dynamically** at construction time so
    that its structure adapts to the actual number of real matches per
    winners round (i.e. byes are handled correctly).

    Losers rounds follow a pool-based algorithm:

    * **LR1 (minor)**: WR1 losers are paired sequentially among themselves.
    * **Subsequent rounds**: for each WR round, if the WR losers *outnumber*
      the current LR survivor pool, the WR losers first play a preliminary
      minor round among themselves before the cross-bracket major round.
      Otherwise they go directly into the major round.

    This guarantees that same-round losers face each other before meeting
    already-tested LR survivors, and produces correct structure for both
    full power-of-2 brackets and brackets with byes.

    Byes in the losers bracket (empty slots due to WR byes) are detected
    after wiring and auto-resolved: the present team advances without
    playing.
    """

    def __init__(self, teams: list[list[Player]], courts: list[Court] | None = None):
        self.original_teams = list(teams)
        self.courts = list(courts or [])
        self._court_cursor = 0
        self.winners_matches: list[Match] = []
        self.losers_matches: list[Match] = []
        self.grand_final: Match | None = None
        self._match_map: dict[str, Match] = {}
        self._all_matches: list[Match] = []
        # Advancement bookkeeping
        self._advancement: defaultdict[str, list[tuple[str, int, bool]]] = defaultdict(list)
        # Bye tracking: match_id → set of slots (0 and/or 1) that will
        # never receive a team — used by _try_resolve_bye().
        self._bye_slots: dict[str, set[int]] = {}
        self._generate()

    def _next_court(self) -> Court | None:
        """Round-robin court assignment for newly created bracket matches."""
        if not self.courts:
            return None
        court = self.courts[self._court_cursor % len(self.courts)]
        self._court_cursor += 1
        return court

    def _generate(self):
        teams = self.original_teams
        n = len(teams)

        if n < 2:
            return

        bracket_size = _next_power_of_two(n)
        num_rounds_w = int(math.log2(bracket_size))

        # --- Winners bracket (position‑based, same as SingleElim) ---
        seed_order = _make_seed_order(bracket_size)
        seeded: list[list[Player] | None] = [
            teams[seed_order[i]] if seed_order[i] < n else None for i in range(bracket_size)
        ]

        w_match_at: list[dict[int, Match]] = []
        positions: list[list[list[Player] | None]] = [list(seeded)]

        for r in range(num_rounds_w):
            curr = positions[-1]
            num_pairs = len(curr) // 2
            next_pos: list[list[Player] | None] = [None] * num_pairs
            round_matches: dict[int, Match] = {}

            for p_idx in range(num_pairs):
                t1, t2 = curr[2 * p_idx], curr[2 * p_idx + 1]

                if r == 0:
                    if t1 is not None and t2 is None:
                        next_pos[p_idx] = t1
                        continue
                    elif t1 is None and t2 is not None:
                        next_pos[p_idx] = t2
                        continue
                    elif t1 is None and t2 is None:
                        continue

                both_known = bool(t1) and bool(t2)
                m = Match(
                    team1=t1 or [],
                    team2=t2 or [],
                    court=self._next_court() if both_known else None,
                    round_number=r + 1,
                    round_label=f"Winners R{r + 1}",
                    pair_index=p_idx,
                )
                round_matches[p_idx] = m
                self._match_map[m.id] = m
                self.winners_matches.append(m)

            w_match_at.append(round_matches)
            positions.append(next_pos)

        # Build winners advancement using bracket positions
        for r in range(num_rounds_w - 1):
            for pair_idx, match in w_match_at[r].items():
                next_pair = pair_idx // 2
                slot = pair_idx % 2
                if next_pair in w_match_at[r + 1]:
                    next_match = w_match_at[r + 1][next_pair]
                    self._add_advancement(match.id, next_match.id, slot, is_loser=False)

        # --- Dynamic losers bracket ---
        #
        # Rounds are built sequentially rather than pre-allocated.  WR1 losers
        # are paired together first (minor round), then for each subsequent WR
        # round the losers are:
        #   a) paired among themselves (new minor round) when they outnumber
        #      existing LR survivors — ensures same-round losers meet each other
        #      before facing losers from earlier WR rounds.
        #   b) sent directly to the major cross-round otherwise (standard path).
        # This produces the correct structure for both full brackets (8, 16 teams)
        # and brackets with byes (5, 6, 7 teams).
        last_lr_match = self._fill_losers_bracket(w_match_at)

        # Grand final placeholder
        self.grand_final = Match(
            team1=[],
            team2=[],
            court=None,
            round_label="Grand Final",
            round_number=num_rounds_w + 1,
        )
        self._match_map[self.grand_final.id] = self.grand_final

        # Wire last WR winner → GF team1
        if w_match_at:
            last_w_round = w_match_at[-1]
            if last_w_round:
                last_wm = list(last_w_round.values())[-1]
                self._add_advancement(last_wm.id, self.grand_final.id, 0, is_loser=False)

        # Wire LR final winner → GF team2  (or WR1 loser → GF team2 for 2 teams)
        if last_lr_match is not None:
            self._add_advancement(last_lr_match.id, self.grand_final.id, 1, is_loser=False)
        elif num_rounds_w == 1 and w_match_at and 0 in w_match_at[0]:
            # Special case: 2 teams, no losers bracket — WR1 loser → GF team2
            self._add_advancement(w_match_at[0][0].id, self.grand_final.id, 1, is_loser=True)

        # Detect bye slots and resolve immediate byes
        self._detect_and_resolve_byes()

        self._all_matches = list(self.winners_matches) + list(self.losers_matches) + [self.grand_final]

    def _fill_losers_bracket(self, w_match_at: list[dict[int, Match]]) -> Match | None:
        """
        Dynamically build all losers bracket rounds and wire their advancement edges.

        Returns the last LR match (whose winner advances to the Grand Final),
        or ``None`` for the 2-team edge case (no losers bracket).

        Algorithm
        ---------
        Each pool entry is a ``(match_id, is_loser)`` pair:

        * ``is_loser=True``  — the *loser* of that match feeds the next LR slot.
        * ``is_loser=False`` — the *winner* of that match feeds the next LR slot.

        ``_pair_pool`` consumes a pool, creates one new LR round, wires
        advancements, and returns the survivors as a new winner pool.

        The structure follows standard double-elimination alternation:

        1. **LR1 minor** — WR1 losers pair among themselves.
        2. For each subsequent WR round:

           a. **Preliminary minor** (optional) — if the WR round produces more
              losers than there are current LR survivors, the WR losers first
              play each other.  This also fires for *equal* counts after the
              mandatory minor below reduces the LR pool, ensuring WR losers
              of the same round always face each other before meeting
              established LR survivors.
           b. **Major cross-round** — the interleaved WR-loser pool and LR
              survivor pool produce one set of new LR matches.
           c. **Minor round** (after cross) — the LR survivors from the major
              cross pair among themselves, halving the pool before the next WR
              round drops in.  This step is skipped only after the *final* WR
              round's major cross (which feeds directly into the Grand Final).

        This alternation reproduces the standard DE bracket for power-of-2
        sizes (8, 16 teams) unchanged, and correctly handles asymmetric
        brackets with byes (e.g. 10 or 12 teams) so that every cohort of WR
        losers competes among themselves before facing LR survivors.
        """
        num_rounds_w = len(w_match_at)
        if num_rounds_w <= 1:
            return None  # 2-team: WR1 loser wired directly to GF by caller

        lr_round_num = 0
        Pool = list[tuple[str, bool]]

        def _pair_pool(pool: Pool) -> Pool:
            """Pair adjacent pool entries into one new LR round; return winner pool."""
            nonlocal lr_round_num
            if not pool:
                return []
            lr_round_num += 1  # all matches in this call share the same round number
            new_pool: Pool = []
            for i in range(0, len(pool), 2):
                a_id, a_is_loser = pool[i]
                lm = Match(
                    team1=[],
                    team2=[],
                    court=None,
                    round_number=lr_round_num,
                    round_label=f"Losers R{lr_round_num}",
                    pair_index=i // 2,
                )
                self._match_map[lm.id] = lm
                self.losers_matches.append(lm)
                self._add_advancement(a_id, lm.id, 0, is_loser=a_is_loser)
                if i + 1 < len(pool):
                    b_id, b_is_loser = pool[i + 1]
                    self._add_advancement(b_id, lm.id, 1, is_loser=b_is_loser)
                # If i+1 >= len(pool): slot 1 has no source → bye slot,
                # detected and resolved by _detect_and_resolve_byes().
                new_pool.append((lm.id, False))  # winner of this LR match advances
            return new_pool

        # LR1: pair WR1 losers sequentially (not by absolute pair index).
        # Sorting by pair_index gives a stable, deterministic order.
        wr1_losers: Pool = [(m.id, True) for _, m in sorted(w_match_at[0].items())]
        lr_pool: Pool = _pair_pool(wr1_losers) if len(wr1_losers) >= 2 else list(wr1_losers)

        for w in range(1, num_rounds_w):
            wr_losers: Pool = [(m.id, True) for _, m in sorted(w_match_at[w].items())]
            if not wr_losers:
                continue

            # When WR round drops more losers than LR survivors, pair the WR
            # losers among themselves first so they face each other before
            # meeting hardened LR survivors.
            if len(wr_losers) > len(lr_pool) and len(wr_losers) >= 2:
                wr_pool: Pool = _pair_pool(wr_losers)
            else:
                wr_pool = wr_losers

            # Reduce lr_pool until it matches wr_pool count.
            while len(lr_pool) > len(wr_pool) and len(lr_pool) >= 2:
                lr_pool = _pair_pool(lr_pool)

            # Reduce wr_pool until it matches lr_pool count.  This handles
            # the case where the preliminary reduced WR losers to more than
            # the current LR survivors (e.g. 10-team: LR1→1 survivor,
            # WR2 preliminary→2 survivors).  Without this step the cross would
            # produce a bye; pairing the wr_pool extra minor here eliminates
            # the bye and gives every team a real opponent.
            while len(wr_pool) > len(lr_pool) and len(wr_pool) >= 2:
                wr_pool = _pair_pool(wr_pool)

            # Major cross-round: interleave lr survivors with wr survivors.
            interleaved: Pool = []
            for i in range(max(len(lr_pool), len(wr_pool))):
                if i < len(lr_pool):
                    interleaved.append(lr_pool[i])
                if i < len(wr_pool):
                    interleaved.append(wr_pool[i])
            lr_pool = _pair_pool(interleaved)

            # Standard DE alternation: always add a minor round after a major
            # cross so that LR survivors compete among themselves before the
            # next WR round drops in.  This ensures WR losers from the same
            # round face each other (via the preliminary path) rather than
            # being immediately seeded against established LR survivors.
            # Skip only on the final WR round because its loss feeds the Grand
            # Final cross directly (no further LR minor needed there).
            if len(lr_pool) >= 2 and w + 1 < num_rounds_w:
                lr_pool = _pair_pool(lr_pool)

        # Final reduction to a single survivor (handles any residual imbalance).
        while len(lr_pool) > 1:
            lr_pool = _pair_pool(lr_pool)

        if lr_pool:
            last_lr_id, _ = lr_pool[0]
            return self._match_map[last_lr_id]
        return None

    # ------------------------------------------------------------------ #
    # Topology export
    # ------------------------------------------------------------------ #

    def topology(self) -> BracketTopology:
        """
        Return a ``BracketTopology`` describing the bracket structure.

        The topology contains only match references and wiring edges — no
        ``Player`` objects.  It is the single source of truth consumed by
        the visualisation layer (``bracket_schema.py``) so that both the
        game engine and the diagram always agree on the bracket shape.
        """
        by_round: defaultdict[int, list[MatchRef]] = defaultdict(list)
        for m in self.winners_matches:
            by_round[m.round_number].append(MatchRef(m.id, m.round_label, m.round_number, m.pair_index))
        winners_rounds = [sorted(by_round[r], key=lambda x: x.pair_index) for r in sorted(by_round)]

        lr_by_round: defaultdict[int, list[MatchRef]] = defaultdict(list)
        for m in self.losers_matches:
            lr_by_round[m.round_number].append(MatchRef(m.id, m.round_label, m.round_number, m.pair_index))
        losers_rounds = [sorted(lr_by_round[r], key=lambda x: x.pair_index) for r in sorted(lr_by_round)]

        gf = self.grand_final
        gf_ref = MatchRef(gf.id, gf.round_label, gf.round_number, 0)

        edges = [
            AdvancementEdge(from_id, to_id, slot, is_loser)
            for from_id, targets in self._advancement.items()
            for to_id, slot, is_loser in targets
        ]

        return BracketTopology(
            bracket_size=_next_power_of_two(len(self.original_teams)),
            winners_rounds=winners_rounds,
            losers_rounds=losers_rounds,
            grand_final=gf_ref,
            advancement_edges=edges,
        )

    @classmethod
    def for_preview(cls, n: int) -> DoubleEliminationBracket:
        """
        Create a structurally correct bracket for *n* stub teams.

        No real ``Player`` data is needed — this is used by the visualisation
        layer to obtain the bracket topology before any actual players are
        registered.
        """
        stub_teams = [[Player(name=f"S{i}")] for i in range(n)]
        return cls(stub_teams)

    def _add_advancement(self, from_id: str, to_id: str, slot: int, is_loser: bool):
        self._advancement[from_id].append((to_id, slot, is_loser))

    def _detect_and_resolve_byes(self):
        """Find losers bracket slots that can never be filled and auto-advance."""
        # Build reverse map: (match_id, slot) → has at least one incoming edge
        has_source: set[tuple[str, int]] = set()
        for edges in self._advancement.values():
            for next_id, slot, _is_loser in edges:
                has_source.add((next_id, slot))

        # Detect bye slots: losers match slots with no team AND no incoming edge
        for lm in self.losers_matches:
            empty_slots: set[int] = set()
            for slot in (0, 1):
                team = lm.team1 if slot == 0 else lm.team2
                if not team and (lm.id, slot) not in has_source:
                    empty_slots.add(slot)
            if empty_slots:
                self._bye_slots[lm.id] = empty_slots

        # Resolve byes: iterate until no more can be resolved
        changed = True
        while changed:
            changed = False
            for lm in self.losers_matches:
                if lm.status == MatchStatus.COMPLETED:
                    continue
                if lm.id not in self._bye_slots:
                    continue
                bye_slots = self._bye_slots[lm.id]
                if 0 in bye_slots and 1 in bye_slots:
                    # Both slots are byes — mark completed, no one advances
                    lm.status = MatchStatus.COMPLETED
                    changed = True
                    # Propagate: any match expecting a winner from here is also a bye
                    if lm.id in self._advancement:
                        for next_id, slot, is_loser in self._advancement[lm.id]:
                            if not is_loser:  # winner slot
                                self._bye_slots.setdefault(next_id, set()).add(slot)
                    continue

                # One bye slot — check if the other team is present
                active_slot = 0 if 1 in bye_slots else 1
                active_team = lm.team1 if active_slot == 0 else lm.team2
                if active_team:
                    # Team auto-advances through the bye
                    lm.status = MatchStatus.COMPLETED
                    changed = True
                    if lm.id in self._advancement:
                        for next_id, slot, is_loser in self._advancement[lm.id]:
                            if not is_loser:
                                nm = self._match_map[next_id]
                                if slot == 0:
                                    nm.team1 = active_team
                                else:
                                    nm.team2 = active_team

    def _try_resolve_bye(self, match_id: str):
        """After placing a team via advancement, check if this is a bye match."""
        if match_id not in self._bye_slots:
            return
        m = self._match_map[match_id]
        if m.status == MatchStatus.COMPLETED:
            return
        bye_slots = self._bye_slots[match_id]
        if 0 in bye_slots and 1 in bye_slots:
            m.status = MatchStatus.COMPLETED
            return
        active_slot = 0 if 1 in bye_slots else 1
        active_team = m.team1 if active_slot == 0 else m.team2
        if not active_team:
            return
        # Auto-advance the present team
        m.status = MatchStatus.COMPLETED
        if match_id in self._advancement:
            for next_id, slot, is_loser in self._advancement[match_id]:
                if not is_loser:
                    nm = self._match_map[next_id]
                    if slot == 0:
                        nm.team1 = active_team
                    else:
                        nm.team2 = active_team
                    self._try_resolve_bye(next_id)

    @staticmethod
    def _interleave_key(m: Match) -> tuple[float, int]:
        """Sort key that interleaves losers rounds near the corresponding winners round.

        Losers R*N* is scheduled alongside Winners R*(N+1)*, so:
        - Winners R1 → (1, 0)
        - Losers  R1 → (1.5, 1)   (between Winners R1 and R2)
        - Winners R2 → (2, 0)
        - Losers  R2 → (2.5, 1)
        - Grand Final → very high
        """
        label = m.round_label or ""
        if label.startswith("Winners"):
            return (float(m.round_number), 0)
        if label.startswith("Losers"):
            return (m.round_number + 0.5, 1)
        if label == "Grand Final":
            return (9998.0, 0)
        if label == "Grand Final Reset":  # legacy: only present in previously persisted brackets
            return (9999.0, 0)
        return (float(m.round_number), 0)

    @property
    def all_matches(self) -> list[Match]:
        matches = (
            list(self.winners_matches) + list(self.losers_matches) + ([self.grand_final] if self.grand_final else [])
        )
        # Legacy: older persisted brackets may carry a played "Grand Final Reset" match.
        legacy_reset = getattr(self, "grand_final_reset", None)
        if legacy_reset is not None:
            matches.append(legacy_reset)
        matches.sort(key=self._interleave_key)
        return matches

    def update_courts(self, courts: list[Court]) -> None:
        """Replace the court list and reassign courts across all pending bracket matches."""
        self.courts = list(courts)
        self._court_cursor = 0
        # Clear and reassign courts only for pending (not-yet-played) matches
        # that already have both teams known (are actionable right now).
        for m in self.all_matches:
            m.court = None
            if m.status != MatchStatus.COMPLETED and m.team1 and m.team2:
                m.court = self._next_court()

    def record_result(
        self,
        match_id: str,
        score: tuple[int, int],
        sets: list[tuple[int, int]] | None = None,
    ):
        m = self._match_map[match_id]
        m.score = score
        m.sets = sets
        m.status = MatchStatus.COMPLETED

        winner = m.winner_team
        loser = m.loser_team
        if winner is None or loser is None:
            raise ValueError("Play-off matches cannot end in a draw")

        # Advance winner/loser via pre-wired edges
        if match_id in self._advancement:
            for next_id, slot, is_loser_path in self._advancement[match_id]:
                nm = self._match_map[next_id]
                team_to_place = loser if is_loser_path else winner
                if slot == 0:
                    nm.team1 = team_to_place
                else:
                    nm.team2 = team_to_place
                # Check if the target match is a bye and can be auto-resolved
                self._try_resolve_bye(next_id)

    def clear_result(self, match_id: str) -> None:
        """Revert *match_id* to unplayed, unwinding auto-resolved bye matches.

        A downstream match that was really played blocks the clear; the check
        runs on a dry run so a blocked clear changes nothing.
        """
        m = self._match_map[match_id]
        # (match id, slot) pairs to empty, and bye matches to reset.
        slots: list[tuple[str, int]] = []
        byes: list[str] = []
        seen: set[str] = set()

        def collect(src_id: str, winner_only: bool) -> None:
            for next_id, slot, is_loser in self._advancement.get(src_id, []):
                if winner_only and is_loser:
                    continue
                nm = self._match_map[next_id]
                if nm.status == MatchStatus.COMPLETED or nm.score is not None:
                    bye_slots = self._bye_slots.get(next_id, set())
                    is_auto_bye = nm.score is None and bool(bye_slots) and not (0 in bye_slots and 1 in bye_slots)
                    if not is_auto_bye:
                        raise MatchClearBlocked("A later match already used this result; clear that one first")
                    slots.append((next_id, slot))
                    if next_id not in seen:
                        seen.add(next_id)
                        byes.append(next_id)
                        collect(next_id, winner_only=True)
                    continue
                slots.append((next_id, slot))

        collect(match_id, winner_only=False)
        for next_id, slot in slots:
            nm = self._match_map[next_id]
            if slot == 0:
                nm.team1 = []
            else:
                nm.team2 = []
            nm.court = None
        for bye_id in byes:
            bm = self._match_map[bye_id]
            bm.status = MatchStatus.SCHEDULED
            bm.court = None
        reset_match_result(m)

    def pending_matches(self) -> list[Match]:
        return [m for m in self.all_matches if m.status != MatchStatus.COMPLETED and m.team1 and m.team2]

    def champion(self) -> list[Player] | None:
        """Winner of the (single) Grand Final, or ``None`` until it is played."""
        # Legacy: older persisted brackets may carry a completed "Grand Final Reset".
        legacy_reset = getattr(self, "grand_final_reset", None)
        if legacy_reset is not None and legacy_reset.status == MatchStatus.COMPLETED:
            return legacy_reset.winner_team
        if self.grand_final and self.grand_final.status == MatchStatus.COMPLETED:
            return self.grand_final.winner_team
        return None


# ────────────────────────────────────────────────────────────────────────────
# Espejo (parallel independent brackets)
# ────────────────────────────────────────────────────────────────────────────


class EspejoParallelBracket:
    """Two fully independent single-elimination brackets.

    All teams enter the Winners Bracket (WB).  After every Round-1 WB match
    completes, the Round-1 losers are collected and seeded into a separate
    Losers Bracket (LB) using mirror seeding (``_make_seed_order``), so that
    the strongest Round-1 loser gets the most favourable LB draw.

    The LB is a **consolation** bracket: the overall champion is always the
    WB champion, and the LB winner is the *consolation winner*.  The
    tournament is finished only once **both** brackets are decided (or the
    LB never exists because fewer than two teams lost a played Round-1
    match, e.g. with 2-3 teams).

    Teams that receive a bye in Round 1 of the WB do **not** drop into the LB
    (they never played, so they never lost).

    Legacy: tournaments persisted while the (now removed) Super Final option
    existed carry ``super_final_enabled=True`` and may hold a
    ``super_final_match`` (WB champion vs LB champion).  Those are still
    loaded and played to completion; for them the Super Final winner is the
    champion.  New brackets can never enable it.

    Parameters
    ----------
    teams:
        Ordered list of teams by seed (index 0 = top seed).
    """

    # Class-level default so pickles from before the attribute existed load.
    super_final_enabled: bool = False

    def __init__(self, teams: list[list[Player]], third_place: bool = False):
        if len(teams) < 2:
            raise ValueError("Need at least 2 teams")

        # The optional 3rd-place match lives in the winners (main) bracket.
        self.winners_bracket = SingleEliminationBracket(teams, third_place=third_place)
        self.losers_bracket: SingleEliminationBracket | None = None
        self.super_final_match: Match | None = None
        self._match_map: dict[str, Match] = {}

        # Index WB matches so record_result can route correctly.
        for m in self.winners_bracket.matches:
            self._match_map[m.id] = m

        # Detect whether all R1 WB matches are already complete (edge case:
        # single team after byes — no R1 matches).
        self._try_seed_losers_bracket()

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    @property
    def all_matches(self) -> list[Match]:
        """All matches across both brackets, then the legacy super final (if any)."""
        wb = [m for m in self.winners_bracket.matches if not (m.team1 == [] and m.team2 == [])]
        lb = list(self.losers_bracket.matches) if self.losers_bracket else []
        sf = [self.super_final_match] if self.super_final_match else []
        return wb + lb + sf

    def pending_matches(self) -> list[Match]:
        """Matches that are ready to play (both teams filled, not complete)."""
        return [m for m in self.all_matches if m.status != MatchStatus.COMPLETED and m.team1 and m.team2]

    def record_result(
        self,
        match_id: str,
        score: tuple[int, int],
        sets: list[tuple[int, int]] | None = None,
    ) -> None:
        """Record the result of a match in either bracket (or the legacy super final)."""
        if self.super_final_match and self.super_final_match.id == match_id:
            m = self.super_final_match
            m.score = score
            m.sets = sets
            m.status = MatchStatus.COMPLETED
            if m.winner_team is None:
                raise ValueError("Super Final cannot end in a draw")
            return

        if match_id in {m.id for m in self.winners_bracket.matches}:
            self.winners_bracket.record_result(match_id, score, sets=sets)
            self._try_seed_losers_bracket()
            self._try_create_super_final()
            return

        if self.losers_bracket and match_id in {m.id for m in self.losers_bracket.matches}:
            self.losers_bracket.record_result(match_id, score, sets=sets)
            self._try_create_super_final()
            return

        raise KeyError(f"Match {match_id!r} not found in Espejo bracket")

    def clear_result(self, match_id: str) -> None:
        """Revert a match in either bracket to unplayed.

        Clearing a Round-1 winners match after the losers bracket was seeded
        removes that bracket again (so it is re-seeded on the next record),
        provided nothing in it was played.
        """
        if self.super_final_match is not None:
            raise MatchClearBlocked("Results cannot be cleared once a Super Final exists")
        if self.losers_bracket and match_id in {m.id for m in self.losers_bracket.matches}:
            self.losers_bracket.clear_result(match_id)
            return
        if match_id not in {m.id for m in self.winners_bracket.matches}:
            raise KeyError(f"Match {match_id!r} not found in Espejo bracket")
        m = self.winners_bracket._match_map[match_id]
        drop_lb = m.round_number == 1 and self.losers_bracket is not None and not getattr(self, "is_split", False)
        if drop_lb:
            assert self.losers_bracket is not None
            if any(lm.score is not None or lm.status == MatchStatus.COMPLETED for lm in self.losers_bracket.matches):
                raise MatchClearBlocked("A losers-bracket match was already played; clear it first")
        self.winners_bracket.clear_result(match_id)
        if drop_lb:
            assert self.losers_bracket is not None
            for lm in self.losers_bracket.matches:
                self._match_map.pop(lm.id, None)
            self.losers_bracket = None

    def is_finished(self) -> bool:
        """Whether both brackets are decided (the whole Espejo is over).

        The WB champion alone is not enough while consolation (LB) matches are
        still to be played.  If the LB was never seeded when the WB final is
        done it can never be (seeding happens as soon as Round 1 completes),
        so the Espejo finishes with the WB.
        """
        if self.winners_bracket.champion() is None or not self.winners_bracket._third_place_done():
            return False
        if self.losers_bracket is not None and self.losers_bracket.champion() is None:
            return False
        # Legacy Super Final: must be played once it exists.
        if self.super_final_match is not None:
            return self.super_final_match.status == MatchStatus.COMPLETED
        return True

    def champion(self) -> list[Player] | None:
        """Return the overall champion once the Espejo is finished, else ``None``.

        The champion is the WB champion (or, for legacy tournaments that
        have a Super Final, its winner).  It is deliberately ``None`` while
        consolation matches remain so the tournament does not finish early;
        use :meth:`winners_champion` for the WB champion as soon as it is known.
        """
        if not self.is_finished():
            return None
        if self.super_final_match is not None:
            return self.super_final_match.winner_team
        return self.winners_bracket.champion()

    def winners_champion(self) -> list[Player] | None:
        return self.winners_bracket.champion()

    def losers_champion(self) -> list[Player] | None:
        """Consolation (LB) winner, or ``None`` if the LB does not exist / is undecided."""
        return self.losers_bracket.champion() if self.losers_bracket else None

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _r1_losers(self) -> list[list[Player]] | None:
        """Return the ordered list of Round-1 losers once all R1 WB matches done.

        Returns ``None`` if R1 is not yet complete.
        Teams that advanced via bye (never played) are excluded.
        """
        r1_matches = [m for m in self.winners_bracket.matches if m.round_number == 1]
        if not r1_matches:
            return None  # No R1 matches (2 teams with 1 match → Round 1 IS the final)
        if any(m.status != MatchStatus.COMPLETED for m in r1_matches):
            return None
        # Collect losers in original seed order (pair_index gives bracket slot).
        losers_by_slot: dict[int, list[Player]] = {}
        for m in r1_matches:
            loser = m.loser_team
            if loser is not None:
                losers_by_slot[m.pair_index] = loser
        # Return sorted by pair_index so seeding order is deterministic.
        return [losers_by_slot[k] for k in sorted(losers_by_slot)]

    def _try_seed_losers_bracket(self) -> None:
        """Seed the LB from R1 WB losers once all R1 WB matches are done."""
        if self.losers_bracket is not None:
            return
        losers = self._r1_losers()
        if losers is None or len(losers) < 2:
            return
        # Mirror seeding: apply _make_seed_order so the best R1 loser (index 0
        # = fewest points dropped, highest seed) gets the most favourable draw.
        # The losers list is already in ascending pair_index order, which maps
        # to descending seed quality (slot 0 = seed1 vs seedN loser, best loser).
        self.losers_bracket = SingleEliminationBracket(losers)
        for m in self.losers_bracket.matches:
            self._match_map[m.id] = m

    def _try_create_super_final(self) -> None:
        """Legacy: create the Super Final once both champions are decided.

        Only runs for brackets persisted with ``super_final_enabled=True``.
        """
        if not self.super_final_enabled:
            return
        if self.super_final_match is not None:
            return
        wc = self.winners_bracket.champion()
        lc = self.losers_bracket.champion() if self.losers_bracket else None
        if wc is None or lc is None:
            return
        self.super_final_match = Match(
            team1=wc,
            team2=lc,
            court=None,
            round_label="Super Final",
            round_number=999,
        )
        self._match_map[self.super_final_match.id] = self.super_final_match


class EspejoSplitBracket(EspejoParallelBracket):
    """Espejo variant where both brackets exist from the start ("Oro / Plata").

    Instead of dropping Round-1 losers into a consolation bracket, the caller
    decides up front which teams play in the upper (*Oro*, stored as
    ``winners_bracket``) and which in the lower (*Plata*, stored as
    ``losers_bracket``) bracket.  The two brackets are fully independent.

    Because it subclasses :class:`EspejoParallelBracket`, every consumer that
    keys on ``isinstance(..., EspejoParallelBracket)`` (side tagging, schema
    images, status payloads, score contexts, lazy court assignment) keeps
    working unchanged.

    Parameters
    ----------
    upper_teams / lower_teams:
        Seeded team lists (index 0 = top seed), at least two teams each.
    third_place / lower_third_place:
        Optional 3rd-place match in the upper / lower bracket.
    """

    # Class-level marker, so code can tell the variants apart without isinstance.
    is_split: bool = True

    def __init__(
        self,
        upper_teams: list[list[Player]],
        lower_teams: list[list[Player]],
        *,
        third_place: bool = False,
        lower_third_place: bool = False,
    ):
        if len(upper_teams) < 2 or len(lower_teams) < 2:
            raise ValueError("Each bracket needs at least 2 teams")
        self.winners_bracket = SingleEliminationBracket(upper_teams, third_place=third_place)
        self.losers_bracket = SingleEliminationBracket(lower_teams, third_place=lower_third_place)
        self.super_final_match = None
        self._match_map = {}
        for m in self.winners_bracket.matches + self.losers_bracket.matches:
            self._match_map[m.id] = m

    def _try_seed_losers_bracket(self) -> None:
        """No-op: the lower bracket is built up front, never from Round-1 losers."""
        return

    def is_finished(self) -> bool:
        """Both brackets (including any 3rd-place matches) are decided."""
        if self.winners_bracket.champion() is None or not self.winners_bracket._third_place_done():
            return False
        lb = self.losers_bracket
        if lb is None or lb.champion() is None or not lb._third_place_done():
            return False
        return True

    def lower_third_place_team(self) -> list[Player] | None:
        """Winner of the lower bracket's 3rd-place match, if played."""
        return self.losers_bracket.third_place_team() if self.losers_bracket else None


def bracket_matches(bracket: object) -> list[Match]:
    """Return every match of *bracket*, whatever its class.

    ``all_matches`` is a property on :class:`DoubleEliminationBracket` and
    :class:`EspejoParallelBracket`, while :class:`SingleEliminationBracket`
    only exposes a ``matches`` list.  This accessor hides the difference (and
    tolerates ``all_matches`` being a plain method) so callers never have to
    guess whether to call it.
    """
    accessor = getattr(bracket, "all_matches", None)
    if accessor is not None:
        return list(accessor() if callable(accessor) else accessor)
    return list(getattr(bracket, "matches", []))


# ────────────────────────────────────────────────────────────────────────────
# Seeding: read it back, and rebuild a bracket in another order
# ────────────────────────────────────────────────────────────────────────────


def bracket_sides(bracket: object) -> dict[str, SingleEliminationBracket | DoubleEliminationBracket]:
    """The independently seeded brackets of *bracket*: ``main``, or ``oro`` and ``plata`` for a split.

    Each value has ``original_teams`` in seed order (index 0 = top seed).
    """
    if isinstance(bracket, EspejoSplitBracket):
        return {"oro": bracket.winners_bracket, "plata": bracket.losers_bracket}
    if isinstance(bracket, EspejoParallelBracket):
        return {"main": bracket.winners_bracket}
    return {"main": bracket}


def bracket_winners(bracket: object) -> list[list[Player]] | None:
    """All (equal) winners once *bracket* is fully decided, else ``None``."""
    if isinstance(bracket, SingleEliminationBracket):
        return bracket.winners()
    champion = bracket.champion()
    return [champion] if champion else None


def entry_key(team: list[Player]) -> frozenset[str]:
    """Identity of a bracket entry, whatever the order of its members."""
    return frozenset(p.id for p in team)


def first_matches(side: SingleEliminationBracket | DoubleEliminationBracket) -> list[tuple[int, int]]:
    """Seed indices that are certain to meet in their first match (byes included).

    Read from a freshly built bracket; it depends on the size and format only, not on the order.
    """
    index = {entry_key(team): i for i, team in enumerate(side.original_teams)}
    matches = side.winners_matches if isinstance(side, DoubleEliminationBracket) else side.matches
    pairs = [(index[entry_key(m.team1)], index[entry_key(m.team2)]) for m in matches if m.team1 and m.team2]
    return sorted((min(pair), max(pair)) for pair in pairs)


def _matches_by_position(bracket: object) -> dict[tuple[str, str, int], Match]:
    return {
        (name, m.round_label, m.pair_index): m
        for name, side in bracket_sides(bracket).items()
        for m in bracket_matches(side)
    }


def _entries_of(m: Match) -> frozenset[frozenset[str]]:
    return frozenset(entry_key(team) for team in (m.team1, m.team2) if team)


def reseed_bracket(
    bracket: object, sides: dict[str, list[list[Player]]]
) -> SingleEliminationBracket | DoubleEliminationBracket | EspejoParallelBracket:
    """Build a new bracket of the same format with the entries of *sides* in their new order.

    Only valid before any result.  Match ids are new on purpose, so a score
    sent from an outdated screen cannot land on a match with other teams.
    Format overrides stay with the bracket position.  So does a comment on a
    match that still waits for a team; a comment on a decided line-up follows
    those two entries and is dropped when they no longer meet first.
    """
    new: SingleEliminationBracket | DoubleEliminationBracket | EspejoParallelBracket
    if isinstance(bracket, EspejoSplitBracket):
        new = EspejoSplitBracket(
            sides["oro"],
            sides["plata"],
            third_place=bracket.winners_bracket.third_place,
            lower_third_place=bracket.losers_bracket.third_place,
        )
    elif isinstance(bracket, EspejoParallelBracket):
        new = EspejoParallelBracket(sides["main"], third_place=bracket.winners_bracket.third_place)
    elif isinstance(bracket, DoubleEliminationBracket):
        new = DoubleEliminationBracket(sides["main"], courts=bracket.courts)
    else:
        new = SingleEliminationBracket(sides["main"], num_winners=bracket.num_winners, third_place=bracket.third_place)

    new_at = _matches_by_position(new)
    new_by_entries = {_entries_of(m): m for m in new_at.values() if m.team1 and m.team2}
    for position, old in _matches_by_position(bracket).items():
        same_place = new_at.get(position)
        if same_place is not None:
            same_place.format_override = old.format_override
        if old.comment:
            target = new_by_entries.get(_entries_of(old)) if old.team1 and old.team2 else same_place
            if target is not None:
                target.comment = old.comment
    return new
