---
paths:
  - "backend/tournaments/**"
  - "backend/models.py"
  - "backend/viz/**"
---

# Tournament engine (`backend/tournaments/`, `backend/models.py`)

Pure logic. No FastAPI or HTTP code here. Routes in `backend/api/routes_*.py` call into
these modules.

- `models.py`: core dataclasses/enums that every tournament type shares (`Player`, `Match`,
  `Court`, `Sport`, `TournamentType`, phase enums, etc.).
- `group_stage.py`: round-robin groups. `playoff.py` / `playoff_tournament.py`: single
  and double elimination brackets. `group_playoff.py`: runs groups, then play-offs.
- `playoff_start.py`: starting and seeding play-offs, shared by every format. `plan_playoffs()` (GP; Mexicano via `rounds_playoffs.py`)
  builds a `PlayoffPlan` without touching the tournament (preview); the start applies that plan. `SeedingMixin`
  (also on `PlayoffTournament`) has `reseed_playoffs()`, which rebuilds the bracket in another order while
  `seeding_lock_reason()` is `None` (no play-off score or forfeit yet); match ids change on purpose. The routes
  are in `backend/api/routes_playoff_start.py`.
- `pozo/`: the Pozo ladder. `ladder.py` is pure rules on ids; the class holds matches and settings.
  Partners, movement, rest counts and places are derived from `rounds` and `rests`: do not store them.
  A draw is repeatable (`Random(f"{seed}:{round}")`), so keep new randomness out of it. `redraw_due()` is
  derived too: it draws the latest round again for the entries and courts it had and compares the seats.
- A new tournament type fails silently in places that switch on the type: `_apply_score_to_tournament` /
  `_clear_in_tournament`, `_extract_completed_matches` (a rebuild drops its ratings), `round_key`,
  `routes_workspace`, `prefixOf` in the frontend, the export. Search for `POZO` to find them all.
- `rounds_playoffs.py`: `RoundsPlayoffMixin`, the play-off half of a format played in rounds (Mexicano,
  League and Pozo). `plan_playoffs()` refuses a finished event; the older `start_playoffs()` does not. plan and start, results, forfeits, withdrawals, winners. Its docstring lists what the host class
  supplies. Keep format-specific data behind those hooks. The older one-step `start_playoffs()` stays in
  `mexicano/__init__.py`.
- `mexicano/`: `grouping.py` (pairing, skill gap, repeat avoidance), `scoring.py` (win
  bonus, strength weighting, loss discount), `sit_outs.py`. The README explains the
  tuning knobs.
- `mexicano/league.py`: `MexicanoLeague(MexicanoTournament)`, the League mode (README and
  UI: "Dynamic League"). It stays `type="mex"`; test the mode with `isinstance`. Rules:
  - It overrides base hooks, so keep them in sync: `_round_pool()` (available, unflagged
    players; the pairing/leave-out pool), `_register_sit_outs()`, `add_player()`.
  - Partner/opponent history is tagged with `match.round_number`, not the current round
    (`_update_history`/`_revert_history` take a round), because postponed matches are
    scored rounds later.
  - Standings, credits and repeat history are derived by `_recompute()` after every
    score/clear/close/regenerate. Never update them incrementally.
  - `team_mode` pairing (1v1, fixed pairs) is one matching per round in
    `mexicano/league_pairing.py` (`RoundMatcher`, pure, ids only), not the group
    optimizer. Strict cost order: rematch, back-to-back, meetings, last round, skill gap,
    closeness; plus a lookahead. `LeagueConfig.pairing_closeness` > 0 replaces that order with one
    price per pair (`_blended_cost`, whole numbers so that ties stay ties) and turns the lookahead
    off; proposals are then ranked by `RoundMatcher.price`, not the session weights. It enters through `_form_team_groups()` (draft,
    regenerate) and `_collect_proposals()` (proposals). Never add a pairing path around it.
  - Individual 2v2 keeps `grouping.py`; `_schemes_for()` and `_break_exact_repeats()` stop
    exact repeats (`_met_matches`, derived in `_rebuild_history()`).
  - Walkovers: the loser always gets the loss; the winner's totals skip it unless
    `LeagueConfig.walkover_win_counts`. They never count in pairing strength: `_estimated_scores()` and
    `_balance_scores()` use the `rated_*` fields of `LeagueStats`, as per-match averages.
  - Pickle compatibility: new attributes get defaults in `MexicanoLeague.__getattr__`;
    new `LeagueConfig` fields need a default (its `__setstate__` fills them); new `Match`
    fields need a `state.setdefault` in `Match.__setstate__` (as `postponed`).
- `tiebreak.py`: orders group and Dynamic League rows that are level (matches between them, then the
  overall criteria; pure, `Fraction` per-match values). Session Mexicano must not use it. `tie_rule` is
  `head_to_head`, or `difference` for events pickled past their group/round stage (set once in
  `__setstate__`). The cross-group list (`recommend_playoff_participants()`) merges the group tables; use it
  instead of sorting group rows again.
- `pairing.py`: shared 2v2 pairing + partner/opponent history utilities.
- `set_format.py`: set-score arithmetic, including the third-set decider (full set or
  match tie-break to 10).
- `live_courts.py`: live court queue. `assign_courts` makes the first plan, and
  `refill_courts` plans again after every change (a result, a cleared result, a
  withdrawal, new matches, a court edit).
- `court_preferences.py`: preferred (not reserved) courts per group or per Espejo bracket
  side.
- `withdrawal.py`: withdraws a participant (route: `api/routes_withdrawals.py`).
- `player_secrets.py`: passphrase/QR generation for player self-scoring.
- `elo.py`: the margin-aware ELO formula (see `ratings-elo.md`).
- `errors.py`: shared engine exceptions.
- `backend/viz/bracket_schema.py`: draws bracket diagrams with networkx/matplotlib.
