"""Mexicano League: a multi-round, full-match (sets) variant of Mexicano.

A league round is a *match day*: the organiser drafts pairings for a time window,
publishes them, players play whenever they can before the deadline, and the
organiser closes the round.  There are no courts and no sit-out rotation.

Differences from session Mexicano (which is unchanged):

* Matches are full matches scored in sets (``record_result_sets``); points scores
  are rejected.
* Standings give league points: win 3, loss in the deciding set 1, loss 0
  (configurable in :class:`LeagueConfig`).  Rank is points per match, then the
  matches between level players (:mod:`..tiebreak`; leagues past their rounds
  before this rule skip it), set difference per match, game difference per
  match, Buchholz.  When everybody has played the same number of matches,
  totals are used.
* The pairing pool of a round is the available, active players.  When the pool
  does not fill whole matches, the extras are left out automatically: most
  matches played first, then lowest rank.  Nothing is tracked about it.
* Pairing: in ``team_mode`` (1v1, fixed pairs) a round is one Swiss-style matching
  (:mod:`.league_pairing`).  By default sides that have met are paired again only when
  the round cannot avoid it; ``LeagueConfig.pairing_closeness`` trades new opponents
  for opponents of near strength.  Individual 2v2 players use the Mexicano grouping, which
  additionally never repeats an exact match while the round can avoid it.
* Lifecycle: ``create_draft`` -> ``publish`` -> ``close_round``.  Round N must be
  closed before round N+1 can be drafted.  Unplayed matches are resolved at
  close: postpone (stays open, can be scored later), walkover, or annul.
* Players can be flagged unavailable for the current round or the next one;
  ``regenerate`` re-pairs a draft or published round without touching locked
  matches.

Everything that standings and repeat history need is derived from the matches
(:meth:`MexicanoLeague._recompute`), so scoring, clearing and re-scoring can
never drift.
"""

from __future__ import annotations

import itertools
import random
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...models import Match, MatchStatus, MexPhase, Player, SetDecider, SitOutStrategy, reset_match_result
from .. import pairing as pairing_mod
from ..elo import compute_expected_score
from ..errors import MatchClearBlocked
from ..set_format import games_from_sets, totals_from_sets, validate_match_sets
from ..tiebreak import TieRule, rank_ids, side_result
from . import MexicanoTournament
from .league_pairing import PairingProblem, RoundMatcher


class RoundStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    CLOSED = "closed"


class ResolutionAction(StrEnum):
    POSTPONE = "postpone"
    WALKOVER = "walkover"
    ANNUL = "annul"


class LeagueConfig(BaseModel):
    """League scoring and format settings."""

    model_config = ConfigDict(frozen=True)

    def __setstate__(self, state: dict) -> None:
        """Fill fields added after a config was pickled with their defaults."""
        defaults = {name: f.default for name, f in type(self).model_fields.items() if not f.is_required()}
        # pydantic's own __setstate__ also restores __pydantic_private__/__pydantic_extra__;
        # without them the loaded config cannot be pickled again (the next save fails).
        super().__setstate__({**state, "__dict__": {**defaults, **state.get("__dict__", {})}})

    win_points: int = Field(default=3, ge=0)
    third_set_loss_points: int = Field(default=1, ge=0)
    loss_points: int = Field(default=0, ge=0)
    # Sets per match: best of 1 or best of 3.
    best_of: Literal[1, 3] = 3
    games_per_set: int = Field(default=6, ge=1)
    decider: SetDecider = SetDecider.FULL_SET
    # Players with fewer matches than this share of the busiest player rank below
    # the others.  0 disables it (no absence penalty).
    min_participation_pct: int = Field(default=0, ge=0, le=100)
    # False: a walkover leaves the winner's record and average as they were (a no-show
    # neither helps nor hurts them).  The side that did not play always gets the loss.
    walkover_win_counts: bool = False
    # Weight of the game difference per match in the pairing estimate.
    pairing_game_diff_weight: float = Field(default=0.1, ge=0.0)
    # 1v1 and fixed pairs: 0 pairs new opponents first (a rematch only when unavoidable),
    # 100 pairs the nearest strength and ignores earlier meetings.
    pairing_closeness: int = Field(default=0, ge=0, le=100)


class UnavailabilityFlag(BaseModel):
    """A player's "can't play this round" flag."""

    note: str = ""
    flagged_at: float = Field(default_factory=time.time)


class MatchSnapshot(BaseModel):
    """The teams of a match, kept after the match itself is gone."""

    match_id: str
    team1_ids: list[str]
    team2_ids: list[str]


class RoundInfo(BaseModel):
    """League data of one round (= one match day)."""

    round_number: int
    # Unix timestamps, like Match.scored_at.
    window_start: float | None = None
    deadline: float | None = None
    available_ids: list[str] = Field(default_factory=list)
    status: RoundStatus = RoundStatus.DRAFT
    unavailable_flags: dict[str, UnavailabilityFlag] = Field(default_factory=dict)
    regenerated_count: int = 0
    annulled: list[MatchSnapshot] = Field(default_factory=list)


class MatchResolution(BaseModel):
    """What to do with an unplayed match when a round closes."""

    action: ResolutionAction
    # Walkover only: which team wins (1 or 2).
    winner_team: Literal[1, 2] | None = None

    @model_validator(mode="after")
    def _check(self) -> MatchResolution:
        if self.action == ResolutionAction.WALKOVER and self.winner_team is None:
            raise ValueError("A walkover needs winner_team (1 or 2)")
        return self


class CloseRoundResult(BaseModel):
    round_number: int
    postponed_ids: list[str] = Field(default_factory=list)
    walkover_ids: list[str] = Field(default_factory=list)
    annulled_ids: list[str] = Field(default_factory=list)


class RegenerateResult(BaseModel):
    """What a regeneration changed (phase 2 notifies the players involved)."""

    round_number: int
    scope: str
    removed: list[MatchSnapshot] = Field(default_factory=list)
    added: list[MatchSnapshot] = Field(default_factory=list)
    # Players who were in a discarded match or were added with extra_ids.
    affected_player_ids: list[str] = Field(default_factory=list)
    left_out_ids: list[str] = Field(default_factory=list)
    regenerated_count: int = 0


