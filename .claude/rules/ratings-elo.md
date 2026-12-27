---
paths:
  - "backend/tournaments/elo.py"
  - "backend/api/elo_*.py"
  - "backend/api/club_elo.py"
  - "backend/api/community_elo*.py"
  - "backend/api/rating_scope.py"
  - "backend/api/leaderboard_cache.py"
  - "backend/api/player_card.py"
  - "backend/api/tournament_card.py"
  - "backend/api/routes_player_cards.py"
  - "tests/test_*elo*.py"
---

# Ratings / ELO

- `tournaments/elo.py`: the margin-aware ELO engine. The README section "ELO Rating
  System" has the formula.
- `api/elo_integration.py` / `elo_store.py`: connect the engine to match completion and
  store the rating history in `player_elo_log`.
- `api/elo_recalc.py`: recalculates ratings after a participation's profile link
  changes. Code calls `mark_elo_dirty`. The HTTP middleware runs the recalculation before
  the response is sent.
- `api/club_elo.py`: each club has its own rating chain, stored per player on
  `player_elo_log` (`club_identity`, `club_elo_*`, `club_matches_after`). Tier and manual
  club ratings are seeds. It never changes community or global ratings. A new score is
  rated by itself from the players' latest club rows. Changes that rewrite history (score
  corrections, link changes, club moves or deletes) replay the whole club.
- `api/community_elo.py`: one chain per community and sport. It holds every rated match of
  the community's tournaments in the order the matches were played, so concurrent events
  share one chain. `community_elo_summary.py` adds up the club-chain gains and losses
  inside a community.
- `api/rating_scope.py`: the single definition of which matches count for each rating
  view (club, community, global, season leaderboards, Hub header/history, club
  mini-card, admin players list). Build new rating views on `scoped_log_cte`. Do not copy
  the scope rules.
- `api/player_card.py`: a profile's record in one scope. It agrees with the leaderboard of
  the same scope. `tournament_card.py`: the public card for one tournament.
  `routes_player_cards.py`: wider-scope cards for signed-in viewers.
- `api/leaderboard_cache.py`: leaderboard caching.

League (Mexicano League): matches are sets, so they get the full sets weight (no
points-length factor). Walkovers (`match.walkover`, also from closing a round) are never
rated; `_elo_after_score` skips them. A postponed match is rated when its score is
entered, at its `scored_at`; if a player already has a later rated row, the community is
replayed (`rate_new_match` returns False).

Pozo: a ladder match (`tournament.is_ladder_match`) weighs `0.6 * min(1, points played /
32)`, one game = 6 points, whatever `sets` says; its play-offs keep the format weights. The
win/loss floor is `min_delta` (default 1.0); only ladder matches lower it to their weight. Keep the
default for every other format: a replay would change existing ratings.

Rules: a club/community/sport limit on a leaderboard must also filter each participant's
match history and stats. Live-derive club numbers from `player_elo_log`. Do not read
stale snapshot tables.
