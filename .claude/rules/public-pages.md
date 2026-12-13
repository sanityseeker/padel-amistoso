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
- Tests: `e2e/tv|register|club|notfound.spec.ts`, `tests/test_public_spa_routes.py`.
