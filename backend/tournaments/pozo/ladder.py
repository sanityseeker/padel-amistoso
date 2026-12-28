"""Rules of the Pozo ladder, on ids only.

An *entry* is what keeps its identity for the whole event: a player, or a fixed team
(``team_mode``, which 1 v 1 uses too).  Position 1 is the top court.

Nothing is stored beside the rounds: partners, rest counts and places are derived from
them, and every draw uses ``Random(f"{seed}:{round}")``.  So the same rounds, roster and
seed always give the same draw, and undo plus next round cannot "roll again".
"""

from __future__ import annotations

import random
from collections.abc import Collection, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ..elo import DEFAULT_RATING, team_rating

Team = tuple[str, ...]


class LadderMatch(BaseModel):
    """One court of one round.  ``winner`` is all that movement needs from a result."""

    model_config = ConfigDict(frozen=True)

    team1: Team
    team2: Team
    winner: Literal[1, 2] | None = None


class LadderRound(BaseModel):
    """One round: ``courts[0]`` is the top court, ``rests`` has the longest wait first."""

    model_config = ConfigDict(frozen=True)

    courts: tuple[LadderMatch, ...]
    rests: tuple[str, ...] = ()
    shuffled: bool = False


class FirstDraw(BaseModel):
    """What round 1 takes into account.  Later rounds only follow results."""

    model_config = ConfigDict(frozen=True)

    pairs: tuple[Team, ...] = ()  # partners chosen before the start; individual entry only
    by_rating: bool = False
    ratings: dict[str, float] = {}  # by entry; one without a rating counts as DEFAULT_RATING


class Placement(BaseModel):
    """A row of the table.  ``position`` is the court the last result leads to."""

    model_config = ConfigDict(frozen=True)

    id: str
    place: int | None  # None: left the event
    position: int | None = None  # None: rests, or left


class PartnerHistory(BaseModel):
    """Who played with whom, derived from the rounds."""

    model_config = ConfigDict(frozen=True)

    times: dict[Team, int] = {}
    last_round: dict[Team, int] = {}
    last_partner: dict[str, str] = {}  # partner in that player's latest match


class _Arrival(BaseModel):
    """An entry on its way from one round to the next."""

    model_config = ConfigDict(frozen=True)

    id: str
    won: bool
    origin: int  # court index of the match just played
    team: Team


def per_court(team_mode: bool) -> int:
    """Entries on one court."""
    return 2 if team_mode else 4


