"""
Mexicano tournament format.

Rules:
  - Fixed total points per match (e.g. 32 points — first to 16, or timed).
  - After each round, players are re-paired by current rating/ranking.
  - Group formation is controlled by the ``skill_gap`` parameter:
      * ``None`` (default) — snake-draft: high-scorers are spread across
        courts so no single match monopolises the strongest players.
      * Integer (points) — tier grouping: players are only placed in the
        same group if their score difference is ≤ skill_gap.
  - Within each group the 2v2 split is chosen to minimise the score difference
    between the two teams (most competitive match), with partner/opponent repeat
    counts used as a secondary tie-breaker to encourage novelty.
  - Each player accumulates the points they scored; overall ranking = total points.
  - If the player count is NOT divisible by 4, some players sit out each round.
    Sit-out selection is fair (fewest sit-outs first) and tie-broken by choosing
    the player(s) whose absence minimises match imbalance, then maximises novelty.
"""

from __future__ import annotations

import random
from collections import defaultdict

from pydantic import BaseModel, ConfigDict, Field, ValidationError

import time

from ...models import Court, Match, MatchStatus, MexPhase, Player, SitOutStrategy
from .. import withdrawal as wd
from ..errors import MatchClearBlocked, WithdrawalBlocked
from ..playoff import (
    DoubleEliminationBracket,
    EspejoSplitBracket,
    SingleEliminationBracket,
    bracket_matches,
    bracket_sides,
    bracket_winners,
)
from ..playoff_start import (
    ExternalEntry,
    Externals,
    PlayoffBracket,
    PlayoffPlan,
    SeedInfo,
    SeedingMixin,
    apply_order,
    build_bracket,
    check_split_options,
    check_split_players,
    check_split_side,
    compose_teams,
)
from .grouping import GroupingMixin
from .scoring import ScoringMixin
from .sit_outs import SitOutMixin


class MexicanoConfig(BaseModel):
    """Validated scalar configuration for a Mexicano tournament."""

    model_config = ConfigDict(frozen=True)

    def __setstate__(self, state: dict) -> None:
        """Handle legacy pickled configs that are missing newer fields by filling in defaults."""
        fields_with_defaults = {
            name: field.default
            for name, field in self.model_fields.items()
            if field.default is not None or not field.is_required()
        }
        merged = {**fields_with_defaults, **state.get("__dict__", state)}
        object.__setattr__(self, "__dict__", merged)
        object.__setattr__(self, "__pydantic_fields_set__", state.get("__pydantic_fields_set__", set()))

    total_points_per_match: int = Field(default=32, ge=1)
    num_rounds: int = Field(default=8, ge=0)
    skill_gap: int | None = Field(default=None, ge=0)
    win_bonus: int = Field(default=0, ge=0)
    strength_weight: float = Field(default=0.0, ge=0.0, le=1.0)
    loss_discount: float = Field(default=1.0, ge=0.0, le=1.0)
    balance_tolerance: float = Field(default=0.2, ge=0.0)
    team_mode: bool = False
    teammate_repeat_weight: float = Field(default=2.0, ge=0.0)
    opponent_repeat_weight: float = Field(default=1.0, ge=0.0)
    repeat_decay: float = Field(default=0.5, ge=0.0)
    partner_balance_weight: float = Field(default=0.0, ge=0.0)
    strength_min_matches: int = Field(default=4, ge=0)
    strength_win_factor: float = Field(default=1.0, ge=0.0, le=1.0)
    strength_draw_factor: float = Field(default=0.75, ge=0.0, le=1.0)
    strength_loss_factor: float = Field(default=0.5, ge=0.0, le=1.0)


