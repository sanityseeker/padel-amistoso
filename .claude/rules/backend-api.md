---
paths:
  - "backend/api/**"
  - "backend/auth/**"
  - "backend/config.py"
---

# Backend API layer (`backend/api/`, `backend/auth/`)

## Core

- `__init__.py` builds the `app`, wires the middleware and serves the React shell and the
  PWA files. Serving details are in `spa-serving-pwa.md`.
- `state.py`: in-memory tournament state. It is the source of truth while the app runs. It
  has a version counter for SSE/polling clients and persists to SQLite on every mutation.
- `db.py`: SQLite connection and schema (`get_db()`, `init_db()`). `schemas.py`: pydantic
  request/response models. `helpers.py`: shared route helpers.
- `sse.py`: live update stream (one shell connection per client).

## Routes, one file per feature

- Tournaments: `routes_gp.py` (Group+Playoff), `routes_mex.py` (Mexicano),
  `routes_playoff.py`, `routes_crud.py` (list/delete tournaments, TV settings),
  `routes_workspace.py` (`GET /api/tournaments/{tid}/workspace`: the organizer workspace
  in one call, built from the existing GET handlers), `routes_schema.py` (bracket
  preview), `routes_share.py` (HTML/PDF export).
- Scoring and players: `routes_score_actions.py` (score submit/confirm/dispute),
  `routes_withdrawals.py` (the engine is `tournaments/withdrawal.py`),
  `routes_player_auth.py` (passphrase/QR login), `routes_player_space.py` (Player Hub),
  `routes_player_cards.py` (player cards in club/community scope, signed-in only),
  `routes_admin_players.py`.
- Organization: `routes_clubs.py`, `routes_communities.py`, `routes_seasons.py`. The
  README section "Communities and clubs" explains the hierarchy.
- Other: `routes_registration.py` (lobbies), `routes_payments.py` + `payments_store.py`
  (fees, payment status, player self-report; the platform never moves money),
  `routes_announcements.py` (organizer posts, optional push), `routes_push.py`.

## Supporting modules

- `player_merge.py`: shared functions that merge player profiles. The admin players routes
  and the club routes both use them.
- `player_secret_store.py`: storage for player passphrase/QR secrets. Generation is in
  `tournaments/player_secrets.py`.
- `player_delivery.py`: sends organizer messages to players by push, email or both, as
  set by the tournament's `delivery` setting. `push.py` and `push_events.py` are web push.
- `demo_cleanup.py`: a background task that deletes demo accounts and their data after
  `AMISTOSO_DEMO_TTL_DAYS` (demo instance only).
- `backup.py`: periodic SQLite backups, started and stopped in the app lifespan.
- `rate_limit.py`, `leaderboard_cache.py`.
- Rating modules (`elo_*`, `club_elo`, `community_elo*`, `rating_scope`, `player_card`,
  `tournament_card`) are described in `ratings-elo.md`.

## Auth (`backend/auth/`)

- JWT (`pyjwt`, HS256) + bcrypt organizer accounts. `deps.py` has the `get_current_user`
  dependency. `store.py` stores users in the same SQLite DB.
- This system is separate from player passphrase auth. Players exchange entry tokens at
  `/{tid}/player-auth` before they submit a score.

## Config

- `config.py` parses env vars (SMTP, data dir, JWT secret and others). The README has the
  env var tables. Email uses the Resend API first and SMTP as the backup.
