"""Scoring, leaderboard, and match-recording logic for MexicanoTournament."""

from __future__ import annotations

from ...models import MatchStatus, MexPhase, Player, reset_match_result
from ..errors import MatchClearBlocked
from .. import pairing as pairing_mod
from ..elo import DEFAULT_RATING, compute_expected_score


class ScoringMixin:
    """Scoring, credits, leaderboard, and player stats methods."""

    @staticmethod
    def _normalize_credit(detail: dict | int) -> dict:
        """Normalize a credit entry to the full breakdown dict format."""
        if isinstance(detail, dict):
            detail.setdefault("relative_strength", 0.0)
            detail.setdefault("scale", 1.0)
            return detail
        return {
            "raw": detail,
            "scale": 1.0,
            "relative_strength": 0.0,
            "strength_mult": 1.0,
            "loss_disc": 1.0,
            "win_bonus": 0,
            "final": detail,
        }

    def _collect_per_person_repeats(
        self,
        t1: list[Player],
        t2: list[Player],
        accumulator: dict[str, dict],
    ) -> None:
        """Populate per-person partner/opponent repeat details for a match.

        Mutates *accumulator* in-place, adding or updating entries keyed
        by player name.
        """
        for team, other_team in [(t1, t2), (t2, t1)]:
            for p in team:
                if p.name not in accumulator:
                    accumulator[p.name] = {
                        "player_id": p.id,
                        "partner_repeats": [],
                        "opponent_repeats": [],
                    }
                detail = accumulator[p.name]
                partner = [x for x in team if x.id != p.id]
                if partner:
                    cnt = self._partner_history[p.id].get(partner[0].id, 0)
                    if cnt > 0:
                        detail["partner_repeats"].append(
                            {
                                "player": partner[0].name,
                                "count": cnt,
                            }
                        )
                for opp in other_team:
                    cnt = self._opponent_history[p.id].get(opp.id, 0)
                    if cnt > 0:
                        detail["opponent_repeats"].append(
                            {
                                "player": opp.name,
                                "count": cnt,
                            }
                        )

    def _find_match_by_id(self, match_id: str):
        """O(1) match lookup via ``_match_index``; raises KeyError if not found."""
        m = self._match_index.get(match_id)
        if m is None:
            raise KeyError(f"Match {match_id} not found")
        return m

    def _update_wdl(self, team: list[Player], own_score: int, other_score: int, delta: int = 1) -> None:
        """Update win/draw/loss counters for all players in *team*."""
        for p in team:
            if own_score > other_score:
                self._wins[p.id] += delta
            elif own_score < other_score:
                self._losses[p.id] += delta
            else:
                self._draws[p.id] += delta

    # ------------------------------------------------------------------ #
    # Ranking
    # ------------------------------------------------------------------ #

    def leaderboard(self) -> list[dict]:
        """Return sorted leaderboard with total and per-match average points.

        When players have played different numbers of matches (e.g. rolling mode
        with sit-outs), ``avg_points`` becomes the primary sort key so that
        players who sat out aren't unfairly penalised.  Each entry carries a
        ``ranked_by_avg`` boolean so the frontend can highlight the active
        sort column.
        """
        est = self._estimated_scores()
        board = []
        for p in self.players:
            played = self._matches_played[p.id]
            total = self.scores[p.id]
            board.append(
                {
                    "player": p.name,
                    "player_id": p.id,
                    "total_points": total,
                    "estimated_points": round(est[p.id], 2),
                    "matches_played": played,
                    "avg_points": round(total / played, 2) if played > 0 else 0.0,
                    "sat_out": self._sit_out_counts[p.id],
                    "wins": self._wins.get(p.id, 0),
                    "draws": self._draws.get(p.id, 0),
                    "losses": self._losses.get(p.id, 0),
                    "buchholz": round(self._buchholz_score(p.id), 2),
                }
            )

        # Use avg as primary sort when match counts differ; otherwise total
        # (when counts are equal avg ∝ total so the order is identical).
        # Buchholz acts as the final tiebreaker in both modes.
        counts = {e["matches_played"] for e in board}
        ranked_by_avg = len(counts) > 1
        if ranked_by_avg:
            board.sort(key=lambda x: (-x["avg_points"], -x["total_points"], -x["buchholz"]))
        else:
            board.sort(key=lambda x: (-x["total_points"], -x["avg_points"], -x["buchholz"]))

        for i, entry in enumerate(board):
            entry["rank"] = i + 1
            entry["ranked_by_avg"] = ranked_by_avg
            entry["removed"] = False

        # Append removed players after the ranked section — their past stats are
        # preserved for transparency but they are no longer competing.
        for p in getattr(self, "_removed_players", []):
            played = self._matches_played.get(p.id, 0)
            total = self.scores.get(p.id, 0)
            board.append(
                {
                    "player": p.name,
                    "player_id": p.id,
                    "total_points": total,
                    "estimated_points": round(est.get(p.id, 0.0), 2),
                    "matches_played": played,
                    "avg_points": round(total / played, 2) if played > 0 else 0.0,
                    "sat_out": self._sit_out_counts.get(p.id, 0),
                    "wins": self._wins.get(p.id, 0),
                    "draws": self._draws.get(p.id, 0),
                    "losses": self._losses.get(p.id, 0),
                    "buchholz": round(self._buchholz_score(p.id), 2),
                    "rank": None,
                    "ranked_by_avg": ranked_by_avg,
                    "removed": True,
                }
            )

        return board

    def player_stats(self) -> dict:
        """Return detailed partner/opponent history for each player."""
        stats = {}
        for p in self.players:
            partners = [
                {"player": self._player_by_id(pid).name, "count": cnt}
                for pid, cnt in self._partner_history[p.id].items()
                if cnt > 0
            ]
            opponents = [
                {"player": self._player_by_id(pid).name, "count": cnt}
                for pid, cnt in self._opponent_history[p.id].items()
                if cnt > 0
            ]
            stats[p.name] = {
                "player_id": p.id,
                "partners": sorted(partners, key=lambda x: -x["count"]),
                "opponents": sorted(opponents, key=lambda x: -x["count"]),
                "total_partner_repeats": sum(max(0, c - 1) for c in self._partner_history[p.id].values()),
                "total_opponent_repeats": sum(max(0, c - 1) for c in self._opponent_history[p.id].values()),
            }
        return stats

    def _player_by_id(self, pid: str) -> Player:
        player = self._player_map.get(pid)
        if player is None:
            raise KeyError(pid)
        return player

    def recommend_playoff_teams(self, n_teams: int = 4) -> list[dict]:
        """Recommend top N participants from the leaderboard."""
        points = self._playoff_points()
        rows = self.leaderboard()[:n_teams]
        return [{**row, "playoff_points": round(points.get(row["player_id"], 0.0), 1)} for row in rows]

    @staticmethod
    def _pair_playoff_player_ids(player_ids: list[str]) -> list[tuple[str, str]]:
        """Pair seed-ordered player IDs into adjacent teams of two."""
        if len(player_ids) < 2:
            raise RuntimeError("Need at least 2 players to start play-offs")

        if len(player_ids) % 2 == 1:
            player_ids = player_ids[:-1]

        pairs: list[tuple[str, str]] = []
        for idx in range(0, len(player_ids), 2):
            p1 = player_ids[idx]
            p2 = player_ids[idx + 1]
            if p1 == p2:
                raise RuntimeError("Play-off participants must be unique")
            pairs.append((p1, p2))
        return pairs

    @staticmethod
    def _validate_unique_ids(player_ids: list[str]) -> None:
        """Ensure no duplicate player IDs are present in selection."""
        if len(set(player_ids)) != len(player_ids):
            raise RuntimeError("Play-off participants must be unique")

    def _ranked_players(self, pool: list[Player]) -> list[Player]:
        """Players sorted by projected score descending, accounting for sit-outs."""
        est = self._estimated_scores()
        players = list(pool)
        players.sort(key=lambda p: -est[p.id])
        return players

    def _playoff_points(self) -> dict[str, float]:
        """Points each player enters the play-offs with: the scale of an external participant's score.

        Total points, projected to the most matches played when the counts differ.
        """
        return dict(self._estimated_scores())

    def _estimated_scores(self) -> dict[str, float]:
        """Estimate scores normalised to the maximum number of matches played.

        Players who sat out a round have fewer matches.  To make the
        ``skill_gap`` comparison fair we extrapolate their score as if
        they had played as many matches as the most-active player, using
        their per-match average.

        When no matches have been played yet (round 0) and
        ``initial_strength`` is set, the strengths stand in for scores so
        that round-1 grouping and pairing respect them; see
        :meth:`_strength_as_points`.

        The result is cached and invalidated by ``record_result`` since scores
        never change during proposal generation — avoiding hundreds of thousands
        of redundant recomputations in ``propose_pairings``.
        """
        if self._est_cache is not None:
            return self._est_cache

        # Use initial strength as proxy when no matches played yet.
        initial = getattr(self, "initial_strength", None)
        max_played = max(self._matches_played.values()) if self._matches_played else 0
        if max_played == 0 and initial:
            estimated = self._strength_as_points(initial)
            self._est_cache = estimated
            return estimated

        estimated: dict[str, float] = {}
        for pid, raw_score in self.scores.items():
            played = self._matches_played[pid]
            if played > 0 and played < max_played:
                mean_per_match = raw_score / played
                estimated[pid] = raw_score + mean_per_match * (max_played - played)
            else:
                estimated[pid] = float(raw_score)
        self._est_cache = estimated
        return estimated

    def _strength_as_points(self, initial: dict[str, float]) -> dict[str, float]:
        """Turn ELO-scale strengths into the points each player expects per match.

        ``skill_gap`` and the pairing balance are measured in match points, so
        raw ratings (around 1000) would put almost every round-1 group over
        the gap.  Each player instead gets ``total_points_per_match`` times
        their ELO expected score against the field average: a 1200 player in
        a 1000 field expects about 24 of 32 points.  Order is unchanged, and
        the values are on the same scale as the scores after one round.
        """
        values = {pid: float(initial.get(pid, DEFAULT_RATING)) for pid in self.scores}
        if not values:
            return {}
        mean = sum(values.values()) / len(values)
        total = self.total_points_per_match
        return {pid: total * compute_expected_score(v, mean) for pid, v in values.items()}

    # ------------------------------------------------------------------ #
    # Record results
    # ------------------------------------------------------------------ #

    def _points_target_for(self, match) -> int:
        """Return the points a round match must sum to.

        An organiser-set ``format_override.points_target`` wins; otherwise the
        tournament-wide ``total_points_per_match`` applies.
        """
        override = getattr(match, "format_override", None)
        if override is not None and override.points_target:
            return override.points_target
        return self.total_points_per_match

    def _check_points_sum(self, match, score: tuple[int, int]) -> None:
        """Raise ValueError unless *score* sums to the match's points target."""
        target = self._points_target_for(match)
        s1, s2 = score
        if s1 + s2 != target:
            raise ValueError(f"Scores must sum to {target}, got {s1} + {s2} = {s1 + s2}")

    def record_result(self, match_id: str, score: tuple[int, int]):
        """Record (or re-record) a match result.

        Both scores must sum to the match's points target
        (``_points_target_for``).  When that target differs from the
        tournament total, credited points are scaled to the tournament total
        (``raw * total / target``) so standings stay comparable; ``m.score``
        keeps the score as played.  If the match was already completed, the
        previous credits are reversed first so that re-recording is safe.
        """
        self._est_cache = None  # scores are about to change
        m = self._find_match_by_id(match_id)
        s1, s2 = score
        self._check_points_sum(m, score)
        target = self._points_target_for(m)
        scale = self.total_points_per_match / target if target != self.total_points_per_match else 1.0

        # ── Undo previous result if re-recording ──
        was_completed = m.status == MatchStatus.COMPLETED
        if was_completed:
            prev_credits = self._match_credits.get(m.id, {})
            for pid, detail in prev_credits.items():
                norm = self._normalize_credit(detail)
                self.scores[pid] -= norm["final"]
                self._raw_scores[pid] = self._raw_scores.get(pid, 0) - norm["raw"]
            prev_s1, prev_s2 = m.score
            self._update_wdl(m.team1, prev_s1, prev_s2, delta=-1)
            self._update_wdl(m.team2, prev_s2, prev_s1, delta=-1)

        m.score = score
        m.status = MatchStatus.COMPLETED

        # Compute strength multipliers BEFORE updating scores
        all_players = list(m.team1) + list(m.team2)
        all_experienced = all(self._matches_played[p.id] >= self.strength_min_matches for p in all_players)
        if self.strength_weight > 0.0 and all_experienced:
            rs1 = self._relative_strength(m.team1, m.team2)
            rs2 = self._relative_strength(m.team2, m.team1)
            # Scale the strength effect by outcome factor
            if s1 > s2:
                factor1, factor2 = self.strength_win_factor, self.strength_loss_factor
            elif s1 < s2:
                factor1, factor2 = self.strength_loss_factor, self.strength_win_factor
            else:
                factor1 = factor2 = self.strength_draw_factor
            mult1 = 1.0 + self.strength_weight * rs1 * factor1
            mult2 = 1.0 + self.strength_weight * rs2 * factor2
        else:
            rs1 = rs2 = 0.0
            mult1 = mult2 = 1.0

        # Win bonus and loss discount (draws unaffected)
        bonus1 = self.win_bonus if s1 > s2 else 0
        bonus2 = self.win_bonus if s2 > s1 else 0
        disc1 = self.loss_discount if s1 < s2 else 1.0
        disc2 = self.loss_discount if s2 < s1 else 1.0

        credits: dict[str, dict] = {}
        self._credit_team(m.team1, s1, rs1, mult1, disc1, bonus1, was_completed, credits, scale)
        self._credit_team(m.team2, s2, rs2, mult2, disc2, bonus2, was_completed, credits, scale)
        self._match_credits[m.id] = credits

        self._update_wdl(m.team1, s1, s2)
        self._update_wdl(m.team2, s2, s1)

        if not was_completed:
            self._update_history(m.team1, m.team2, m.round_number or self.current_round)

    def clear_result(self, match_id: str) -> None:
        """Revert a latest-round match to unplayed, undoing credits and history.

        Raises ``MatchClearBlocked`` when the Mexicano phase is over or the
        match belongs to an earlier round.
        """
        if self._phase != MexPhase.MEXICANO or self._mexicano_ended:
            raise MatchClearBlocked("Results can only be cleared while Mexicano rounds are running")
        m = self._find_match_by_id(match_id)
        if not self.rounds or m not in self.rounds[-1]:
            raise MatchClearBlocked("Only matches of the latest round can be cleared")
        if m.status == MatchStatus.COMPLETED:
            credits = self._match_credits.pop(m.id, {})
            for pid, detail in credits.items():
                norm = self._normalize_credit(detail)
                self.scores[pid] -= norm["final"]
                self._raw_scores[pid] = self._raw_scores.get(pid, 0) - norm["raw"]
                self._matches_played[pid] -= 1
            if m.score is not None:
                self._update_wdl(m.team1, m.score[0], m.score[1], delta=-1)
                self._update_wdl(m.team2, m.score[1], m.score[0], delta=-1)
            self._revert_history(m.team1, m.team2, m.round_number or self.current_round)
        reset_match_result(m)
        self._est_cache = None
        self._pending_proposals.clear()

    def _revert_history(self, team1: list[Player], team2: list[Player], round_num: int | None = None) -> None:
        """Undo :meth:`_update_history` for a match of round *round_num* (default: current)."""
        pairing_mod.revert_history(team1, team2, self._partner_history, self._opponent_history)
        round_num = self.current_round if round_num is None else round_num

        def drop(table: dict, a: Player, b: Player) -> None:
            lst = table[a.id][b.id]
            if round_num in lst:
                lst.remove(round_num)

        for team in [team1, team2]:
            for i, p1 in enumerate(team):
                for p2 in team[i + 1 :]:
                    drop(self._partner_history_rounds, p1, p2)
                    drop(self._partner_history_rounds, p2, p1)
        for p1 in team1:
            for p2 in team2:
                drop(self._opponent_history_rounds, p1, p2)
                drop(self._opponent_history_rounds, p2, p1)

    def store_pending_score(self, match_id: str, score: tuple[int, int]) -> None:
        """Store a score on a match without applying credits (required-confirmation mode).

        The match transitions to IN_PROGRESS so standings remain unaffected.
        Call ``record_result`` once the score is confirmed to credit points.
        ``record_result`` treats IN_PROGRESS as "not yet completed", so no reversal
        is needed — it simply finalises the pending result.
        """
        m = self._find_match_by_id(match_id)
        self._check_points_sum(m, score)
        if m.status == MatchStatus.COMPLETED:
            raise RuntimeError("Match is already completed — use record_result to re-record")
        m.score = score
        m.status = MatchStatus.IN_PROGRESS

    def _credit_team(
        self,
        team: list[Player],
        raw_score: int,
        relative_strength: float,
        strength_mult: float,
        loss_disc: float,
        win_bonus: int,
        was_completed: bool,
        credits: dict[str, dict],
        scale: float = 1.0,
    ) -> None:
        """Apply score credits to a team and record breakdown.

        *scale* converts a score played to a non-default points target into
        tournament-total terms.  The scaled value is what feeds ``_raw_scores``
        and the credit ``raw`` field (so reversal stays exact); the score as
        played is kept in ``played`` when scaling applies.
        """
        scaled = raw_score * scale
        credited_raw = round(scaled)
        for p in team:
            c = round(scaled * strength_mult * loss_disc) + win_bonus
            self.scores[p.id] += c
            self._raw_scores[p.id] = self._raw_scores.get(p.id, 0) + credited_raw
            credits[p.id] = {
                "raw": credited_raw,
                "scale": round(scale, 4),
                "relative_strength": round(relative_strength, 4),
                "strength_mult": round(strength_mult, 4),
                "loss_disc": round(loss_disc, 4),
                "win_bonus": win_bonus,
                "final": c,
            }
            if scale != 1.0:
                credits[p.id]["played"] = raw_score
            if not was_completed:
                self._matches_played[p.id] += 1

    def _team_raw_avg(self, team: list[Player]) -> float:
        """Average raw points per match for the players in *team*."""
        raw = self._raw_scores
        avgs = []
        for p in team:
            played = self._matches_played.get(p.id, 0)
            avgs.append(raw.get(p.id, 0) / played if played > 0 else 0.0)
        return sum(avgs) / len(avgs) if avgs else 0.0

    def _relative_strength(self, own_team: list[Player], opponent_team: list[Player]) -> float:
        """Relative opponent strength: how much stronger opponents are vs own team.

        Returns ``max(0, (opp_avg - own_avg) / max_avg)``.

        - Top vs Top (similar averages): ~0 → no bonus.
        - Weak vs Strong (opponent much higher): positive → bonus for punching up.
        - Strong vs Weak (opponent much lower): 0 → no reward for easy match.

        Uses raw (unmultiplied) per-match averages to avoid circular dependency.
        Returns a value in ``[0.0, 1.0]``.
        """
        raw = self._raw_scores
        max_raw_avg = 0.0
        for pid in raw:
            played = self._matches_played.get(pid, 0)
            if played > 0:
                avg = raw[pid] / played
                if avg > max_raw_avg:
                    max_raw_avg = avg
        if max_raw_avg <= 0:
            return 0.0
        own_avg = self._team_raw_avg(own_team)
        opp_avg = self._team_raw_avg(opponent_team)
        return max(0.0, (opp_avg - own_avg) / max_raw_avg)

    def get_match_breakdown(self, match_id: str) -> dict | None:
        """Return detailed score breakdown for a completed match, or None."""
        credits = self._match_credits.get(match_id)
        if not credits:
            return None
        return {pid: self._normalize_credit(detail) for pid, detail in credits.items()}

    def all_match_breakdowns(self) -> dict[str, dict]:
        """Return breakdowns for all recorded matches."""
        return {
            mid: {pid: self._normalize_credit(detail) for pid, detail in credits.items()}
            for mid, credits in self._match_credits.items()
        }

    def _buchholz_score(self, player_id: str) -> float:
        """Buchholz score: sum of opponents' raw totals, weighted by encounters.

        For each opponent the player has faced, adds that opponent's raw total
        points once per encounter.  This rewards players who consistently
        face strong opposition.
        """
        total = 0.0
        raw = self._raw_scores
        for opp_id, count in self._opponent_history.get(player_id, {}).items():
            if count > 0:
                total += raw.get(opp_id, 0) * count
        return total

    def _rebuild_raw_scores(self) -> dict[str, int]:
        """Reconstruct ``_raw_scores`` from match credit history.

        Used for backward compatibility when unpickling tournaments that
        were created before raw-score tracking was added.
        """
        raw: dict[str, int] = {pid: 0 for pid in self.scores}
        for credits in self._match_credits.values():
            for pid, detail in credits.items():
                norm = self._normalize_credit(detail)
                raw[pid] = raw.get(pid, 0) + norm["raw"]
        return raw

    def _update_history(self, team1: list[Player], team2: list[Player], round_num: int | None = None) -> None:
        """Record a played match in partner/opponent history, tagged with its round."""
        pairing_mod.update_history(team1, team2, self._partner_history, self._opponent_history)
        round_num = self.current_round if round_num is None else round_num
        for team in [team1, team2]:
            for i, p1 in enumerate(team):
                for p2 in team[i + 1 :]:
                    self._partner_history_rounds[p1.id][p2.id].append(round_num)
                    self._partner_history_rounds[p2.id][p1.id].append(round_num)
        for p1 in team1:
            for p2 in team2:
                self._opponent_history_rounds[p1.id][p2.id].append(round_num)
                self._opponent_history_rounds[p2.id][p1.id].append(round_num)