@dataclass
class LeagueStats:
    """Derived per-player league totals."""

    played: int = 0
    wins: int = 0
    losses: int = 0
    third_set_losses: int = 0
    points: int = 0
    sets_won: int = 0
    sets_lost: int = 0
    games_won: int = 0
    games_lost: int = 0
    buchholz: int = 0
    # Walkover wins left out of the totals above (``walkover_win_counts`` is off).
    walkover_wins: int = 0
    # The same totals without walkovers: a no-show says nothing about strength, so the
    # pairing estimate ignores it.  The standings count it.
    rated_played: int = 0
    rated_points: int = 0
    rated_game_diff: int = 0

    @property
    def participation(self) -> int:
        """Matches the player was there for: an uncounted walkover win is not an absence."""
        return self.played + self.walkover_wins

    @property
    def set_diff(self) -> int:
        return self.sets_won - self.sets_lost

    @property
    def game_diff(self) -> int:
        return self.games_won - self.games_lost


def _snapshot(m: Match) -> MatchSnapshot:
    return MatchSnapshot(match_id=m.id, team1_ids=[p.id for p in m.team1], team2_ids=[p.id for p in m.team2])


def _match_player_ids(m: Match) -> set[str]:
    return {p.id for p in m.team1} | {p.id for p in m.team2}


