"""Swiss-style pairing for league rounds in which a side never changes.

Used by :class:`~.league.MexicanoLeague` in ``team_mode`` (1v1, or fixed pairs):
the whole round is one minimum-cost perfect matching.  ``PairingProblem.closeness``
(0 to 100) sets the balance between new opponents and opponents of near strength.

At 0 (the default) two sides that have met are paired again only when no
rematch-free pairing of the round exists.  Costs are compared strictly in this
order (see :meth:`RoundMatcher._edge_cost`): rematches, back-to-back rematches,
number of earlier meetings, round of the last meeting, skill-gap violations, the
template of a seeded option, closeness.

Above 0 a rematch has a price instead (:meth:`RoundMatcher._blended_cost`): it is
accepted when it brings the round's opponents enough closer.  At 100 only the
strength counts, and the meetings just break ties.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

import networkx as nx

Pair = frozenset[str]
Matching = frozenset[Pair]

# Estimates are floats; the matching needs integers to be exact.
_EST_SCALE = 1_000_000
# In a blended price one skill-gap violation outweighs everything else.
_VIOLATION_PRICE = 10_000.0
# From this pool size the matching first tries only the nearest opponents.
_PRUNE_FROM = 24
_PRUNED_NEIGHBOURS = 10
# Lookahead effort: how many later rounds, and how many random attempts each.
_LOOKAHEAD_ROUNDS = 6
_LOOKAHEAD_TRIES = 12
_LOOKAHEAD_FULL_SIDES = 24
_MAX_ALTERNATIVES = 12


@dataclass
class PairingProblem:
    """Everything the matching of one round needs.  Sides are identified by id."""

    # The sides to pair (an even number), best ranked first.
    order: list[str]
    estimates: dict[str, float]
    # Rounds in which two sides were paired (postponed matches included).
    meetings: dict[Pair, list[int]]
    round_number: int
    skill_gap: float | None = None
    # Lookahead: the sides expected in the next round, their matches so far, the
    # pairings of this round that are already fixed, and the rounds that follow
    # (``None`` = open-ended).
    active: list[str] = field(default_factory=list)
    played: dict[str, int] = field(default_factory=dict)
    fixed: list[Pair] = field(default_factory=list)
    rounds_left: int | None = None
    # 0 = new opponents first (strict) ... 100 = nearest strength, rematches are free.
    closeness: int = 0
    # The strength gap that weighs as much as a rematch of last round at closeness 50.
    gap_unit: float = 1.0


class RoundMatcher:
    """Finds the best pairing of a round and equally rematch-free alternatives."""

    def __init__(self, problem: PairingProblem):
        self.p = problem
        self._pos = {side: i for i, side in enumerate(problem.order)}
        self._size = len(problem.order) // 2
        # A local generator: the same standings always give the same pairing.
        self._rng = random.Random(0)
        self._future_cache: dict[Matching, int] = {}
        self._best_cache: dict[int, Matching] = {}
        self._variation_cache: dict[Matching, list[Matching]] = {}
        best = self._solve()
        assert best is not None
        self._history = self._history_cost(best)
        self._met = set(problem.meetings) | set(problem.fixed)
        self._horizon = self._lookahead_horizon() if self._history[0] == 0 and not problem.closeness else 0

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def best(self, template: int = 0) -> list[tuple[str, str]]:
        """The best pairing.  ``template`` 1/2 prefers 1v3 2v4 / 1v4 2v3 in each block of four."""
        return self._ordered(self._best(template))

    def alternatives(self, limit: int) -> list[list[tuple[str, str]]]:
        """Up to *limit* pairings, best first, all :meth:`_acceptable`."""
        best = self._best(0)
        target = self._future(best)
        found = {m for m in self._variations(best) if m != best and self._acceptable(m, target)}
        ranked = sorted(found, key=lambda m: (self._cost(m), self._ordered(m)))
        return [self._ordered(m) for m in [best, *ranked][:limit]]

    def seeded(self) -> list[tuple[int, list[tuple[str, str]]]]:
        """The seeded templates whose best pairing is :meth:`_acceptable`."""
        target = self._future(self._best(0))
        options = [(template, self._best(template)) for template in (0, 1, 2)]
        return [(template, self._ordered(m)) for template, m in options if self._acceptable(m, target)]

    def price(self, pairs: list[tuple[str, str]]) -> float:
        """Blended cost of a whole pairing (lower is better), used to rank proposals."""
        violations, _, blended, *_ = self._cost(frozenset(map(frozenset, pairs)))
        return violations * _VIOLATION_PRICE + blended / (100 * _EST_SCALE)

    # ------------------------------------------------------------------ #
    # Costs
    # ------------------------------------------------------------------ #

    def _pair_history(self, pair: Pair) -> tuple[int, int, int, int]:
        """(rematch, back-to-back, earlier meetings, last round): all zero for a new pairing."""
        rounds = self.p.meetings.get(pair)
        if not rounds:
            return 0, 0, 0, 0
        last = max(rounds)
        return 1, int(last >= self.p.round_number - 1), len(rounds), last

    def _breaks_skill_gap(self, a: str, b: str) -> bool:
        limit = self.p.skill_gap
        return limit is not None and abs(self.p.estimates[a] - self.p.estimates[b]) > limit

    def _edge_cost(self, pair: Pair, template: int) -> tuple[int, ...]:
        a, b = sorted(pair, key=self._pos.__getitem__)
        i, j = self._pos[a], self._pos[b]
        diff = abs(self.p.estimates[a] - self.p.estimates[b])
        gap = round(diff * _EST_SCALE)
        violation = int(self._breaks_skill_gap(a, b))
        off_template = int(template > 0 and not self._in_template(i, j, template))
        history = self._pair_history(pair)
        if self.p.closeness:
            return violation, off_template, self._blended_cost(pair, gap), *history, gap * gap, (j - i) ** 2
        return *history, violation, off_template, gap, gap * gap, (j - i) ** 2

    def _blended_cost(self, pair: Pair, gap: int) -> int:
        """Strength gap and earlier meetings in one price, weighted by ``closeness``.

        A meeting of *k* rounds ago costs 1/k, so an old pairing becomes cheap again.
        """
        repeats = sum(1 / max(1, self.p.round_number - met) for met in self.p.meetings.get(pair, ()))
        # Whole numbers, so that equal totals stay equal and the next cost part decides.
        return self.p.closeness * gap + (100 - self.p.closeness) * round(repeats * self.p.gap_unit * _EST_SCALE)

    def _in_template(self, i: int, j: int, template: int) -> bool:
        block = i - i % 4
        if block + 4 > 2 * self._size:
            return (i, j) == (block, block + 1)
        wanted = {(0, 2), (1, 3)} if template == 1 else {(0, 3), (1, 2)}
        return (i - block, j - block) in wanted

    def _cost(self, matching: Matching, template: int = 0) -> tuple[int, ...]:
        return tuple(map(sum, zip(*(self._edge_cost(pair, template) for pair in matching))))

    def _history_cost(self, matching: Matching) -> tuple[int, ...]:
        return tuple(map(sum, zip(*(self._pair_history(pair) for pair in matching))))

    def _acceptable(self, matching: Matching, future: int) -> bool:
        """Whether to offer *matching*: as good as the best one in history and lookahead.

        With a price on rematches the trade-off is the organizer's to make, so only
        pairings with more rematches than the best one are dropped.
        """
        if self.p.closeness:
            return self._history_cost(matching)[0] <= self._history[0]
        return self._history_cost(matching) == self._history and self._future(matching) >= future

    def _ordered(self, matching: Matching) -> list[tuple[str, str]]:
        """Matches as (higher ranked, lower ranked), highest ranked match first."""
        pairs = [tuple(sorted(pair, key=self._pos.__getitem__)) for pair in matching]
        return sorted(pairs, key=lambda pair: self._pos[pair[0]])

    # ------------------------------------------------------------------ #
    # Matching
    # ------------------------------------------------------------------ #

    def _solve(self, template: int = 0, without: Iterable[Pair] = ()) -> Matching | None:
        """Cheapest perfect matching that avoids the pairs in *without* (``None`` if impossible)."""
        order = self.p.order
        excluded = set(without)
        pairs = [frozenset((a, b)) for i, a in enumerate(order) for b in order[i + 1 :]]
        pairs = [pair for pair in pairs if pair not in excluded]
        fresh = [pair for pair in pairs if pair not in self.p.meetings]
        if len(order) > _PRUNE_FROM:
            options = self._nearest(fresh)
            if self.p.closeness:
                options = list({*options, *self._nearest(pairs)})
            near = self._cheapest(options, template)
            if near is not None and not self._violations(near):
                return near
        if self.p.closeness:
            return self._cheapest(pairs, template)
        return self._cheapest(fresh, template) or self._cheapest(pairs, template)

    def _violations(self, matching: Matching) -> int:
        return sum(self._breaks_skill_gap(*pair) for pair in matching)

    def _nearest(self, pairs: list[Pair]) -> list[Pair]:
        """For each side, only its closest possible opponents by rank."""
        options: dict[str, list[tuple[int, str, Pair]]] = {side: [] for side in self.p.order}
        for pair in pairs:
            a, b = pair
            distance = abs(self._pos[a] - self._pos[b])
            options[a].append((distance, b, pair))
            options[b].append((distance, a, pair))
        return list({entry[2] for rows in options.values() for entry in sorted(rows)[:_PRUNED_NEIGHBOURS]})

    def _cheapest(self, pairs: list[Pair], template: int) -> Matching | None:
        """Minimum-cost perfect matching on *pairs*, with the cost parts in strict priority."""
        if not pairs:
            return None
        costs = [self._edge_cost(pair, template) for pair in pairs]
        # Mixed-radix packing: one unit of a part outweighs any total of the parts after it.
        radix = [self._size * max(part) + 1 for part in zip(*costs)]
        packed = []
        for cost in costs:
            value = 0
            for part, base in zip(cost, radix):
                value = value * base + part
            packed.append(value)
        top = max(packed) + 1
        graph = nx.Graph()
        for pair, value in zip(pairs, packed):
            graph.add_edge(*sorted(pair), weight=top - value)
        found = nx.max_weight_matching(graph, maxcardinality=True)
        return frozenset(frozenset(edge) for edge in found) if len(found) == self._size else None

    def _variations(self, best: Matching) -> list[Matching]:
        """Pairings close to *best*: each one avoids one of its matches."""
        if best not in self._variation_cache:
            avoided = self._ordered(best)[:_MAX_ALTERNATIVES]
            variations = (self._solve(without=[frozenset(pair)]) for pair in avoided)
            self._variation_cache[best] = [m for m in variations if m is not None]
        return self._variation_cache[best]

    def _best(self, template: int) -> Matching:
        if template not in self._best_cache:
            self._best_cache[template] = self._find_best(template)
        return self._best_cache[template]

    def _find_best(self, template: int) -> Matching:
        best = self._solve(template)
        assert best is not None
        if self._future(best) >= self._future_goal:
            return best
        # The cheapest pairing leads to a forced rematch later: search for one that does not.
        candidates = {best, *self._variations(best), *self._random_matchings()}
        allowed = [m for m in candidates if self._history_cost(m) == self._history]
        return min(allowed, key=lambda m: (-self._future(m), self._cost(m, template), self._ordered(m)))

    # ------------------------------------------------------------------ #
    # Lookahead
    # ------------------------------------------------------------------ #

    def _lookahead_horizon(self) -> int:
        """How many later rounds to check; 0 when no choice now can force a rematch next round.

        A graph on n vertices whose minimum degree is at least n/2 has a perfect
        matching (Dirac), so the check starts only when the sides that have not
        met get scarce.
        """
        active = self.p.active
        if len(active) < 2 or self.p.rounds_left == 0:
            return 0
        pool = set(self.p.order)
        degree = min(
            sum(1 for b in active if b != a and frozenset((a, b)) not in self._met) - (a in pool) for a in active
        )
        idle = len(active) % 2
        if degree - idle >= (len(active) - idle) / 2:
            return 0
        if len(active) > _LOOKAHEAD_FULL_SIDES:
            return 1
        limits = [max(degree, 1), _LOOKAHEAD_ROUNDS]
        if self.p.rounds_left is not None:
            limits.append(self.p.rounds_left)
        return min(limits)

    @property
    def _future_goal(self) -> int:
        return self._horizon * (len(self.p.active) // 2) * len(self._next_idle())

    def _next_idle(self) -> list[str | None]:
        """Who may be left out of the next round: ``[None]`` for an even field, else the most played."""
        if len(self.p.active) % 2 == 0:
            return [None]
        pool = set(self.p.order) | {side for pair in self.p.fixed for side in pair}
        counts = {side: self.p.played.get(side, 0) + (side in pool) for side in self.p.active}
        most = max(counts.values())
        return [side for side in self.p.active if counts[side] == most]

    def _future(self, matching: Matching) -> int:
        """New pairings still possible in the next rounds after *matching* (higher is better)."""
        if not self._horizon:
            return 0
        cached = self._future_cache.get(matching)
        if cached is None:
            idle_options = self._next_idle()
            goal = self._horizon * (len(self.p.active) // 2)
            cached = 0
            for idle in idle_options:
                best = 0
                for _ in range(_LOOKAHEAD_TRIES if self._horizon > 1 else 1):
                    rounds = self._rollout(self._met | matching, idle)
                    best = max(best, sum(map(len, rounds)))
                    if best >= goal:
                        break
                cached += best
            self._future_cache[matching] = cached
        return cached

    def _rollout(self, met: set[Pair], idle: str | None) -> list[Matching]:
        """Random rematch-free rounds after *met*, until one cannot be completed."""
        sides = list(self.p.active)
        rested = []
        rounds: list[Matching] = []
        for _ in range(self._horizon):
            if len(sides) % 2:
                if rounds:
                    idle = self._rng.choice([side for side in sides if side not in rested])
                rested.append(idle)
            playing = [side for side in sides if side != idle]
            found = self._random_matching(playing, met)
            rounds.append(found)
            if len(found) < len(playing) // 2:
                break
            met = met | found
        return rounds

    def _random_matching(self, sides: list[str], met: set[Pair]) -> Matching:
        """A random largest matching of *sides* without the pairs in *met*."""
        graph = nx.Graph()
        graph.add_nodes_from(sides)
        for i, a in enumerate(sides):
            for b in sides[i + 1 :]:
                if frozenset((a, b)) not in met:
                    graph.add_edge(a, b, weight=self._rng.randrange(1, 1000))
        return frozenset(frozenset(edge) for edge in nx.max_weight_matching(graph, maxcardinality=True))

    def _random_matchings(self) -> Iterator[Matching]:
        for _ in range(_LOOKAHEAD_TRIES if self._horizon > 1 else 4):
            found = self._random_matching(self.p.order, self._met)
            if len(found) == self._size:
                yield found