def courts_in_play(entries: int, courts: int, team_mode: bool) -> int:
    """Courts that can be filled."""
    return min(courts, entries // per_court(team_mode))


def check_new_ladder(entries: int, courts: int, team_mode: bool) -> None:
    """Refuse a new event where nobody could move.

    A running event may drop to one court, so :func:`draw_round` accepts that.
    """
    if courts_in_play(entries, courts, team_mode) < 2:
        raise ValueError("A Pozo needs at least 2 courts.")


def is_shuffle_round(shuffled: Sequence[bool], shuffle_every: int) -> bool:
    """Whether the round after ``shuffled`` (one flag per drawn round) changes partners.

    Counted from the last shuffled round, so that a new interval applies from the next draw.
    """
    number = len(shuffled) + 1
    last = next((i + 1 for i in range(len(shuffled) - 1, -1, -1) if shuffled[i]), 1)
    return number > 1 and shuffle_every > 0 and number - last >= shuffle_every


def next_shuffle_round(shuffled: Sequence[bool], shuffle_every: int) -> int | None:
    """Number of the first round not drawn yet that changes partners; ``None`` with interval 0."""
    if shuffle_every <= 0:
        return None
    last = next((i + 1 for i in range(len(shuffled) - 1, -1, -1) if shuffled[i]), 1)
    return max(len(shuffled) + 1, last + shuffle_every)


def rest_counts(rounds: Sequence[LadderRound]) -> dict[str, int]:
    """Rounds rested by each entry that has rested."""
    counts: dict[str, int] = {}
    for ladder_round in rounds:
        for entry in ladder_round.rests:
            counts[entry] = counts.get(entry, 0) + 1
    return counts


def partner_history(rounds: Sequence[LadderRound]) -> PartnerHistory:
    """Partner counts of individual events (fixed teams have no partners here)."""
    times: dict[Team, int] = {}
    last_round: dict[Team, int] = {}
    last_partner: dict[str, str] = {}
    for number, ladder_round in enumerate(rounds, start=1):
        for match in ladder_round.courts:
            for team in (match.team1, match.team2):
                if len(team) != 2:
                    continue
                key = _pair(*team)
                times[key] = times.get(key, 0) + 1
                last_round[key] = number
                last_partner[team[0]], last_partner[team[1]] = team[1], team[0]
    return PartnerHistory(times=times, last_round=last_round, last_partner=last_partner)


def split(four: Sequence[str], shuffle: bool, history: PartnerHistory, rng: random.Random) -> tuple[Team, Team]:
    """Make two pairs of four players.

    A shuffle round parts the pairs that just played together; any other round keeps them.
    Then the pairs that played together least often, then longest ago, then chance.
    """
    a, b, c, d = four
    options = [((a, b), (c, d)), ((a, c), (b, d)), ((a, d), (b, c))]

    def cost(teams: tuple[Team, Team]) -> tuple[tuple[int, ...], int, list[int], float]:
        partner = history.last_partner
        hits = [(partner.get(x) == y) + (partner.get(y) == x) for x, y in teams]
        mutual = sum(h == 2 for h in hits)
        # One-sided: the partner of x has played with someone else since.
        kept = (mutual, sum(h == 1 for h in hits)) if shuffle else (-mutual,)
        keys = [_pair(*team) for team in teams]
        return (
            kept,
            sum(history.times.get(key, 0) for key in keys),
            sorted((history.last_round.get(key, 0) for key in keys), reverse=True),
            rng.random(),
        )

    return min(options, key=cost)


def draw_round(
    rounds: Sequence[LadderRound],
    entries: Sequence[str],
    courts: int,
    *,
    team_mode: bool,
    shuffle_every: int,
    seed: int,
    first: FirstDraw = FirstDraw(),
) -> LadderRound:
    """Draw the round after ``rounds``.

    Args:
        rounds: All drawn rounds, oldest first; the last one needs every winner.
        entries: The active roster in a stable order, late arrivals included.
        courts: Courts the organizer offers now.
        team_mode: Entries are fixed teams or 1 v 1 players.
        shuffle_every: Rounds a pair stays together (0 = always).  Ignored in team mode.
        seed: Seed of the event.
        first: Pairs and ratings for round 1.

    Returns:
        The new round, without results.

    Raises:
        ValueError: Not enough entries for one match, a repeated entry, or a missing result.
    """
    size = per_court(team_mode)
    entries = list(entries)
    if len(set(entries)) != len(entries):
        raise ValueError("An entry is listed twice.")
    n = courts_in_play(len(entries), courts, team_mode)
    if n < 1:
        raise ValueError("Not enough players for a match.")
    rng = random.Random(f"{seed}:{len(rounds) + 1}")
    if not rounds:
        return _first_round(entries, n, size, rng, first)

    previous = rounds[-1]
    arrivals = _move(previous, set(entries))
    n_before = len(previous.courts)
    # Courts above the new bottom keep their arrivals; everyone else is due on the bottom.
    upper = [list(arrivals[k]) if k < len(arrivals) else [] for k in range(n - 1)]
    due = [arrival for court in arrivals[n - 1 :] for arrival in court]

    seen = set(previous.rests) | {p for m in previous.courts for p in m.team1 + m.team2}
    active = set(entries)
    old = [entry for entry in previous.rests if entry in active]
    late = [entry for entry in entries if entry not in seen]
    queue = old + late

    free = n * size - sum(len(court) for court in upper)
    resting = len(entries) - n * size
    # At most one court of people starts to rest.  More only when the due people do not fit:
    # courts were closed, and those who waited come back first.
    new_rests = min(resting, len(due), max(size, len(due) - free + min(len(queue), size)))
    rested = _choose_rests(due, new_rests, rest_counts(rounds), n_before - 1, size // 2, rng)

    back = free - (len(due) - new_rests)
    returning, waiting = queue[:back], queue[back:]
    spare = [arrival for arrival in due if arrival.id not in rested]
    winners = [arrival.id for arrival in spare if arrival.won]
    losers = [arrival.id for arrival in spare if not arrival.won]
    returned = [entry for entry in returning if entry in old]
    newcomers = [entry for entry in returning if entry not in old]
    # Late arrivals are last, so they start as low as possible.
    if team_mode:
        pool = winners + returned + losers + newcomers
    else:
        pool = returned + winners + losers + newcomers

    ladder = [[arrival.id for arrival in court] for court in upper]
    if team_mode:
        _move_teams_up(upper, ladder, pool)
    else:
        for court in ladder:
            while len(court) < size:
                court.append(pool.pop(0))
    ladder.append(pool)

    shuffle = not team_mode and is_shuffle_round([r.shuffled for r in rounds], shuffle_every)
    history = partner_history(rounds)
    matches: list[LadderMatch] = []
    for court in ladder:
        if team_mode:
            team1, team2 = (court[0],), (court[1],)
        else:
            team1, team2 = split(court, shuffle, history, rng)
        matches.append(LadderMatch(team1=team1, team2=team2))
    return LadderRound(courts=tuple(matches), rests=(*waiting, *rested), shuffled=shuffle)


def places(rounds: Sequence[LadderRound], entries: Sequence[str]) -> list[Placement]:
    """The table after the last of ``rounds``, which needs every winner.

    The last result moves everyone once more.  Partners share a place; then come those who
    rest (one shared place), then those who left (no place, latest first).
    """
    if not rounds:
        return [Placement(id=entry, place=1) for entry in entries]
    last = rounds[-1]
    active = set(entries)
    table: list[Placement] = []
    listed: set[str] = set()
    place = 0
    previous_team: tuple[Team, bool] | None = None
    for position, court in enumerate(_move(last, active), start=1):
        for arrival in court:
            if (arrival.team, arrival.won) != previous_team:
                place = len(table) + 1
                previous_team = (arrival.team, arrival.won)
            table.append(Placement(id=arrival.id, place=place, position=position))
            listed.add(arrival.id)

    playing = len(table)
    for entry in [*last.rests, *entries]:
        if entry in active and entry not in listed:
            table.append(Placement(id=entry, place=playing + 1))
            listed.add(entry)

    for ladder_round in reversed(rounds):
        for entry in [p for m in ladder_round.courts for p in m.team1 + m.team2] + list(ladder_round.rests):
            if entry not in active and entry not in listed:
                table.append(Placement(id=entry, place=None))
                listed.add(entry)
    return table


def _pair(a: str, b: str) -> Team:
    return (a, b) if a < b else (b, a)


def _first_round(entries: list[str], n: int, size: int, rng: random.Random, first: FirstDraw) -> LadderRound:
    """Two teams per court, filled from the top court; the teams that are left rest.

    Teams are in random order, or strongest first.  By rating, players without a partner are
    grouped in fours (1st with 4th, 2nd with 3rd), so that a court is even.
    """

    def rating(team: Team) -> float:
        return team_rating([first.ratings.get(entry, DEFAULT_RATING) for entry in team])

    order = list(entries)
    rng.shuffle(order)
    if first.by_rating:
        order.sort(key=lambda entry: -rating((entry,)))  # stable: equal ratings stay in random order

    if size == 2:
        teams: list[Team] = [(entry,) for entry in order]
        odd: list[str] = []
    else:
        active = set(entries)
        # A pair that lost a player before the draw is no pair any more.
        chosen = [pair for pair in first.pairs if active.issuperset(pair)]
        paired = {entry for pair in chosen for entry in pair}
        singles = [entry for entry in order if entry not in paired]
        odd = [singles.pop()] if len(singles) % 2 else []
        if first.by_rating:
            for i in range(0, len(singles) - 3, 4):
                singles[i + 1], singles[i + 3] = singles[i + 3], singles[i + 1]
        teams = [*chosen, *((singles[i], singles[i + 1]) for i in range(0, len(singles), 2))]
        if chosen:
            rng.shuffle(teams)
    if first.by_rating:
        teams.sort(key=lambda team: -rating(team))

    courts = tuple(LadderMatch(team1=teams[2 * k], team2=teams[2 * k + 1]) for k in range(n))
    return LadderRound(courts=courts, rests=(*(entry for team in teams[2 * n :] for entry in team), *odd))


def _move(previous: LadderRound, active: Collection[str]) -> list[list[_Arrival]]:
    """Winners one court up, losers one down, the ends stay.

    Each list is in ladder order: who played higher comes first.  Leavers are dropped.
    """
    bottom = len(previous.courts) - 1
    arrivals: list[list[_Arrival]] = [[] for _ in previous.courts]
    for k, match in enumerate(previous.courts):
        if match.winner is None:
            raise ValueError("Every match of the round needs a result.")
        teams = (match.team1, match.team2) if match.winner == 1 else (match.team2, match.team1)
        for team, won in zip(teams, (True, False)):
            target = max(0, k - 1) if won else min(bottom, k + 1)
            arrivals[target] += [_Arrival(id=p, won=won, origin=k, team=team) for p in team if p in active]
    return arrivals


def _choose_rests(
    due: list[_Arrival], count: int, rests: dict[str, int], old_bottom: int, pair_size: int, rng: random.Random
) -> list[str]:
    """Pick who of the bottom court rests: losers, then fewest rests, then the old bottom court.

    Whole pairs go first, so that they return as a pair; a single only for a place left over.
    """
    draw = {arrival.id: rng.random() for arrival in due}

    def rank(members: list[_Arrival]) -> tuple[bool, int, bool, float]:
        first = members[0]
        total = sum(rests.get(m.id, 0) for m in members)
        return (first.won, total, first.origin != old_bottom, draw[first.id])

    groups: dict[tuple[Team, bool], list[_Arrival]] = {}
    for arrival in due:
        groups.setdefault((arrival.team, arrival.won), []).append(arrival)
    chosen: list[str] = []
    # Losers before winners (winners are only due when courts were closed).
    for won in (False, True):
        whole = [g for g in groups.values() if len(g) == pair_size and g[0].won == won]
        for group in sorted(whole, key=rank):
            if count - len(chosen) >= pair_size:
                chosen += [m.id for m in group]
        singles = sorted((a for a in due if a.won == won and a.id not in chosen), key=lambda a: rank([a]))
        chosen += [a.id for a in singles[: count - len(chosen)]]
    return chosen


def _move_teams_up(upper: list[list[_Arrival]], ladder: list[list[str]], pool: list[str]) -> None:
    """Fill the gaps of fixed teams by moving the best team below up, court by court.

    ``pool`` is the bottom court and the people who come back, best first.
    """
    for k, court in enumerate(ladder):
        while len(court) < 2:
            below = next((j for j in range(k + 1, len(ladder)) if ladder[j]), None)
            if below is None:
                court.append(pool.pop(0))
                continue
            winners = {a.id for a in upper[below] if a.won}
            best = next((team for team in ladder[below] if team in winners), ladder[below][0])
            ladder[below].remove(best)
            court.append(best)
