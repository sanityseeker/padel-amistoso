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
- `routes_round_timer.py`: the countdown of a Pozo round; only a Pozo in its rounds has one.
  `tournaments.round_timer` is written only there, never by the `save_tournament` upsert; a change calls
  `bump_tournament_version` and `notify_tournament` (or `save_tournament`). Answers carry seconds left,
  never a time of day. `routes_pozo` calls `reset_timer` when a round is drawn, undone or ended. With a
  timer the first START (not the first draw) sets the engine's `started_at`; so does switching it off.
- `routes_pozo.py`: a new Pozo sends `match_ready` by push only (`apply_pozo_defaults`); every other way
  to make one (lobby conversion, repeat) must call it and `build_pozo_engine` too.
- Every score endpoint (`record*`) opens with `helpers._begin_score` (replay by `submission_id`, then
  permission, then the `expected` match state) inside the tournament lock, and passes `submission_id`
  to the history stamp. Return its dict at once: no engine call, rating or notification may run first.
- Mexicano League routes are in `routes_mex.py` (`/mex/rounds/...`, `/mex/matches/{mid}/postpone`;
  README table). `helpers.is_league(t)` detects the mode. Event lists send
  `league` next to `type` (`is_league_tournament(tid)` when only the id is known); a new list must too. A draft round is visible only
  to editors: every player/public path must filter with `_visible_match(m, t)` /
  `player_visible_matches` (status, matches, Hub, TV, opponents, emails), and non-editors
  get `current_round = n-1` while round n is a draft. `POST /mex/rounds/{n}/unavailable`
  accepts only a player token (an organizer JWT gets 403); organizers use `/flags`. It
  emails the organizers via `league_alerts.py`. A new rate limiter must be reset in
  `tests/conftest.py::_clean_state`.
- `routes_explain.py`: stateless examples, none reads or writes state or the DB.
  `POST /api/explain/mexicano` (`tournaments/mexicano/example.py`); `/league` and
  `/league/participation` (`league_example.py`, average of 3 or 5 seeded leagues, up to some
  seconds of CPU: one computation at a time, at most 4 requests wait, then 429); `/elo`
  (`tournaments/elo_example.py`) is anonymous: keep it pure arithmetic with no IDs.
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
- `player_history` keeps `playoff_stage` / `playoff_stage_rank`, the fallback once a tournament has no
  live data. Every writer of a row from `extract_history_stats` sets them; deleting a tournament fills
  them on older rows first (`store_playoff_results`). In the Hub a closed lobby counts as placed by
  `player_id` or by any row of the same `profile_id` in its tournaments.
- `player_delivery.py`: picks the channel of each notification type from the tournament's
  `methods` (`NotificationMethods` in `schemas.py`): organizer messages with `PlayerDelivery`,
  automatic alerts with `alert_channels` (sent by `push_events._send_alert`). To add a type,
  add it to the schema, the `Request` model, the `Literal` and `NotificationMethods.tsx`.
  Login codes are always email.
  A player subscribes per tournament (TV page, `push_subscriptions`) or once for the whole Hub profile
  (`profile_push_subscriptions`, `/api/player-profile/push/*`); the senders in `push.py` merge both.
  `_send_alert` takes a localized text per player (`body_in`) and links Hub players to the Hub event page.
- Event date and place: `event_time.py` (pure). `starts_at` / `ends_at` are stored as UTC text
  `YYYY-MM-DDTHH:MM:SSZ` next to the event's IANA `timezone` and `location`, on both `registrations`
  and `tournaments`; every date is shown in the event's zone. Requests without an offset are wall
  clock in that zone; `PATCH` keeps an absent field and clears a `null` one. `calendar_file.py` builds
  the `.ics`, `routes_repeat.py` repeats an event, `link_preview.py` writes the shell's preview tags.
- A lobby's `max_players` is enforced inside the INSERT (`insert_registrant(enforce_limit=True)`);
  an organizer may add past it.
- Partner sign-up (`registrations.partner_signup`): each registrant row holds its own choice
  (`partner_id`, `partner_name`, `partner_status`); a pair is two confirmed rows that point at each
  other, and reading treats a broken link as `left`. `partner_store.py` has the rules (functions take
  an open `conn`; run them under the lobby lock), `partner_notices.py` the rate-limited push/email,
  `routes_partners.py` the routes (entry token only). Call `partner_store.release_player` before every
  registrant `DELETE`. `partner_name` is the only column that holds another person's name.
- `event_reminders.py`: hourly task, one reminder per event, player and start time
  (`event_reminders_sent`); a moved event is reminded again.
- `payment_reminders.py`: hourly task, one automatic reminder per fee and due date (`payment_auto_reminders`),
  switched by `PaymentSettings.auto_remind`.
- `push.py` and `push_events.py` are web push. `conftest.py` stubs
  `_do_send_push`, so only `TestRealSender` in `test_push.py` covers a real send.
- `demo_cleanup.py`: a background task that deletes demo accounts and their data after
  `AMISTOSO_DEMO_TTL_DAYS` (demo instance only).
- `backup.py`: periodic SQLite backups, started and stopped in the app lifespan.
- `rate_limit.py`, `leaderboard_cache.py`.
- `organizer_alerts.py` (+ `routes_organizer_alerts.py`): push alerts to the owner and co-editors.
  Call a `notify_*` function at the end of a success path; it never raises. Sign-ups, cancellations
  and payments are bundled in memory (`_bundles`, reset in `conftest.py`).
- `profile_erasure.py`: a player deletes their own profile. The person becomes a tombstone ghost
  (`player_profiles.deleted_at`, name `Anon XXXX`). Two rules: a new query that lists or finds ghosts
  or profiles must exclude `deleted_at IS NOT NULL`; a new place that stores a player's name, email or
  code must be handled in `profile_erasure` (`tests/test_profile_erasure.py` scans for traces).
  A profile token works only while its profile exists (`auth/deps.py`).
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