class MexicanoLeague(MexicanoTournament):
    """Mexicano variant played over many match days with full set scores."""

    def __init__(
        self,
        players: list[Player],
        courts: Sequence | None = None,
        *,
        league_config: LeagueConfig | None = None,
        **kwargs: object,
    ):
        super().__init__(players, list(courts or []), **kwargs)  # type: ignore[arg-type]
        self.tie_rule: TieRule = TieRule.HEAD_TO_HEAD
        self.league_config: LeagueConfig = league_config or LeagueConfig()
        self._round_info: dict[int, RoundInfo] = {}
        self._pending_flags: dict[int, dict[str, UnavailabilityFlag]] = {}
        self._pool_override: list[Player] | None = None
        self._recompute()

    def __setstate__(self, state: dict) -> None:
        """Choose the tie rule of a league pickled without one.

        A league whose rounds are still open takes head-to-head; one past that
        stage keeps its exact order.  Decided once at load, from the saved phase.
        """
        self.__dict__.update(state)
        if "tie_rule" not in state:
            open_stage = state.get("_phase", MexPhase.MEXICANO) == MexPhase.MEXICANO and not state.get(
                "_mexicano_ended", False
            )
            self.tie_rule = TieRule.HEAD_TO_HEAD if open_stage else TieRule.DIFFERENCE

    def __getattr__(self, name: str) -> object:
        """Defaults for attributes missing from older pickles of this class."""
        factories = {
            "league_config": LeagueConfig,
            "_round_info": dict,
            "_pending_flags": dict,
            "_pool_override": lambda: None,
        }
        if name in factories:
            value = factories[name]()
            object.__setattr__(self, name, value)
            return value
        if name == "_league_stats":
            self._recompute()
            return self.__dict__["_league_stats"]
        if name == "_met_matches":
            self._rebuild_history()
            return self.__dict__["_met_matches"]
        return super().__getattr__(name)

    # ------------------------------------------------------------------ #
    # Derived state
    # ------------------------------------------------------------------ #

    def _recompute(self) -> None:
        """Rebuild standings, credits and repeat history from the matches."""
        done = [m for m in self.all_matches() if m.status == MatchStatus.COMPLETED and m.sets]
        stats, credits = self._derive_stats(done)
        self._league_stats = stats
        self.scores = {pid: st.points for pid, st in stats.items()}
        self._raw_scores = dict(self.scores)
        self._matches_played = {pid: st.played for pid, st in stats.items()}
        self._wins = {pid: st.wins for pid, st in stats.items()}
        self._losses = {pid: st.losses for pid, st in stats.items()}
        self._draws = {pid: 0 for pid in stats}
        self._match_credits = credits
        self._rebuild_history()
        self._est_cache = None

    def update_league_config(
        self, *, walkover_win_counts: bool | None = None, pairing_closeness: int | None = None
    ) -> None:
        """Change the settings that may change while the league runs (``None`` keeps a value).

        The standings are rebuilt.  The pairing balance applies from the next draft or
        regeneration.
        """
        changes = {"walkover_win_counts": walkover_win_counts, "pairing_closeness": pairing_closeness}
        changes = {name: value for name, value in changes.items() if value is not None}
        self.league_config = LeagueConfig.model_validate(self.league_config.model_dump() | changes)
        self._recompute()
        self._pending_proposals.clear()

    def ranks_through_round(self, round_n: int) -> dict[str, int]:
        """League rank of each active player counting only the matches of rounds 1..*round_n*.

        Uses the same ordering as :meth:`leaderboard` (the Player Hub path shows it per round).
        A postponed match counts in its own round once it has a score.
        """
        done = [
            m
            for m in self.all_matches()
            if m.status == MatchStatus.COMPLETED and m.sets and (m.round_number or 0) <= round_n
        ]
        saved = (self._league_stats, self._est_cache)
        try:
            self._league_stats, _ = self._derive_stats(done)
            self._est_cache = None
            return {e["player_id"]: e["rank"] for e in self._board(done) if e["rank"] is not None}
        finally:
            self._league_stats, self._est_cache = saved

    def _derive_stats(self, done: list[Match]) -> tuple[dict[str, LeagueStats], dict[str, dict[str, dict]]]:
        """League totals and per-match credits of the completed matches *done*."""
        cfg = self.league_config
        stats = {pid: LeagueStats() for pid in self._player_map}
        credits: dict[str, dict[str, dict]] = {}

        for m in done:
            sets = [(int(a), int(b)) for a, b in (m.sets or [])]
            sets1 = sum(1 for a, b in sets if a > b)
            sets2 = sum(1 for a, b in sets if b > a)
            games1, games2 = games_from_sets(sets, m.decider)
            # A single-set match has no deciding set: its loser gets the plain loss points.
            went_distance = len(sets) == 3
            winner = 1 if sets1 > sets2 else 2
            for side, team, sw, sl, gw, gl in (
                (1, m.team1, sets1, sets2, games1, games2),
                (2, m.team2, sets2, sets1, games2, games1),
            ):
                won = winner == side
                if won:
                    pts = cfg.win_points
                elif went_distance:
                    pts = cfg.third_set_loss_points
                else:
                    pts = cfg.loss_points
                uncounted = m.walkover and won and not cfg.walkover_win_counts
                if uncounted:
                    pts = 0
                for p in team:
                    st = stats.setdefault(p.id, LeagueStats())
                    credits.setdefault(m.id, {})[p.id] = {
                        "raw": pts,
                        "scale": 1.0,
                        "relative_strength": 0.0,
                        "strength_mult": 1.0,
                        "loss_disc": 1.0,
                        "win_bonus": 0,
                        "final": pts,
                    }
                    if uncounted:
                        st.walkover_wins += 1
                        continue
                    st.played += 1
                    st.points += pts
                    st.sets_won += sw
                    st.sets_lost += sl
                    st.games_won += gw
                    st.games_lost += gl
                    if not m.walkover:
                        st.rated_played += 1
                        st.rated_points += pts
                        st.rated_game_diff += gw - gl
                    if won:
                        st.wins += 1
                    else:
                        st.losses += 1
                        st.third_set_losses += 1 if went_distance else 0
        for m in done:
            for mine, theirs in ((m.team1, m.team2), (m.team2, m.team1)):
                if m.walkover and not cfg.walkover_win_counts and m.winner_team is mine:
                    continue
                for p in mine:
                    stats[p.id].buchholz += sum(stats[o.id].points for o in theirs)
        return stats, credits

    def _rebuild_history(self) -> None:
        """Partner/opponent history: played matches plus postponed pairings, tagged by round."""
        from collections import defaultdict

        ids = list(self._player_map)
        self._partner_history = {pid: defaultdict(int) for pid in ids}
        self._opponent_history = {pid: defaultdict(int) for pid in ids}
        self._partner_history_rounds = {pid: defaultdict(list) for pid in ids}
        self._opponent_history_rounds = {pid: defaultdict(list) for pid in ids}
        self._met_matches: set[frozenset[frozenset[str]]] = set()
        for m in self.all_matches():
            if m.status == MatchStatus.COMPLETED or m.postponed:
                self._update_history(m.team1, m.team2, m.round_number)
                self._met_matches.add(self._match_fingerprint([p.id for p in m.team1], [p.id for p in m.team2]))

    def _stats(self, pid: str) -> LeagueStats:
        return self._league_stats.get(pid) or LeagueStats()

    def _strength_as_points(self, initial: dict[str, float]) -> dict[str, float]:
        """League points per match each player expects, from ELO-scale strengths.

        ``win_points`` times the ELO expected score against the field average.
        Seeds players without matches (late joiners included) on the same
        per-match scale as the played estimates.
        """
        from ..elo import DEFAULT_RATING

        values = {pid: float(initial.get(pid, DEFAULT_RATING)) for pid in self.scores}
        if not values:
            return {}
        mean = sum(values.values()) / len(values)
        return {pid: self.league_config.win_points * compute_expected_score(v, mean) for pid, v in values.items()}

    def _estimated_scores(self) -> dict[str, float]:
        """Pairing estimate per player: (league points + w * game diff) per match.

        Walkovers are ignored.  Players without a played match use their ELO seed
        (:meth:`_strength_as_points`).
        """
        if self._est_cache is not None:
            return self._est_cache
        cfg = self.league_config
        seeds = self._strength_as_points(self.initial_strength or {})
        est: dict[str, float] = {}
        for pid in self.scores:
            st = self._stats(pid)
            if st.rated_played > 0:
                est[pid] = (st.rated_points + cfg.pairing_game_diff_weight * st.rated_game_diff) / st.rated_played
            else:
                est[pid] = seeds.get(pid, cfg.win_points * 0.5)
        self._est_cache = est
        return est

    def _balance_scores(self) -> dict[str, int | float]:
        """Average league points, projected to the most matches played (walkovers ignored).

        Totals would make a player who missed rounds look weak.  With equal match
        counts this equals the totals, so ``balance_tolerance`` keeps its meaning.
        """
        most = max((self._stats(pid).rated_played for pid in self.scores), default=0)
        est = self._estimated_scores()
        return {
            pid: st.rated_points * most / st.rated_played if st.rated_played else est[pid] * most
            for pid in self.scores
            for st in (self._stats(pid),)
        }

    def _playoff_points(self) -> dict[str, float]:
        """League points on the scale of the table, not the per-match pairing estimate."""
        return {pid: float(points) for pid, points in self._balance_scores().items()}

    def _buchholz_score(self, player_id: str) -> float:
        return float(self._stats(player_id).buchholz)

    # ------------------------------------------------------------------ #
    # Leaderboard
    # ------------------------------------------------------------------ #

    def _absence_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for info in self._round_info.values():
            for pid in info.unavailable_flags:
                counts[pid] = counts.get(pid, 0) + 1
        return counts

    def _league_row(self, p: Player, est: dict[str, float], absences: dict[str, int], removed: bool) -> dict:
        st = self._stats(p.id)
        ppm = st.points / st.played if st.played else 0.0
        return {
            "player": p.name,
            "player_id": p.id,
            "total_points": st.points,
            "league_points": st.points,
            "estimated_points": round(est.get(p.id, 0.0), 3),
            "matches_played": st.played,
            "avg_points": round(ppm, 3),
            "points_per_match": round(ppm, 3),
            "sat_out": 0,
            "wins": st.wins,
            "draws": 0,
            "losses": st.losses,
            "third_set_losses": st.third_set_losses,
            "sets_won": st.sets_won,
            "sets_lost": st.sets_lost,
            "set_diff": st.set_diff,
            "games_won": st.games_won,
            "games_lost": st.games_lost,
            "game_diff": st.game_diff,
            "buchholz": round(float(st.buchholz), 2),
            "absences": absences.get(p.id, 0),
            "removed": removed,
        }

    def leaderboard(self) -> list[dict]:
        """League standings; keeps the keys session Mexicano consumers read."""
        return self._board([m for m in self.all_matches() if m.status == MatchStatus.COMPLETED and m.sets])

    def _board(self, done: list[Match]) -> list[dict]:
        """Ranked rows for the current stats; *done* are the matches behind them.

        Points come first (after the participation minimum).  Under head-to-head
        the matches between level players decide next, then set and game
        difference, Buchholz and the estimate.
        """
        cfg = self.league_config
        est = self._estimated_scores()
        absences = self._absence_counts()
        board = [self._league_row(p, est, absences, False) for p in self.players]

        busiest = max((self._stats(e["player_id"]).participation for e in board), default=0)
        ranked_by_avg = len({e["matches_played"] for e in board}) > 1

        def qualified(e: dict) -> bool:
            return self._stats(e["player_id"]).participation * 100 >= cfg.min_participation_pct * busiest

        def key(e: dict) -> tuple:
            played = e["matches_played"]
            tail = (-e["buchholz"], -e["estimated_points"])
            if ranked_by_avg:
                div = played or 1
                return (not qualified(e), -e["points_per_match"], -e["set_diff"] / div, -e["game_diff"] / div, *tail)
            return (not qualified(e), -e["league_points"], -e["set_diff"], -e["game_diff"], *tail)

        if self.tie_rule == TieRule.DIFFERENCE:
            board.sort(key=key)
        else:
            board = self._head_to_head_order(board, done, ranked_by_avg, qualified)
        for i, e in enumerate(board):
            e["rank"] = i + 1
            e["ranked_by_avg"] = ranked_by_avg
            e["qualified"] = qualified(e)
        for p in getattr(self, "_removed_players", []):
            row = self._league_row(p, est, absences, True)
            row.update(rank=None, ranked_by_avg=ranked_by_avg, qualified=False)
            board.append(row)
        return board

    def _head_to_head_order(
        self, board: list[dict], done: list[Match], ranked_by_avg: bool, qualified: Callable[[dict], bool]
    ) -> list[dict]:
        """*board* (entry order) ranked by points, then the matches between level players."""
        rows = {e["player_id"]: e for e in board}

        def per_match(field: str) -> dict[str, Fraction]:
            return {
                pid: Fraction(e[field], (e["matches_played"] or 1) if ranked_by_avg else 1) for pid, e in rows.items()
            }

        points = per_match("league_points")
        primary = {pid: (qualified(e), points[pid]) for pid, e in rows.items()}
        overall = [
            per_match("set_diff"),
            per_match("game_diff"),
            {pid: e["buchholz"] for pid, e in rows.items()},
            {pid: e["estimated_points"] for pid, e in rows.items()},
        ]
        # An uncounted walkover says nothing about the two players either.
        counted = [m for m in done if self.league_config.walkover_win_counts or not m.walkover]
        results = [r for m in counted if (r := side_result(m)) is not None]
        return [rows[pid] for pid in rank_ids(list(rows), primary, results, overall, self.tie_rule)]

    # ------------------------------------------------------------------ #
    # Pool and leave-out
    # ------------------------------------------------------------------ #

    @contextmanager
    def _pooled(self, pool: list[Player]) -> Iterator[None]:
        """Plan with *pool* as the round pool (restores the previous pool after)."""
        previous = self._pool_override
        self._pool_override = list(pool)
        try:
            yield
        finally:
            self._pool_override = previous

    def _round_pool(self) -> list[Player]:
        """Active players not flagged unavailable for the round being planned."""
        if self._pool_override is not None:
            return list(self._pool_override)
        flags = self._pending_flags.get(self.current_round + 1, {})
        return [p for p in self.players if p.id not in flags]

    @property
    def _unit(self) -> int:
        return 2 if self.team_mode else 4

    @property
    def _sit_out_count(self) -> int:
        return len(self._round_pool()) % self._unit

    def _rank_sit_out_combos(self, ranked: list[Player], max_combos: int = 1) -> list[list[Player]]:
        """Auto leave-out: most matches played first, then lowest rank.  No tracking."""
        n = self._sit_out_count
        if n == 0:
            return [[]]
        rank = {e["player_id"]: e["rank"] for e in self.leaderboard() if e["rank"] is not None}
        worst = len(rank) + 1
        order = sorted(ranked, key=lambda p: (-self._stats(p.id).played, -rank.get(p.id, worst)))
        return [order[:n]]

    def _register_sit_outs(self, sitting: list[Player]) -> None:
        """Remember who was left out of the round (display only, no counters)."""
        self.sit_outs.append(sitting)

    # ------------------------------------------------------------------ #
    # Pairing, team mode (1v1 and fixed pairs): one matching per round
    # ------------------------------------------------------------------ #

    def _round_matcher(self, playing: list[Player]) -> RoundMatcher:
        """The matching of the round being planned, for the ranked sides *playing*."""
        regenerating = self._pool_override is not None
        round_number = self.current_round if regenerating else self.current_round + 1
        pool = {p.id for p in playing}
        fixed = []
        if regenerating:
            discarded = {m.id for m in self._affected_matches()}
            fixed = [
                frozenset((m.team1[0].id, m.team2[0].id))
                for m in self.rounds[-1]
                if m.id not in discarded and not _match_player_ids(m) & pool
            ]
        return RoundMatcher(
            PairingProblem(
                order=[p.id for p in playing],
                estimates=self._estimated_scores(),
                meetings={
                    frozenset((a, b)): rounds
                    for a, opponents in self._opponent_history_rounds.items()
                    for b, rounds in opponents.items()
                    if rounds
                },
                round_number=round_number,
                skill_gap=self.skill_gap,
                active=[p.id for p in self.players],
                played=dict(self._matches_played),
                fixed=fixed,
                rounds_left=max(0, self.num_rounds - round_number) if self.num_rounds > 0 else None,
                closeness=self.league_config.pairing_closeness,
                # One win per match.
                gap_unit=float(self.league_config.win_points or 1),
            )
        )

    def _as_groups(self, pairs: list[tuple[str, str]]) -> list[list[Player]]:
        return [[self._player_map[a], self._player_map[b]] for a, b in pairs]

    def _form_team_groups(self, playing: list[Player]) -> list[list[Player]]:
        if len(playing) < 2:
            return []
        return self._as_groups(self._round_matcher(playing).best())

    def _optimize_groups(self, groups: list[list[Player]], max_passes: int = 3) -> list[list[Player]]:
        if self.team_mode:
            return groups  # already optimal
        return self._break_exact_repeats(super()._optimize_groups(groups, max_passes))

    def _pairing_repeat_count(self, team1: list[Player], team2: list[Player]) -> float:
        """As in session Mexicano, but in team mode a rematch always counts.

        ``opponent_repeat_weight`` does not steer the matching, so a weight of 0
        must not make a proposal with a rematch report "no repeats".
        """
        if not self.team_mode:
            return super()._pairing_repeat_count(team1, team2)
        return pairing_mod.pairing_repeat_count(
            team1,
            team2,
            self._partner_history,
            self._opponent_history,
            decay=self.repeat_decay,
            current_round=self.current_round,
            opponent_history_rounds=self._opponent_history_rounds,
        )

    def _collect_proposals(self, n_options: int, target_per_strategy: int) -> tuple[list[dict], list[dict]]:
        if not self.team_mode:
            balanced, seeded = super()._collect_proposals(n_options, target_per_strategy)
            fewest = min(self._exact_repeats(plan) for plan in balanced + seeded)
            return (
                [plan for plan in balanced if self._exact_repeats(plan) == fewest],
                [plan for plan in seeded if self._exact_repeats(plan) == fewest],
            )

        ranked = self._ranked_players(self._round_pool())
        sitting = self._choose_sit_outs(ranked)
        matcher = self._round_matcher([p for p in ranked if p not in sitting])
        seen: set = set()

        def plan_of(pairs: list[tuple[str, str]], **fields: object) -> list[dict]:
            plan = self._plan_for_groups(self._as_groups(pairs), sitting)
            fingerprint = self._plan_fingerprint(plan)
            if fingerprint in seen:
                return []
            seen.add(fingerprint)
            if self.league_config.pairing_closeness:
                fields["price"] = matcher.price(pairs)
            return [plan | {"option_id": f"prop-{random.randbytes(8).hex()}"} | fields]

        balanced, seeded = [], []
        for pairs in matcher.alternatives(max(n_options, target_per_strategy)):
            balanced += plan_of(pairs)
        for template, pairs in matcher.seeded():
            variant = ("base", "swap_a", "swap_b")[template]
            seeded += plan_of(pairs, strategy=SitOutStrategy.SEEDED, variant=variant, variant_repeats=True)
        return balanced, seeded

    def _annotate_weighted_scores(self, proposals: list[dict], strategy: SitOutStrategy) -> None:
        """Rank by the matching's own price when the organizer set a pairing balance.

        The session weights punish every repeat, so they would recommend another
        pairing than the one the balance asks for.
        """
        super()._annotate_weighted_scores(proposals, strategy)
        for plan in proposals:
            if "price" in plan:
                plan["weighted_score"] = round(plan.pop("price"), 4)

    # ------------------------------------------------------------------ #
    # Pairing, individual 2v2: never repeat an exact match if avoidable
    # ------------------------------------------------------------------ #

    def _fresh_schemes(self, group: list[Player]) -> list[tuple[tuple[int, int], tuple[int, int]]]:
        """The splits of *group* that are not an exact repeat of an earlier match."""
        return [
            ((a, b), (c, d))
            for (a, b), (c, d) in self._PAIRING_SCHEMES
            if self._match_fingerprint([group[a].id, group[b].id], [group[c].id, group[d].id]) not in self._met_matches
        ]

    def _schemes_for(self, group: list[Player]) -> list[tuple[tuple[int, int], tuple[int, int]]]:
        return self._fresh_schemes(group) or self._PAIRING_SCHEMES

    def _exact_repeats(self, plan: dict) -> int:
        """Matches of *plan* in which the same two pairs meet again."""
        return sum(
            self._match_fingerprint(m["team1_ids"], m["team2_ids"]) in self._met_matches for m in plan["matches"]
        )

    def _break_exact_repeats(self, groups: list[list[Player]]) -> list[list[Player]]:
        """Trade players between groups when a group of four has played all its three splits."""
        groups = [list(g) for g in groups]
        for i, j in itertools.permutations(range(len(groups)), 2):
            if self._fresh_schemes(groups[i]):
                continue
            # One player for one, or two for two: every other way to split these eight.
            trades = []
            for size in (1, 2):
                for out in itertools.combinations(groups[i], size):
                    for into in itertools.combinations(groups[j], size):
                        new_i = [p for p in groups[i] if p not in out] + list(into)
                        new_j = [p for p in groups[j] if p not in into] + list(out)
                        if self._fresh_schemes(new_i) and self._fresh_schemes(new_j):
                            trades.append([new_i, new_j])
                if trades:
                    break
            if trades:
                groups[i], groups[j] = min(
                    trades,
                    key=lambda pair: (
                        self._total_gap_violations(pair),
                        self._total_repeat_count(pair),
                        self._total_imbalance(pair),
                    ),
                )
        return groups

    # ------------------------------------------------------------------ #
    # Round lifecycle
    # ------------------------------------------------------------------ #

    def round_info(self, round_n: int) -> RoundInfo:
        info = self._round_info.get(round_n)
        if info is None:
            raise KeyError(f"Round {round_n} not found")
        return info

    def _latest_closed(self) -> bool:
        if self.current_round == 0:
            return True
        info = self._round_info.get(self.current_round)
        return info is not None and info.status == RoundStatus.CLOSED

    def _require_can_draft(self) -> None:
        if not self._latest_closed():
            raise RuntimeError(f"Close round {self.current_round} before drafting the next round")

    def propose_pairings(self, n_options: int = 3, forced_sit_out_ids: list[str] | None = None) -> list[dict]:
        if forced_sit_out_ids is not None:
            raise ValueError("forced_sit_out_ids is not supported in league mode; leave-out is automatic")
        self._require_can_draft()
        if len(self._round_pool()) < self._unit:
            raise ValueError(f"Need at least {self._unit} available players")
        return super().propose_pairings(n_options)

    def create_draft(
        self,
        option_id: str | None = None,
        *,
        window_start: float | None = None,
        deadline: float | None = None,
    ) -> list[Match]:
        """Create the next round as a draft.  The previous round must be closed."""
        self._require_can_draft()
        self._check_window(window_start, deadline)
        n = self.current_round + 1
        pool = self._round_pool()
        if len(pool) < self._unit:
            raise ValueError(f"Need at least {self._unit} available players, got {len(pool)}")
        matches = MexicanoTournament.generate_next_round(self, option_id)
        for m in matches:
            m.court = None
        self._round_info[n] = RoundInfo(
            round_number=n,
            window_start=window_start,
            deadline=deadline,
            available_ids=[p.id for p in pool],
            unavailable_flags=self._pending_flags.pop(n, {}),
        )
        return matches

    def generate_next_round(self, option_id: str | None = None) -> list[Match]:
        return self.create_draft(option_id)

    def generate_custom_round(self, match_specs: list[dict], sit_out_ids: list[str] | None = None) -> list[Match]:
        raise RuntimeError("Custom rounds are not supported in league mode")

    @staticmethod
    def _check_window(window_start: float | None, deadline: float | None) -> None:
        if window_start is not None and deadline is not None and deadline <= window_start:
            raise ValueError("The deadline must be after the window start")

    def update_round_window(self, round_n: int, window_start: float | None, deadline: float | None) -> RoundInfo:
        info = self.round_info(round_n)
        if info.status == RoundStatus.CLOSED:
            raise RuntimeError("A closed round cannot change its window")
        self._check_window(window_start, deadline)
        info.window_start, info.deadline = window_start, deadline
        return info

    def publish(self, round_n: int | None = None) -> RoundInfo:
        """Make a draft round visible to players."""
        n = self.current_round if round_n is None else round_n
        info = self.round_info(n)
        if n != self.current_round:
            raise RuntimeError("Only the latest round can be published")
        if n > 1 and self._round_info[n - 1].status != RoundStatus.CLOSED:
            raise RuntimeError(f"Close round {n - 1} before publishing round {n}")
        if info.status != RoundStatus.DRAFT:
            raise RuntimeError(f"Round {n} is already {info.status}")
        info.status = RoundStatus.PUBLISHED
        return info

    def close_round(
        self,
        round_n: int | None = None,
        resolutions: dict[str, MatchResolution] | None = None,
    ) -> CloseRoundResult:
        """Close a published round.  Every unplayed match needs a resolution.

        ``postpone`` keeps the match open (scorable later, never blocks later
        rounds, counts as pairing history); ``walkover`` scores it 6-0 6-0 for
        ``winner_team``; ``annul`` deletes it.  A match already postponed stays
        postponed without a resolution.
        """
        n = self.current_round if round_n is None else round_n
        info = self.round_info(n)
        if n != self.current_round:
            raise RuntimeError("Only the latest round can be closed")
        if info.status != RoundStatus.PUBLISHED:
            raise RuntimeError(f"Round {n} must be published before it is closed (status: {info.status})")
        resolutions = dict(resolutions or {})
        matches = self.rounds[-1]
        by_id = {m.id: m for m in matches}
        for mid in resolutions:
            m = by_id.get(mid)
            if m is None:
                raise ValueError(f"Match {mid} is not in round {n}")
            if m.status == MatchStatus.COMPLETED:
                raise ValueError(f"Match {mid} is already scored")
        unresolved = [
            m.id for m in matches if m.status != MatchStatus.COMPLETED and not m.postponed and m.id not in resolutions
        ]
        if unresolved:
            raise ValueError(f"Resolve every unplayed match before closing: {', '.join(unresolved)}")

        result = CloseRoundResult(round_number=n)
        for mid, res in resolutions.items():
            m = by_id[mid]
            if res.action == ResolutionAction.POSTPONE:
                m.postponed = True
                result.postponed_ids.append(mid)
            elif res.action == ResolutionAction.WALKOVER:
                reset_match_result(m)
                sets = [(6, 0), (6, 0)] if res.winner_team == 1 else [(0, 6), (0, 6)]
                self._apply_sets(m, sets, SetDecider.FULL_SET, walkover=True)
                result.walkover_ids.append(mid)
            else:
                info.annulled.append(_snapshot(m))
                self._match_index.pop(mid, None)
                result.annulled_ids.append(mid)
        result.postponed_ids += [
            m.id for m in matches if m.postponed and m.id not in resolutions and m.status != MatchStatus.COMPLETED
        ]
        if result.annulled_ids:
            self.rounds[-1] = [m for m in matches if m.id not in result.annulled_ids]
        info.status = RoundStatus.CLOSED
        self._pending_proposals.clear()
        self._recompute()
        return result

    # ------------------------------------------------------------------ #
    # Scoring
    # ------------------------------------------------------------------ #

    def record_result(self, match_id: str, score: tuple[int, int]) -> None:
        raise ValueError("League matches are scored in sets; points scores are not accepted")

    def store_pending_score(self, match_id: str, score: tuple[int, int]) -> None:
        raise ValueError("League matches are scored in sets; points scores are not accepted")

    def _apply_sets(
        self, m: Match, sets: list[tuple[int, int]], decider: SetDecider, *, walkover: bool = False
    ) -> None:
        total1, total2, went_distance = totals_from_sets(sets, decider)
        m.sets = list(sets)
        m.decider = decider
        m.score = (total1, total2)
        m.third_set_loss = len(sets) == self.league_config.best_of
        m.status = MatchStatus.COMPLETED
        m.walkover = walkover
        self._pending_proposals.clear()
        self._recompute()

    def _checked_sets(
        self,
        match_id: str,
        sets: Sequence[Sequence[int]],
        decider: SetDecider | str | None,
    ) -> tuple[Match, list[tuple[int, int]], SetDecider]:
        """Validate a set score for *match_id*; return the match, clean sets and decider."""
        m = self._find_match_by_id(match_id)
        cfg = self.league_config
        decider = SetDecider(decider) if decider is not None else cfg.decider
        clean = [(int(s[0]), int(s[1])) for s in sets]
        validate_match_sets(clean, cfg.best_of, cfg.games_per_set, decider)
        if m.walkover:
            raise ValueError("This result is a walkover and cannot be edited; clear it first")
        info = self._round_info.get(m.round_number)
        if info is not None and info.status == RoundStatus.DRAFT:
            raise RuntimeError("Publish the round before scoring its matches")
        if (
            info is not None
            and info.status == RoundStatus.CLOSED
            and not (m.postponed or m.status == MatchStatus.COMPLETED)
        ):
            raise ValueError("This match was not played in its round")
        return m, clean, decider

    def record_result_sets(
        self,
        match_id: str,
        sets: Sequence[Sequence[int]],
        decider: SetDecider | str | None = None,
    ) -> None:
        """Record (or re-record) a full match score in sets; strictly validated."""
        m, clean, decider = self._checked_sets(match_id, sets, decider)
        self._apply_sets(m, clean, decider)

    def store_pending_sets(
        self,
        match_id: str,
        sets: Sequence[Sequence[int]],
        decider: SetDecider | str | None = None,
    ) -> None:
        """Store a player-submitted set score that waits for the opponents' confirmation.

        The match goes to ``IN_PROGRESS`` with the score and sets on it; it
        counts nowhere (standings, history) until :meth:`record_result_sets`
        applies it.  Strictly validated like a final score.
        """
        m, clean, decider = self._checked_sets(match_id, sets, decider)
        if m.status == MatchStatus.COMPLETED:
            raise ValueError("This match already has a result")
        total1, total2, _ = totals_from_sets(clean, decider)
        m.sets = list(clean)
        m.decider = decider
        m.score = (total1, total2)
        m.third_set_loss = len(clean) == self.league_config.best_of
        m.status = MatchStatus.IN_PROGRESS
        self._pending_proposals.clear()

    def set_postponed(self, match_id: str, postponed: bool = True) -> None:
        """Mark an unplayed match of a published round as postponed (or undo that).

        A postponed match stays open after its round closes and never blocks
        later rounds.  In a closed round the mark cannot be removed (the match
        would have no resolution); clear the result or annul it instead.
        """
        m = self._find_match_by_id(match_id)
        info = self._round_info.get(m.round_number)
        if info is None or info.status == RoundStatus.DRAFT:
            raise RuntimeError("Only matches of a published round can be postponed")
        if m.status == MatchStatus.COMPLETED:
            raise ValueError("This match already has a result")
        if not postponed and info.status == RoundStatus.CLOSED:
            raise RuntimeError("The round is closed; the match stays postponed")
        if m.postponed == postponed:
            return
        m.postponed = postponed
        self._pending_proposals.clear()
        self._recompute()

    def is_draft_match(self, m: Match) -> bool:
        """True when *m* belongs to a round that is still a draft (hidden from players)."""
        info = self._round_info.get(m.round_number)
        return info is not None and info.status == RoundStatus.DRAFT and self._match_index.get(m.id) is m

    def round_infos(self) -> list[RoundInfo]:
        """League data of every round, in round order."""
        return [self._round_info[n] for n in sorted(self._round_info)]

    def clear_result(self, match_id: str) -> None:
        """Revert any league match to unplayed.  In a closed round it becomes postponed."""
        if self._phase != MexPhase.MEXICANO or self._mexicano_ended:
            raise MatchClearBlocked("Results can only be cleared while league rounds are running")
        m = self._find_match_by_id(match_id)
        reset_match_result(m)
        info = self._round_info.get(m.round_number)
        if info is not None and info.status == RoundStatus.CLOSED:
            m.postponed = True
        self._pending_proposals.clear()
        self._recompute()

    # ------------------------------------------------------------------ #
    # Queries
    # ------------------------------------------------------------------ #

    def pending_matches(self) -> list[Match]:
        """Unscored matches of the latest round that are not postponed."""
        if not self.rounds:
            return []
        return [m for m in self.rounds[-1] if m.status != MatchStatus.COMPLETED and not m.postponed]

    def postponed_matches(self) -> list[Match]:
        """Postponed matches of every round that are still unscored."""
        return [m for m in self.all_matches() if m.postponed and m.status != MatchStatus.COMPLETED]

    @property
    def is_finished(self) -> bool:
        if self._phase in (MexPhase.PLAYOFFS, MexPhase.FINISHED):
            return super().is_finished
        if self.num_rounds == 0:
            return False
        return self.current_round >= self.num_rounds and self._latest_closed() and not self.pending_matches()

    def end_mexicano(self) -> None:
        if not self._latest_closed():
            raise RuntimeError(f"Close round {self.current_round} before ending the league rounds")
        super().end_mexicano()

    # ------------------------------------------------------------------ #
    # Players
    # ------------------------------------------------------------------ #

    def add_player(self, player: Player, initial_strength: float | None = None) -> None:
        """Add a late joiner.  Without matches they are seeded from ``initial_strength``."""
        super().add_player(player, initial_strength)
        self._recompute()

    def _resolve_entry_id(self, player_id: str) -> str:
        """The pairing entry for *player_id*: the player, or in team mode the team of a member."""
        active = {p.id for p in self.players}
        if player_id in active:
            return player_id
        if self.team_mode:
            for team_id, members in self.team_roster.items():
                if player_id in members and team_id in active:
                    return team_id
        raise ValueError(f"Unknown or removed player ID: {player_id}")

    @staticmethod
    def _is_locked(m: Match) -> bool:
        """A match regeneration must never touch."""
        return (
            m.score is not None
            or m.sets is not None
            or m.status != MatchStatus.SCHEDULED
            or m.disputed
            or m.format_review
            or m.review_score is not None
            or m.review_sets is not None
            or m.postponed
            or m.walkover
        )

    def set_unavailable(self, player_id: str, round_n: int, available: bool = False, note: str = "") -> list[str]:
        """Flag a player (or clear the flag) for the current open round or the next one.

        The next round is not created yet: the flag waits and is applied by
        :meth:`create_draft`.  Not allowed once the player has a score in the
        round.  In team mode a member flags their team.  Stores flags only;
        who may call this is decided by the API.

        Returns:
            Ids of unlocked matches of the current round that contain an
            unavailable player (candidates for ``regenerate("affected")``).
        """
        pid = self._resolve_entry_id(player_id)
        info = self._round_info.get(round_n)
        if info is not None and round_n == self.current_round:
            if info.status == RoundStatus.CLOSED:
                raise RuntimeError(f"Round {round_n} is closed")
            if any(pid in _match_player_ids(m) and self._is_locked(m) for m in self.rounds[-1]):
                raise ValueError("This player already has a score in the round")
            flags = info.unavailable_flags
        elif round_n == self.current_round + 1 and self._next_round_allowed():
            flags = self._pending_flags.setdefault(round_n, {})
        else:
            raise ValueError(f"Round {round_n} is not the current or the next round")
        if available:
            flags.pop(pid, None)
        else:
            flags[pid] = UnavailabilityFlag(note=note)
        if info is not None and round_n == self.current_round:
            self._refresh_available(info)
        self._pending_proposals.clear()
        self._est_cache = None
        return [m.id for m in self._affected_matches()]

    def unavailable_flags(self, round_n: int) -> dict[str, UnavailabilityFlag]:
        """Flags of a created round, or the waiting flags of the next (not yet drafted) round."""
        info = self._round_info.get(round_n)
        if info is not None:
            return dict(info.unavailable_flags)
        return dict(self._pending_flags.get(round_n, {}))

    def affected_match_ids(self) -> list[str]:
        """Unlocked matches of the open latest round that contain a flagged player."""
        return [m.id for m in self._affected_matches()]

    def _next_round_allowed(self) -> bool:
        if self.num_rounds > 0 and self.current_round + 1 > self.num_rounds:
            return False
        return not self._mexicano_ended

    def _refresh_available(self, info: RoundInfo) -> None:
        info.available_ids = [p.id for p in self.players if p.id not in info.unavailable_flags]

    def _affected_matches(self) -> list[Match]:
        """Unlocked matches of the open latest round that contain a flagged player."""
        info = self._round_info.get(self.current_round)
        if info is None or info.status == RoundStatus.CLOSED or not self.rounds:
            return []
        flagged = set(info.unavailable_flags)
        return [m for m in self.rounds[-1] if not self._is_locked(m) and _match_player_ids(m) & flagged]

    # ------------------------------------------------------------------ #
    # Regeneration
    # ------------------------------------------------------------------ #

    def regenerate(self, scope: str = "full", extra_ids: Sequence[str] | None = None) -> RegenerateResult:
        """Re-pair the latest round (draft or published).  Locked matches are never touched.

        ``full`` re-pairs every available player and is only allowed when no
        match is locked (any score, pending, disputed, under format review or
        postponed).  ``affected`` re-pairs the players of unlocked matches that
        contain a flagged player, minus the flagged, plus ``extra_ids``; the
        leave-out rule applies to that group.  Discarded matches are deleted.
        """
        if scope not in ("full", "affected"):
            raise ValueError("scope must be 'full' or 'affected'")
        n = self.current_round
        info = self._round_info.get(n)
        if info is None or info.status == RoundStatus.CLOSED:
            raise RuntimeError("Only the latest draft or published round can be regenerated")
        matches = self.rounds[-1]
        flagged = set(info.unavailable_flags)
        active = {p.id: p for p in self.players}

        if scope == "full":
            if extra_ids:
                raise ValueError("extra_ids is only used with scope 'affected'")
            if any(self._is_locked(m) for m in matches):
                raise RuntimeError("A match already has a score or is locked; use scope 'affected'")
            discard = list(matches)
            pool_ids = [pid for pid in active if pid not in flagged]
            touched: set[str] = set()
        else:
            discard = self._affected_matches()
            discard_players = set().union(*(_match_player_ids(m) for m in discard)) if discard else set()
            kept_players = set().union(*(_match_player_ids(m) for m in matches if m not in discard), set())
            extras = list(dict.fromkeys(extra_ids or []))
            for pid in extras:
                if pid not in active:
                    raise ValueError(f"Unknown or removed player ID: {pid}")
                if pid in flagged:
                    raise ValueError(f"Player {pid} is flagged unavailable")
                if pid in kept_players:
                    raise ValueError(f"Player {pid} is already in a match that stays")
            if not discard and not extras:
                raise ValueError("No unlocked match contains an unavailable player")
            wanted = (discard_players - flagged) | set(extras)
            pool_ids = [pid for pid in active if pid in wanted]
            touched = discard_players | set(extras)
        pool = [active[pid] for pid in pool_ids]

        new_specs: list[dict] = []
        leftovers: list[Player] = list(pool)
        if len(pool) >= self._unit:
            self._forced_sit_out_ids = None
            with self._pooled(pool):
                plan = self._plan_round()
            new_specs = plan["matches"]
            leftovers = [self._player_map[pid] for pid in plan["sit_out_ids"]]

        removed = [_snapshot(m) for m in discard]
        discard_ids = {m.id for m in discard}
        for mid in discard_ids:
            self._match_index.pop(mid, None)
        kept = [m for m in matches if m.id not in discard_ids]
        added: list[Match] = []
        for spec in new_specs:
            m = Match(
                team1=[self._player_map[pid] for pid in spec["team1_ids"]],
                team2=[self._player_map[pid] for pid in spec["team2_ids"]],
                court=None,
                round_number=n,
                round_label=f"Round {n}",
            )
            added.append(m)
            self._match_index[m.id] = m
        self.rounds[-1] = kept + added
        in_round = set().union(*(_match_player_ids(m) for m in self.rounds[-1]), set())
        if len(self.sit_outs) >= n:
            self.sit_outs[n - 1] = [p for p in self.players if p.id not in flagged and p.id not in in_round]
        info.regenerated_count += 1
        self._refresh_available(info)
        self._pending_proposals.clear()
        self._recompute()
        return RegenerateResult(
            round_number=n,
            scope=scope,
            removed=removed,
            added=[_snapshot(m) for m in added],
            affected_player_ids=sorted(touched),
            left_out_ids=[p.id for p in leftovers],
            regenerated_count=info.regenerated_count,
        )
