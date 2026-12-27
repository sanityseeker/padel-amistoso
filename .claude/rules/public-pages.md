---
paths:
  - "frontend/admin-app/src/features/tv/**"
  - "frontend/admin-app/src/features/register/**"
  - "frontend/admin-app/src/features/club/**"
  - "frontend/admin-app/src/shell/NotFound.tsx"
  - "frontend/admin-app/e2e/tv.spec.ts"
  - "frontend/admin-app/e2e/register.spec.ts"
  - "frontend/admin-app/e2e/club.spec.ts"
  - "frontend/admin-app/e2e/notfound.spec.ts"
  - "tests/test_public_spa_routes.py"
---

# Public (anonymous) React pages

- `src/features/tv`: the spectator screen (`/tv/:slug`). `src/features/register`: sign-up
  (`/register/:slug`). `src/features/club`: club landing (`{club}.{domain}/` and
  `/club/:slug`). `shell/NotFound.tsx`: the 404 page.
- All of them are anonymous. They use `publicApi`, or `playerApi` with an explicit token,
  and never read `padel-auth-token`.
- `backend/api/__init__.py` serves each one through `_spa_response`: `/tv/{rest:path}`,
  `/register/{rest:path}`, `/club/{rest:path}`. The `subdomain_router` middleware serves the
  shell with `<meta name="amistoso-club" content="slug">` for a known club.
  `_serve_404_page` serves the shell with status 404 and `<meta name="amistoso-home">`.
- The shell of `/register`, `/tv` and club pages may carry link-preview tags only
  (`backend/api/link_preview.py`): event or club name, date, place, club, club logo and the club's public
  description. Never players, tokens,
  codes or descriptions of the sign-up form. Unlisted lobbies and private tournaments add `noindex`.
  All values go through its one escaping tag builder.
- Sign-up page: it shows the visitor's own entry again on load, in this order: the e-mailed
  `?token=` link, the Hub profile, then the entry tokens saved at sign-up (`player-login`, latest first;
  a 401 drops that token and tries the next, any other error stops; withdrawal drops only the shown one
  and shows the next). A closed registration shows the
  entry too ("Sign-ups are closed.", no edit or withdraw). A started one that is closed does not look
  up the Hub or saved entry, because showing an entry there redirects to the last tournament.
  "Sign up another player" (open lobbies) gives an empty form with no Hub prefill or link;
  "Back to my sign-up" returns to the entry it replaced.
  "Sign up as {name}" (prefilled and linked) shows too when `my-entry` answered 404 for the signed-in
  profile and the shown entry has another name. A failed lookup offers nothing: the server does not stop
  a profile from registering twice under two names.
- With `partner_signup` on, `PartnerCard` shows the visitor's own partner choice and requests
  (`/player-partner/*`, entry token). The public payload says who has a partner
  (`registrants[].paired`, which the partner fields leave out of their suggestions), never with whom.
- Saved entry tokens live in `src/player/entryTokens.ts` (`reg_token_<lobbyId>`: token, player and
  event name, time; the latest on top, up to nine earlier ones in `earlier`; older values are still read).
  Never store the passphrase there. The Hub login offers "Continue as {name}" from the latest one.
- TV page:
  - It names its tournament to the one shell SSE connection with
    `shell/followTournament.ts`. It never opens its own stream.
  - Text uses the `--fs-tv-*` tokens and `size="tv"` (`theme/tokens.ts`).
  - The TV route hides the app header and keeps the Ko-fi + GitHub footer.
  - Players' own-score actions reuse `features/player/MatchActions` and `ScoreSheet` with
    the tournament token (`useTvPlayer`, stored under the older `padel-player-<tid>` key).
  - Display settings are stored in the tournament's `tv_settings` JSON (`TvSettings` /
    `TvSettingsRequest` in `backend/api/schemas.py`). The organizer controls are in
    `admin/settings/ScoringSection.tsx`.
- A Pozo TV shows the ladder (`features/pozo/TvLadder`) and the round countdown. Sound needs a tap after
  every reload (`features/roundtimer/sound.ts`); only the wish to hear it is stored.
- Tests: `e2e/tv|register|club|notfound.spec.ts`, `tests/test_public_spa_routes.py`.