class MexicanoTournament(GroupingMixin, ScoringMixin, SitOutMixin, SeedingMixin):
    """
    Manages a Mexicano-style tournament.

    Parameters
    ----------
    players : list[Player]
        Any number >= 4.  If not divisible by 4 some will sit out each round.
    courts : list[Court]
        Available courts.
    total_points_per_match : int
        Fixed total of points in every match (e.g. 25).
    num_rounds : int
        How many rounds to play.  ``0`` means rolling mode (unlimited).
    skill_gap : int | None
        Maximum allowed point difference between players in the same group.
    win_bonus : int
        Flat extra leaderboard points for the winning team per match.
    strength_weight : float  (0.0 – 1.0)
        Controls how much opponent strength boosts earned points.
    loss_discount : float  (0.0 – 1.0)
        Multiplier applied to the losing team's raw score.
    balance_tolerance : float  (>= 0.0)
        How much extra imbalance the optimiser may accept for novelty.
    """

    def __init__(
        self,
        players: list[Player],
        courts: list[Court],
        total_points_per_match: int = 32,
        num_rounds: int = 8,
        skill_gap: int | None = None,
        win_bonus: int = 0,
        strength_weight: float = 0.0,
        loss_discount: float = 1.0,
        balance_tolerance: float = 0.2,
        team_mode: bool = False,
        initial_strength: dict[str, float] | None = None,
        teammate_repeat_weight: float = 2.0,
        opponent_repeat_weight: float = 1.0,
        repeat_decay: float = 0.5,
        partner_balance_weight: float = 0.0,
        strength_min_matches: int = 4,
        strength_win_factor: float = 1.0,
        strength_draw_factor: float = 0.75,
        strength_loss_factor: float = 0.5,
    ):
        min_players = 2 if team_mode else 4
        if len(players) < min_players:
            raise ValueError(
                f"Need at least {min_players} {'teams' if team_mode else 'players'} for Mexicano{'team' if team_mode else ''} format"
            )

        try:
            cfg = MexicanoConfig(
                total_points_per_match=total_points_per_match,
                num_rounds=num_rounds,
                skill_gap=skill_gap,
                win_bonus=win_bonus,
                strength_weight=strength_weight,
                loss_discount=loss_discount,
                balance_tolerance=balance_tolerance,
                team_mode=team_mode,
                teammate_repeat_weight=teammate_repeat_weight,
                opponent_repeat_weight=opponent_repeat_weight,
                repeat_decay=repeat_decay,
                partner_balance_weight=partner_balance_weight,
                strength_min_matches=strength_min_matches,
                strength_win_factor=strength_win_factor,
                strength_draw_factor=strength_draw_factor,
                strength_loss_factor=strength_loss_factor,
            )
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc

        self.players = list(players)
        self.courts = list(courts)
        self.total_points_per_match = cfg.total_points_per_match
        self.num_rounds = cfg.num_rounds
        self.skill_gap: int | None = cfg.skill_gap
        self.win_bonus: int = cfg.win_bonus
        self.strength_weight: float = cfg.strength_weight
        self.loss_discount: float = cfg.loss_discount
        self.balance_tolerance: float = cfg.balance_tolerance
        self.team_mode: bool = cfg.team_mode
        self.teammate_repeat_weight: float = cfg.teammate_repeat_weight
        self.opponent_repeat_weight: float = cfg.opponent_repeat_weight
        self.repeat_decay: float = cfg.repeat_decay
        self.partner_balance_weight: float = cfg.partner_balance_weight
        self.strength_min_matches: int = cfg.strength_min_matches
        self.strength_win_factor: float = cfg.strength_win_factor
        self.strength_draw_factor: float = cfg.strength_draw_factor
        self.strength_loss_factor: float = cfg.strength_loss_factor

        self.scores: dict[str, int] = {p.id: 0 for p in players}
        self._raw_scores: dict[str, int] = {p.id: 0 for p in players}
        self._matches_played: dict[str, int] = {p.id: 0 for p in players}
        self._wins: dict[str, int] = {p.id: 0 for p in players}
        self._draws: dict[str, int] = {p.id: 0 for p in players}
        self._losses: dict[str, int] = {p.id: 0 for p in players}
        self.current_round: int = 0
        self.rounds: list[list[Match]] = []
        self._match_index: dict[str, Match] = {}

        self.sit_outs: list[list[Player]] = []
        self._sit_out_counts: dict[str, int] = {p.id: 0 for p in players}

        self._partner_history: dict[str, dict[str, int]] = {p.id: defaultdict(int) for p in players}
        self._opponent_history: dict[str, dict[str, int]] = {p.id: defaultdict(int) for p in players}
        self._partner_history_rounds: dict[str, dict[str, list[int]]] = {p.id: defaultdict(list) for p in players}
        self._opponent_history_rounds: dict[str, dict[str, list[int]]] = {p.id: defaultdict(list) for p in players}

        self._pending_proposals: dict[str, dict] = {}
        self._match_credits: dict[str, dict[str, dict]] = {}
        self._est_cache: dict[str, float] | None = None

        self.team_roster: dict[str, list[str]] = {}
        self.team_member_names: dict[str, list[str]] = {}

        self.playoff_bracket: PlayoffBracket | None = None
        self._phase: MexPhase = MexPhase.MEXICANO
        self._mexicano_ended: bool = False
        self._forced_sit_out_ids: list[str] | None = None
        self._player_map: dict[str, Player] = {p.id: p for p in players}
        self.initial_strength: dict[str, float] | None = initial_strength
        self._removed_players: list[Player] = []
        # Play-off withdrawals (bracket forfeits) by entry key.
        self.withdrawals: dict[str, wd.WithdrawalRecord] = {}

    def __getattr__(self, name: str) -> object:
        """Provide defaults for attributes missing from older pickled instances."""
        defaults: dict[str, object] = {
            "_est_cache": None,
            "_match_credits": {},
            "_forced_sit_out_ids": None,
            "initial_strength": None,
            "_removed_players": [],
            "teammate_repeat_weight": 2.0,
            "opponent_repeat_weight": 1.0,
            "repeat_decay": 0.0,
            "partner_balance_weight": 0.0,
            "strength_min_matches": 4,
            "strength_win_factor": 1.0,
            "strength_draw_factor": 0.75,
            "strength_loss_factor": 0.5,
            "_partner_history_rounds": {},
            "_opponent_history_rounds": {},
            "team_roster": {},
            "team_member_names": {},
            "withdrawals": {},
        }
        if name in defaults:
            value = defaults[name]
            object.__setattr__(self, name, value)
            return value
        if name == "_raw_scores":
            value = self._rebuild_raw_scores()
            object.__setattr__(self, name, value)
            return value
        if name == "_match_index":
            value: dict[str, Match] = {m.id: m for rnd in self.rounds for m in rnd}
            object.__setattr__(self, name, value)
            return value
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")

    # ------------------------------------------------------------------ #
    # Round planning
    # Sit-out count
    # ------------------------------------------------------------------ #

    @property
    def _sit_out_count(self) -> int:
        """Number of players who must sit out each round.

        Determined by whichever constraint is tighter: the player count not
        being divisible by the group size, or the number of available courts
        being fewer than the maximum possible simultaneous matches.
        """
        unit = 2 if self.team_mode else 4
        pool_size = len(self._round_pool())
        max_by_players = pool_size // unit
        n_matches = min(len(self.courts), max_by_players) if self.courts else max_by_players
        return pool_size - n_matches * unit

    def _round_pool(self) -> list[Player]:
        """Players eligible to be paired in the round being planned.

        Session Mexicano pairs everybody; subclasses (the league) narrow it.
        """
        return self.players

    def _register_sit_outs(self, sitting: list[Player]) -> None:
        """Record who sits out the round that was just generated."""
        for p in sitting:
            self._sit_out_counts[p.id] += 1
        self.sit_outs.append(sitting)

    def add_player(self, player: Player, initial_strength: float | None = None) -> None:
        """Add *player* mid-event and initialise every per-player table.

        The caller checks name uniqueness and phase rules.  ``initial_strength``
        (an ELO-scale rating) is stored so a player without matches is seeded.
        """
        pid = player.id
        if pid in self._player_map:
            raise ValueError(f"Player {pid} is already in this tournament")
        self.players.append(player)
        self.scores[pid] = 0
        self._raw_scores[pid] = 0
        self._matches_played[pid] = 0
        self._wins[pid] = 0
        self._draws[pid] = 0
        self._losses[pid] = 0
        self._sit_out_counts[pid] = 0
        self._partner_history[pid] = defaultdict(int)
        self._opponent_history[pid] = defaultdict(int)
        self._partner_history_rounds[pid] = defaultdict(list)
        self._opponent_history_rounds[pid] = defaultdict(list)
        self._player_map[pid] = player
        if initial_strength is not None:
            strengths = dict(self.initial_strength or {})
            strengths[pid] = float(initial_strength)
            self.initial_strength = strengths
        self._est_cache = None

    # ------------------------------------------------------------------ #
    # ------------------------------------------------------------------ #

    def _plan_round(self) -> dict:
        """Compute a full round plan without mutating any state."""
        ranked = self._ranked_players(self._round_pool())

        if self._forced_sit_out_ids is not None:
            sitting = [self._player_map[pid] for pid in self._forced_sit_out_ids]
        else:
            sitting = self._choose_sit_outs(ranked)
        sitting_ids = {p.id for p in sitting}
        playing = [p for p in ranked if p.id not in sitting_ids]
        return self._plan_for_groups(self._optimize_groups(self._form_groups(playing)), sitting)

    def _plan_for_groups(self, groups: list[list[Player]], sitting: list[Player]) -> dict:
        """The plan dict (balanced strategy) for already formed *groups*."""
        match_plans: list[dict] = []
        per_person_repeats: dict[str, dict] = {}
        est = self._estimated_scores()
        violating_groups, worst_gap_excess = self._skill_gap_violations(groups, est)
        for i, group in enumerate(groups):
            t1, t2 = self._best_pairing(group)
            court = self.courts[i % len(self.courts)] if self.courts else None
            imb = abs(self._team_total(est, t1) - self._team_total(est, t2))
            rep = self._pairing_repeat_count(t1, t2)
            self._collect_per_person_repeats(t1, t2, per_person_repeats)

            match_plans.append(
                {
                    "team1_ids": [p.id for p in t1],
                    "team2_ids": [p.id for p in t2],
                    "team1_names": [p.name for p in t1],
                    "team2_names": [p.name for p in t2],
                    "court_name": court.name if court else None,
                    "score_imbalance": imb,
                    "repeat_count": rep,
                }
            )

        return {
            "sit_out_ids": [p.id for p in sitting],
            "sit_out_names": [p.name for p in sitting],
            "matches": match_plans,
            "score_imbalance": sum(m["score_imbalance"] for m in match_plans),
            "repeat_count": sum(m["repeat_count"] for m in match_plans),
            "per_person_repeats": per_person_repeats,
            "skill_gap_violations": violating_groups,
            "skill_gap_worst_excess": round(worst_gap_excess, 2),
            "exact_prev_round_repeats": self._annotate_exact_previous_round_repeats(match_plans),
            "strategy": SitOutStrategy.BALANCED,
        }

    def _plan_round_seeded_position(
        self,
        *,
        minimize_repeats: bool = False,
        swap_variant: int = 0,
    ) -> dict:
        """Plan seeded by leaderboard positions with optional low-repeat pairing."""
        ranked = self._ranked_players(self._round_pool())

        if self._forced_sit_out_ids is not None:
            sitting = [self._player_map[pid] for pid in self._forced_sit_out_ids]
        else:
            sitting = self._choose_sit_outs(ranked)
        sitting_ids = {p.id for p in sitting}
        playing = [p for p in ranked if p.id not in sitting_ids]

        groups = [playing[i : i + 4] for i in range(0, len(playing), 4) if len(playing[i : i + 4]) == 4]
        est = self._estimated_scores()
        per_person_repeats: dict[str, dict] = {}
        match_plans: list[dict] = []
        for i, group in enumerate(groups):
            if swap_variant == 1:
                seeded_group = [group[0], group[2], group[1], group[3]]
            elif swap_variant == 2:
                seeded_group = [group[0], group[3], group[1], group[2]]
            else:
                seeded_group = list(group)

            t1, t2 = self._seeded_group_pairing(seeded_group, minimize_repeats=minimize_repeats)
            court = self.courts[i % len(self.courts)] if self.courts else None
            imb = abs(self._team_total(est, t1) - self._team_total(est, t2))
            rep = self._pairing_repeat_count(t1, t2)
            self._collect_per_person_repeats(t1, t2, per_person_repeats)

            match_plans.append(
                {
                    "team1_ids": [p.id for p in t1],
                    "team2_ids": [p.id for p in t2],
                    "team1_names": [p.name for p in t1],
                    "team2_names": [p.name for p in t2],
                    "court_name": court.name if court else None,
                    "score_imbalance": imb,
                    "repeat_count": rep,
                }
            )

        pair_excesses = []
        for m in match_plans:
            team1 = [self._player_map[pid] for pid in m["team1_ids"]]
            team2 = [self._player_map[pid] for pid in m["team2_ids"]]
            pair_excesses.append(self._team_pair_gap_excess(team1, est))
            pair_excesses.append(self._team_pair_gap_excess(team2, est))
        violating_pairs = sum(1 for x in pair_excesses if x > 0)
        worst_gap_excess = max(pair_excesses, default=0.0)

        variant_name = "base" if swap_variant == 0 else ("swap_a" if swap_variant == 1 else "swap_b")
        return {
            "sit_out_ids": [p.id for p in sitting],
            "sit_out_names": [p.name for p in sitting],
            "matches": match_plans,
            "score_imbalance": sum(m["score_imbalance"] for m in match_plans),
            "repeat_count": sum(m["repeat_count"] for m in match_plans),
            "per_person_repeats": per_person_repeats,
            "skill_gap_violations": violating_pairs,
            "skill_gap_worst_excess": round(worst_gap_excess, 2),
            "exact_prev_round_repeats": self._annotate_exact_previous_round_repeats(match_plans),
            "strategy": SitOutStrategy.SEEDED,
            "variant": variant_name,
            "variant_repeats": minimize_repeats,
        }

    def _plan_round_seeded_team(
        self,
        *,
        minimize_repeats: bool = False,
        swap_variant: int = 0,
    ) -> dict:
        """Plan seeded proposals for team mode."""
        ranked = self._ranked_players(self._round_pool())

        if self._forced_sit_out_ids is not None:
            sitting = [self._player_map[pid] for pid in self._forced_sit_out_ids]
        else:
            sitting = self._choose_sit_outs(ranked)
        sitting_ids = {p.id for p in sitting}
        playing = [p for p in ranked if p.id not in sitting_ids]

        est = self._estimated_scores()
        match_plans: list[dict] = []
        per_person_repeats: dict[str, dict] = {}
        court_idx = 0
        i = 0

        while i < len(playing):
            window = playing[i : i + 4]
            if len(window) < 2:
                break

            if len(window) >= 4 and not minimize_repeats:
                if swap_variant == 1:
                    pairs = [(window[0], window[2]), (window[1], window[3])]
                elif swap_variant == 2:
                    pairs = [(window[0], window[3]), (window[1], window[2])]
                else:
                    pairs = [(window[0], window[1]), (window[2], window[3])]
                i += 4
            elif len(window) >= 4 and minimize_repeats:
                schemes = [
                    [(window[0], window[1]), (window[2], window[3])],
                    [(window[0], window[2]), (window[1], window[3])],
                    [(window[0], window[3]), (window[1], window[2])],
                ]
                best_pairs = min(
                    schemes,
                    key=lambda ps: sum(self._pairing_repeat_count([a], [b]) for a, b in ps),
                )
                pairs = best_pairs
                i += 4
            else:
                pairs = [(window[0], window[1])]
                i += 2

            for t1_p, t2_p in pairs:
                t1, t2 = [t1_p], [t2_p]
                court = self.courts[court_idx % len(self.courts)] if self.courts else None
                court_idx += 1
                imb = abs(self._team_total(est, t1) - self._team_total(est, t2))
                rep = self._pairing_repeat_count(t1, t2)
                self._collect_per_person_repeats(t1, t2, per_person_repeats)
                match_plans.append(
                    {
                        "team1_ids": [t1_p.id],
                        "team2_ids": [t2_p.id],
                        "team1_names": [t1_p.name],
                        "team2_names": [t2_p.name],
                        "court_name": court.name if court else None,
                        "score_imbalance": imb,
                        "repeat_count": rep,
                    }
                )

        variant_name = "base" if swap_variant == 0 else ("swap_a" if swap_variant == 1 else "swap_b")
        return {
            "sit_out_ids": [p.id for p in sitting],
            "sit_out_names": [p.name for p in sitting],
            "matches": match_plans,
            "score_imbalance": sum(m["score_imbalance"] for m in match_plans),
            "repeat_count": sum(m["repeat_count"] for m in match_plans),
            "per_person_repeats": per_person_repeats,
            "skill_gap_violations": 0,
            "skill_gap_worst_excess": 0.0,
            "exact_prev_round_repeats": self._annotate_exact_previous_round_repeats(match_plans),
            "strategy": SitOutStrategy.SEEDED,
            "variant": variant_name,
            "variant_repeats": minimize_repeats,
        }

    # ------------------------------------------------------------------ #
    # Fingerprinting (duplicate detection)
    # ------------------------------------------------------------------ #

    def _plan_fingerprint(self, plan: dict) -> frozenset:
        """Canonical key used to detect duplicate proposals."""
        return frozenset(frozenset([frozenset(m["team1_ids"]), frozenset(m["team2_ids"])]) for m in plan["matches"])

    @staticmethod
    def _match_fingerprint(team1_ids: list[str], team2_ids: list[str]) -> frozenset[frozenset[str]]:
        """Canonical unordered representation of a 2v2 match."""
        return frozenset([frozenset(team1_ids), frozenset(team2_ids)])

    def _previous_round_match_fingerprints(self) -> set[frozenset[frozenset[str]]]:
        """Fingerprints for matches from the immediately previous round."""
        if not self.rounds:
            return set()

        previous_round = self.rounds[-1]
        fingerprints: set[frozenset[frozenset[str]]] = set()
        for match in previous_round:
            team1_ids = [player.id for player in match.team1]
            team2_ids = [player.id for player in match.team2]
            fingerprints.add(self._match_fingerprint(team1_ids, team2_ids))
        return fingerprints

    def _annotate_exact_previous_round_repeats(self, match_plans: list[dict]) -> int:
        """Annotate each planned match with exact previous-round repeat flag/count."""
        previous = self._previous_round_match_fingerprints()
        exact_count = 0
        for match_plan in match_plans:
            fp = self._match_fingerprint(match_plan["team1_ids"], match_plan["team2_ids"])
            is_exact = fp in previous
            match_plan["exact_prev_round_repeat"] = is_exact
            if is_exact:
                exact_count += 1
        return exact_count

    # ------------------------------------------------------------------ #
    # Pairing proposals
    # ------------------------------------------------------------------ #

    def propose_pairings(
        self,
        n_options: int = 3,
        forced_sit_out_ids: list[str] | None = None,
    ) -> list[dict]:
        """Generate up to *n_options* distinct pairing proposals for the next
        round without committing any state.

        Proposals are sorted best-first (lowest score-imbalance, then fewest
        repeats).  The first is marked ``recommended=True``.
        They are cached in ``_pending_proposals``; pass the chosen
        ``option_id`` to ``generate_next_round`` to commit it.
        """
        if self.num_rounds > 0 and self.current_round >= self.num_rounds:
            raise RuntimeError("All rounds have been played")
        if self._mexicano_ended:
            raise RuntimeError("Mexicano phase has ended")
        if self.pending_matches():
            raise RuntimeError("Complete the current round before proposing next pairings")

        self._forced_sit_out_ids = None
        if forced_sit_out_ids is not None:
            pmap = self._player_map
            for pid in forced_sit_out_ids:
                if pid not in pmap:
                    raise ValueError(f"Unknown player ID: {pid}")
            if len(forced_sit_out_ids) != self._sit_out_count:
                raise ValueError(
                    f"Must specify exactly {self._sit_out_count} sit-out player(s), got {len(forced_sit_out_ids)}"
                )
            self._forced_sit_out_ids = forced_sit_out_ids

        target_total = max(6, n_options)
        target_per_strategy = max(3, (target_total + 1) // 2)
        balanced, seeded = self._collect_proposals(n_options, target_per_strategy)

        self._annotate_weighted_scores(balanced, SitOutStrategy.BALANCED)
        self._annotate_weighted_scores(seeded, SitOutStrategy.SEEDED)

        balanced.sort(key=lambda p: (p["weighted_score"], p["score_imbalance"], p["repeat_count"]))
        seeded.sort(key=lambda p: (p["weighted_score"], p["score_imbalance"], p["repeat_count"]))

        balanced = balanced[:target_per_strategy]
        seeded = seeded[:target_per_strategy]

        proposals: list[dict] = []
        if target_total > 6:
            bi = 0
            si = 0
            while len(proposals) < target_total and (bi < len(balanced) or si < len(seeded)):
                if bi < len(balanced):
                    proposals.append(balanced[bi])
                    bi += 1
                    if len(proposals) >= target_total:
                        break
                if si < len(seeded):
                    proposals.append(seeded[si])
                    si += 1
        else:
            proposals = balanced + seeded

        if len(proposals) < target_total:
            used_ids = {p["option_id"] for p in proposals}
            for candidate in balanced + seeded:
                if len(proposals) >= target_total:
                    break
                if candidate["option_id"] in used_ids:
                    continue
                proposals.append(candidate)
                used_ids.add(candidate["option_id"])

        proposals = proposals[:target_total]

        for p in proposals:
            p["recommended"] = False

        for i, p in enumerate(balanced):
            p["label"] = f"Balanced {i + 1}"

        for i, p in enumerate(seeded):
            p["label"] = f"Seeded {i + 1}"

        if proposals:
            best = min(
                proposals,
                key=lambda p: p.get("weighted_score", float("inf")),
            )
            best["recommended"] = True

        self._pending_proposals = {p["option_id"]: p for p in proposals}
        self._forced_sit_out_ids = None
        return proposals

    def _collect_proposals(self, n_options: int, target_per_strategy: int) -> tuple[list[dict], list[dict]]:
        """Distinct candidate plans, with option ids: (balanced, seeded)."""
        balanced: list[dict] = []
        seeded: list[dict] = []
        seen: set = set()
        target_balanced = max(target_per_strategy, n_options)

        if self._forced_sit_out_ids is None and self._sit_out_count > 0:
            _ranked_all = self._ranked_players(self._round_pool())
            n_sit_variants = max(2, min(n_options, 8))
            _sit_variants: list[list[str] | None] = [
                [p.id for p in combo] for combo in self._rank_sit_out_combos(_ranked_all, max_combos=n_sit_variants)
            ]
        else:
            _sit_variants = [self._forced_sit_out_ids]

        for attempt in range(target_balanced * 4):
            if len(balanced) >= target_balanced:
                break
            self._forced_sit_out_ids = _sit_variants[attempt % len(_sit_variants)]
            plan = self._plan_round()
            fp = self._plan_fingerprint(plan)
            if fp not in seen:
                seen.add(fp)
                plan["option_id"] = f"prop-{random.randbytes(8).hex()}"
                balanced.append(plan)

        seeded_candidates = [
            (False, 0),
            (True, 1),
            (True, 2),
            (True, 0),
            (False, 1),
            (False, 2),
        ]
        seeded_attempts = 0
        while len(seeded) < target_per_strategy and seeded_attempts < 24:
            seeded_attempts += 1
            for sit_variant_idx, (minimize_repeats, swap_variant) in enumerate(seeded_candidates * 2):
                if len(seeded) >= target_per_strategy:
                    break
                self._forced_sit_out_ids = _sit_variants[sit_variant_idx % len(_sit_variants)]
                if self.team_mode:
                    plan = self._plan_round_seeded_team(
                        minimize_repeats=minimize_repeats,
                        swap_variant=swap_variant,
                    )
                else:
                    plan = self._plan_round_seeded_position(
                        minimize_repeats=minimize_repeats,
                        swap_variant=swap_variant,
                    )
                fp = self._plan_fingerprint(plan)
                if fp in seen:
                    continue
                seen.add(fp)
                plan["option_id"] = f"prop-{random.randbytes(8).hex()}"
                seeded.append(plan)

        if any(p.get("skill_gap_violations", 0) > 0 for p in (balanced + seeded)):
            target_balanced = max(target_balanced, 5)
            for attempt in range(15):
                if len(balanced) >= target_balanced:
                    break
                self._forced_sit_out_ids = _sit_variants[attempt % len(_sit_variants)]
                plan = self._plan_round()
                fp = self._plan_fingerprint(plan)
                if fp not in seen:
                    seen.add(fp)
                    plan["option_id"] = f"prop-{random.randbytes(8).hex()}"
                    balanced.append(plan)

        return balanced, seeded

    # ------------------------------------------------------------------ #
    # Round generation
    # ------------------------------------------------------------------ #

    def generate_next_round(self, option_id: str | None = None) -> list[Match]:
        """Generate pairings for the next round based on current standings.

        If *option_id* matches a cached proposal, that plan is committed.
        Otherwise a fresh plan is computed.
        """
        if self.num_rounds > 0 and self.current_round >= self.num_rounds:
            raise RuntimeError("All rounds have been played")
        if self._mexicano_ended:
            raise RuntimeError("Mexicano phase has ended")

        pmap = self._player_map

        if option_id and option_id in self._pending_proposals:
            plan = self._pending_proposals[option_id]
            self._pending_proposals.clear()

            sit_out_players = [pmap[pid] for pid in plan["sit_out_ids"]]
            self._register_sit_outs(sit_out_players)

            matches: list[Match] = []
            for i, mp in enumerate(plan["matches"]):
                court = self.courts[i % len(self.courts)] if self.courts else None
                m = Match(
                    team1=[pmap[pid] for pid in mp["team1_ids"]],
                    team2=[pmap[pid] for pid in mp["team2_ids"]],
                    court=court,
                    round_number=self.current_round + 1,
                    round_label=f"Round {self.current_round + 1}",
                )
                matches.append(m)

            self.rounds.append(matches)
            for m in matches:
                self._match_index[m.id] = m
            self.current_round += 1
            return matches

        self._pending_proposals.clear()
        ranked = self._ranked_players(self._round_pool())

        sitting = self._choose_sit_outs(ranked)
        sitting_ids = {p.id for p in sitting}
        self._register_sit_outs(sitting)

        playing = [p for p in ranked if p.id not in sitting_ids]

        matches = []
        groups = self._optimize_groups(self._form_groups(playing))
        for i, group in enumerate(groups):
            team1, team2 = self._best_pairing(group)
            court = self.courts[i % len(self.courts)] if self.courts else None
            m = Match(
                team1=team1,
                team2=team2,
                court=court,
                round_number=self.current_round + 1,
                round_label=f"Round {self.current_round + 1}",
            )
            matches.append(m)

        self.rounds.append(matches)
        for m in matches:
            self._match_index[m.id] = m
        self.current_round += 1
        return matches

    def generate_custom_round(
        self,
        match_specs: list[dict],
        sit_out_ids: list[str] | None = None,
    ) -> list[Match]:
        """Commit a manually-specified round.

        Parameters
        ----------
        match_specs : list of dicts
            Each dict must contain ``team1_ids`` and ``team2_ids``.
        sit_out_ids : list of player IDs (optional)
            Players sitting out this round.
        """
        if self.num_rounds > 0 and self.current_round >= self.num_rounds:
            raise RuntimeError("All rounds have been played")
        if self._mexicano_ended:
            raise RuntimeError("Mexicano phase has ended")

        pmap = self._player_map
        all_player_ids = set(pmap.keys())
        used_ids: set[str] = set()

        matches: list[Match] = []
        for i, spec in enumerate(match_specs):
            t1_ids = spec.get("team1_ids", [])
            t2_ids = spec.get("team2_ids", [])
            if len(t1_ids) != 2 or len(t2_ids) != 2:
                raise ValueError(f"Match {i + 1}: each team must have exactly 2 players")
            for pid in t1_ids + t2_ids:
                if pid not in pmap:
                    raise ValueError(f"Unknown player ID: {pid}")
                if pid in used_ids:
                    raise ValueError(f"Player {pmap[pid].name} appears in multiple matches")
                used_ids.add(pid)

            court = self.courts[i % len(self.courts)] if self.courts else None
            m = Match(
                team1=[pmap[pid] for pid in t1_ids],
                team2=[pmap[pid] for pid in t2_ids],
                court=court,
                round_number=self.current_round + 1,
                round_label=f"Round {self.current_round + 1}",
            )
            matches.append(m)

        if sit_out_ids is not None:
            for pid in sit_out_ids:
                if pid not in pmap:
                    raise ValueError(f"Unknown sit-out player ID: {pid}")
            sitting = [pmap[pid] for pid in sit_out_ids]
        else:
            sitting = [pmap[pid] for pid in (all_player_ids - used_ids)]

        for p in sitting:
            self._sit_out_counts[p.id] += 1
        self.sit_outs.append(sitting)

        self._pending_proposals.clear()
        self.rounds.append(matches)
        for m in matches:
            self._match_index[m.id] = m
        self.current_round += 1
        return matches

    # ------------------------------------------------------------------ #
    # Queries
    # ------------------------------------------------------------------ #

    def current_round_matches(self) -> list[Match]:
        if not self.rounds:
            return []
        return self.rounds[-1]

    def pending_matches(self) -> list[Match]:
        if not self.rounds:
            return []
        return [m for m in self.rounds[-1] if m.status != MatchStatus.COMPLETED]

    def all_matches(self) -> list[Match]:
        return [m for rnd in self.rounds for m in rnd]

    @property
    def is_finished(self) -> bool:
        if self._phase == MexPhase.PLAYOFFS:
            return self.winners() is not None
        if self._phase == MexPhase.FINISHED:
            return True
        if self.num_rounds == 0:
            return False
        return self.current_round >= self.num_rounds and not self.pending_matches()

    @property
    def phase(self) -> MexPhase:
        return self._phase

    @property
    def mexicano_ended(self) -> bool:
        return self._mexicano_ended

    def end_mexicano(self) -> None:
        """Close Mexicano rounds and move to decision point before play-offs."""
        if self.pending_matches():
            raise RuntimeError("Complete the current round before ending Mexicano")
        if self._phase == MexPhase.PLAYOFFS:
            raise RuntimeError("Play-offs already started")
        self._mexicano_ended = True

    def undo_end_mexicano(self) -> None:
        """Revert the end-mexicano decision, allowing more rounds."""
        if self._phase == MexPhase.PLAYOFFS:
            raise RuntimeError("Cannot undo: play-offs already started")
        if self._phase == MexPhase.FINISHED:
            raise RuntimeError("Cannot undo: tournament already finished")
        if not self._mexicano_ended:
            raise RuntimeError("Mexicano phase has not been ended")
        self._mexicano_ended = False

    def finish_without_playoffs(self) -> None:
        """Finish tournament directly without creating a play-off phase."""
        self.end_mexicano()
        self._phase = MexPhase.FINISHED

    def update_courts(self, courts: list[Court]) -> None:
        """Replace the court list used for future round generation."""
        self.courts = list(courts)

    # ------------------------------------------------------------------ #
    # Play-off support
    # ------------------------------------------------------------------ #

    def start_playoffs(
        self,
        team_player_ids: list[str] | None = None,
        n_teams: int = 4,
        double_elimination: bool = False,
        extra_participants: list[dict] | None = None,
        playoff_teams: list[list[str]] | None = None,
    ):
        """Start a play-off bracket after the Mexicano rounds are complete."""
        if self.pending_matches():
            raise RuntimeError("Complete the current round before starting play-offs")
        if not self._mexicano_ended:
            raise RuntimeError("End Mexicano first before starting play-offs")
        if self.playoff_bracket is not None:
            raise RuntimeError("Play-offs already started")

        # Reject bad ids before any external is registered below.
        known = set(self._player_map) | {
            e["placeholder_id"] for e in extra_participants or [] if e.get("placeholder_id")
        }
        composed = [pid for team in playoff_teams or [] for pid in team]
        if any(pid not in known for pid in composed):
            raise KeyError("A play-off team contains an unknown player")
        if len(set(composed)) != len(composed) or any(not team for team in playoff_teams or []):
            raise ValueError("Every play-off team needs its own players")

        # Before the externals get their records: their score counts as points as it is.
        est = self._playoff_points()

        ext_id_map: dict[str, str] = {}
        extra_singleton_players: list[Player] = []
        if extra_participants:
            for entry in extra_participants:
                p = Player(name=entry["name"])
                self._register_external(p, entry.get("score", 0))
                placeholder = entry.get("placeholder_id")
                if placeholder:
                    ext_id_map[placeholder] = p.id
                else:
                    extra_singleton_players.append(p)

        if team_player_ids and ext_id_map:
            team_player_ids = [ext_id_map.get(pid, pid) for pid in team_player_ids]
        if playoff_teams and ext_id_map:
            playoff_teams = [[ext_id_map.get(pid, pid) for pid in team] for team in playoff_teams]

        if team_player_ids is None:
            lb = self.leaderboard()
            team_player_ids = [e["player_id"] for e in lb[:n_teams]]

        self._validate_unique_ids(team_player_ids)
        if extra_participants:
            for entry in extra_participants:
                placeholder = entry.get("placeholder_id")
                real_id = ext_id_map.get(placeholder, "") if placeholder else ""
                if real_id:
                    est[real_id] = float(entry.get("score", 0))
            for ep in extra_singleton_players:
                est[ep.id] = float(self.scores[ep.id])

        if playoff_teams is not None:
            # Pre-composed teams override automatic pairing.
            teams = []
            for member_ids in playoff_teams:
                team_members = [self._player_by_id(pid) for pid in member_ids]
                teams.append(team_members)
            # Sort by combined estimated score descending.
            teams.sort(
                key=lambda team: sum(est.get(p.id, 0.0) for p in team),
                reverse=True,
            )
        elif self.team_mode:
            sorted_ids = sorted(team_player_ids, key=lambda pid: est.get(pid, 0.0), reverse=True)
            teams = [[self._player_by_id(pid)] for pid in sorted_ids]
        else:
            pairs = self._pair_playoff_player_ids(team_player_ids)
            pairs.sort(
                key=lambda pair: est.get(pair[0], 0.0) + est.get(pair[1], 0.0),
                reverse=True,
            )
            teams = [[self._player_by_id(pid1), self._player_by_id(pid2)] for pid1, pid2 in pairs]

        extra_singleton_players.sort(
            key=lambda p: est.get(p.id, 0.0),
            reverse=True,
        )
        for ep in extra_singleton_players:
            teams.append([ep])

        if len(teams) < 2:
            raise RuntimeError("Need at least 2 teams to start play-offs")

        if double_elimination:
            self.playoff_bracket = DoubleEliminationBracket(teams, courts=self.courts)
        else:
            self.playoff_bracket = SingleEliminationBracket(teams)

        self._est_cache = None
        self.playoff_externals = {
            p.id: est[p.id] for team in teams for p in team if p.id not in {x.id for x in self.players}
        }
        self._phase = MexPhase.PLAYOFFS

    def _register_external(self, p: Player, score: float) -> None:
        """Give a play-off guest the per-player records every lookup expects."""
        self._player_map[p.id] = p
        self.scores[p.id] = score
        self._matches_played[p.id] = 0
        self._wins[p.id] = 0
        self._draws[p.id] = 0
        self._losses[p.id] = 0
        self._sit_out_counts[p.id] = 0
        self._partner_history[p.id] = defaultdict(int)
        self._opponent_history[p.id] = defaultdict(int)
        self._partner_history_rounds[p.id] = defaultdict(list)
        self._opponent_history_rounds[p.id] = defaultdict(list)

    def plan_playoffs(
        self,
        advancing_player_ids: list[str] | None = None,
        extra_players: Externals = None,
        *,
        double_elimination: bool | None = None,
        espejo: bool = False,
        playoff_teams: list[list[str]] | None = None,
        num_winners: int = 1,
        third_place: bool = False,
        espejo_split: bool = False,
        oro_player_ids: list[str] | None = None,
        plata_player_ids: list[str] | None = None,
        oro_extra_players: Externals = None,
        plata_extra_players: Externals = None,
        plata_third_place: bool = False,
        seed_order: list[list[str]] | None = None,
        oro_seed_order: list[list[str]] | None = None,
        plata_seed_order: list[list[str]] | None = None,
    ) -> PlayoffPlan:
        """Build the play-off bracket without changing the tournament.

        Same options as :meth:`GroupPlayoffTournament.plan_playoffs`.  Players
        keep the order of the table; an external participant goes above the
        first player with fewer points than their score.  Individual mode pairs
        neighbours in that order.
        """
        if self.playoff_bracket is not None:
            raise RuntimeError("Play-offs already started")
        if self.pending_matches():
            raise RuntimeError("Complete the current round before starting play-offs")
        if not self._mexicano_ended:
            raise RuntimeError("End Mexicano first before starting play-offs")

        points = self._playoff_points()
        table = [row["player_id"] for row in self.leaderboard() if not row["removed"]]
        players = {p.id: p for p in self.players}
        external_scores: dict[str, float] = {}
        ids_by_placeholder: dict[str, str] = {}

        def seed(
            ids: list[str],
            extras: Externals,
            order: list[list[str]] | None,
            composed: list[list[str]] | None = None,
        ) -> list[list[Player]]:
            self._validate_unique_ids(ids)
            for pid in ids:
                if pid not in points or pid not in table:
                    raise KeyError(f"Player {pid} not found in tournament")
            ranked = sorted(ids, key=table.index)
            guests: list[str] = []
            for raw in extras or []:
                entry = ExternalEntry(*raw)
                guest = Player(name=entry.name)
                guests.append(guest.id)
                players[guest.id] = guest
                points[guest.id] = external_scores[guest.id] = float(entry.score)
                if entry.placeholder_id:
                    if entry.placeholder_id in ids_by_placeholder or entry.placeholder_id in players:
                        raise ValueError("External participant ids must be unique")
                    ids_by_placeholder[entry.placeholder_id] = guest.id
            for guest_id in sorted(guests, key=lambda pid: -points[pid]):
                at = next((i for i, pid in enumerate(ranked) if points[pid] < points[guest_id]), len(ranked))
                ranked.insert(at, guest_id)

            def resolve(entries: list[list[str]]) -> list[list[str]]:
                return [[ids_by_placeholder.get(pid, pid) for pid in entry] for entry in entries]

            if composed is not None:
                teams = compose_teams(resolve(composed), players)
            elif self.team_mode:
                teams = [[players[pid]] for pid in ranked]
            elif len(ranked) % 2:
                raise RuntimeError(f"Need an even number of advancing players to form teams (got {len(ranked)})")
            else:
                teams = [[players[a], players[b]] for a, b in zip(ranked[::2], ranked[1::2])]
            if order is not None:
                return apply_order(teams, resolve(order))
            if composed is not None or not self.team_mode:
                teams.sort(key=lambda team: -sum(points[p.id] for p in team))
            return teams

        split_only = (
            oro_player_ids,
            plata_player_ids,
            oro_extra_players,
            plata_extra_players,
            plata_third_place,
            oro_seed_order,
            plata_seed_order,
        )
        if not espejo_split and any(split_only):
            raise RuntimeError("Oro/Plata options require the split Espejo mode")
        if espejo_split:
            check_split_options(
                advancing_player_ids=advancing_player_ids,
                extra_players=extra_players,
                playoff_teams=playoff_teams,
                double_elimination=double_elimination,
                num_winners=num_winners,
                seed_order=seed_order,
            )
            oro_ids, plata_ids = list(oro_player_ids or []), list(plata_player_ids or [])
            check_split_players(oro_ids, plata_ids)
            upper = seed(oro_ids, oro_extra_players, oro_seed_order)
            lower = seed(plata_ids, plata_extra_players, plata_seed_order)
            check_split_side("Oro", upper, third_place)
            check_split_side("Plata", lower, plata_third_place)
            bracket: PlayoffBracket = EspejoSplitBracket(
                upper, lower, third_place=third_place, lower_third_place=plata_third_place
            )
        else:
            teams = seed(list(advancing_player_ids or []), extra_players, seed_order, playoff_teams)
            if len(teams) < 2:
                raise RuntimeError("Need at least 2 teams to start play-offs")
            bracket = build_bracket(
                teams,
                double_elimination=bool(double_elimination),
                espejo=espejo,
                num_winners=num_winners,
                third_place=third_place,
                courts=self.courts,
            )
        return PlayoffPlan(
            bracket=bracket,
            double_elimination=bool(double_elimination),
            external_scores=external_scores,
            placeholders={pid: placeholder for placeholder, pid in ids_by_placeholder.items()},
        )

    def start_planned_playoffs(self, plan: PlayoffPlan) -> None:
        """Apply a plan of :meth:`plan_playoffs`."""
        for side in bracket_sides(plan.bracket).values():
            for p in (p for team in side.original_teams for p in team):
                if p.id in plan.external_scores:
                    self._register_external(p, plan.external_scores[p.id])
        self._est_cache = None
        self.playoff_externals = plan.external_scores
        self._phase = MexPhase.PLAYOFFS
        self._install_bracket(plan.bracket)

    def _install_bracket(self, bracket: PlayoffBracket) -> None:
        self.playoff_bracket = bracket
        self.pending_playoff_matches()  # assigns courts

    def _standings_rows(self) -> list[dict]:
        return self.leaderboard()

    def seed_info(self) -> dict[str, SeedInfo]:
        points = self._playoff_points()
        return {
            row["player_id"]: SeedInfo(rank=row["rank"], points=round(points.get(row["player_id"], 0.0), 1))
            for row in self.leaderboard()
        }

    def playoff_matches(self) -> list[Match]:
        """All play-off matches."""
        return bracket_matches(self.playoff_bracket) if self.playoff_bracket is not None else []

    def _assign_courts_to_pending_playoff_matches(self, pending: list[Match]) -> None:
        """Assign courts to pending play-off matches when missing."""
        if not self.courts:
            return
        for idx, match in enumerate(pending):
            if match.court is None:
                match.court = self.courts[idx % len(self.courts)]

    def pending_playoff_matches(self) -> list[Match]:
        """Play-off matches that can be played now."""
        if self.playoff_bracket is None:
            return []
        pending = self.playoff_bracket.pending_matches()
        self._assign_courts_to_pending_playoff_matches(pending)
        return pending

    def record_playoff_result(
        self,
        match_id: str,
        score: tuple[int, int],
        sets: list[tuple[int, int]] | None = None,
    ):
        """Record a play-off match result."""
        if self.playoff_bracket is None:
            raise RuntimeError("Play-offs not started")
        m = wd.bracket_match(self.playoff_bracket, match_id)
        if m is not None and m.walkover:
            raise ValueError("This result is a walkover and cannot be edited")
        unwind = m is not None and wd.has_forfeits(self.withdrawals) and wd.winner_changes(m, score)
        snapshot = wd.snapshot_bracket(self.playoff_bracket) if unwind else None
        try:
            if unwind:
                wd.forget_walkovers(self.withdrawals, wd.unwind_downstream_walkovers(self.playoff_bracket, match_id))
            self.playoff_bracket.record_result(match_id, score, sets=sets)
        except Exception:
            if snapshot is not None:
                self.playoff_bracket = snapshot
            raise
        self.resolve_forfeits()

    def resolve_forfeits(self) -> list[Match]:
        """Create the walkovers owed by withdrawn entries, then re-check the finish."""
        if self.playoff_bracket is None:
            return []
        created = wd.resolve_bracket_forfeits(self.playoff_bracket, self.withdrawals)
        if self.winners() is not None:
            self._phase = MexPhase.FINISHED
        return created

    def clear_playoff_result(self, match_id: str) -> None:
        """Revert a play-off match to unplayed (play-offs phase only)."""
        if self.playoff_bracket is None or self._phase != MexPhase.PLAYOFFS:
            raise MatchClearBlocked("Play-off results can only be cleared while the play-offs are running")
        m = wd.bracket_match(self.playoff_bracket, match_id)
        if m is not None and m.walkover:
            raise MatchClearBlocked("This result is a walkover; clear the match that fed it instead")
        if not wd.has_forfeits(self.withdrawals):
            self.playoff_bracket.clear_result(match_id)
            return
        snapshot = wd.snapshot_bracket(self.playoff_bracket)
        try:
            wd.forget_walkovers(self.withdrawals, wd.unwind_downstream_walkovers(self.playoff_bracket, match_id))
            self.playoff_bracket.clear_result(match_id)
        except Exception:
            self.playoff_bracket = snapshot
            raise
        self.resolve_forfeits()

    # ------------------------------------------------------------------ #
    # Withdrawals (play-offs phase only; rounds use the remove endpoint)
    # ------------------------------------------------------------------ #

    def withdrawal_record_for(self, person_id: str) -> wd.WithdrawalRecord | None:
        """The withdrawal covering *person_id*, if any."""
        return next((r for r in self.withdrawals.values() if person_id in r.member_ids), None)

    def plan_withdrawal(self, person_id: str) -> wd.WithdrawalPlan:
        """Dry run of :meth:`withdraw`."""
        if self._phase == MexPhase.FINISHED:
            raise WithdrawalBlocked("The tournament is finished")
        if self._phase != MexPhase.PLAYOFFS or self.playoff_bracket is None:
            raise WithdrawalBlocked("Use remove player during the Mexicano rounds")
        if self.withdrawal_record_for(person_id) is not None:
            raise WithdrawalBlocked("This participant has already withdrawn")
        team = wd.find_bracket_entry(self.playoff_bracket, person_id, self.team_roster)
        if team is None:
            if any(p.id == person_id for p in self.players):
                raise WithdrawalBlocked("This participant is not in the play-offs")
            raise KeyError(f"Player {person_id} not found in tournament")
        return wd.plan_bracket_forfeit(self.playoff_bracket, team, self.withdrawals)

    def withdraw(
        self,
        person_id: str,
        *,
        template: wd.WalkoverTemplate | None = None,
        expected_kind: wd.WithdrawalKind | None = None,
        by: str | None = None,
        at: float | None = None,
    ) -> tuple[wd.WithdrawalRecord, list[Match]]:
        """Forfeit the play-off entry of *person_id*: its bracket matches become walkovers."""
        at = time.time() if at is None else at
        plan = self.plan_withdrawal(person_id)
        if expected_kind is not None and plan.kind != expected_kind:
            raise WithdrawalBlocked("The withdrawal outcome changed; review it again")
        if plan.blockers:
            raise WithdrawalBlocked("Settle the pending, disputed or under-review scores first")
        assert self.playoff_bracket is not None
        snapshot = wd.snapshot_bracket(self.playoff_bracket)
        try:
            record, created = wd.apply_bracket_forfeit(
                self.playoff_bracket,
                plan.entry,
                self.withdrawals,
                template,
                member_ids=wd.entry_member_ids(plan.entry, self.team_roster),
                by=by,
                at=at,
            )
        except Exception:
            self.playoff_bracket = snapshot
            self.withdrawals.pop(plan.entry_key, None)
            raise
        self.resolve_forfeits()
        return record, created

    def undo_block_reason(self, entry_key: str) -> str | None:
        """Play-off forfeits are never undone."""
        return "Play-off withdrawals cannot be undone" if entry_key in self.withdrawals else "No such withdrawal"

    def winners(self) -> list[list[Player]] | None:
        """All (equal) winners once everything is decided, else ``None``."""
        if self.playoff_bracket is not None:
            return bracket_winners(self.playoff_bracket)
        if self._phase == MexPhase.FINISHED:
            lb = self.leaderboard()
            if lb:
                return [[self._player_map[lb[0]["player_id"]]]]
        return None

    def champion(self) -> list[Player] | None:
        """The single winner, or ``None`` while undecided or when several share the title."""
        winners = self.winners()
        return winners[0] if winners and len(winners) == 1 else None
