---
paths:
  - "frontend/admin-app/**"
---

# React SPA (`frontend/admin-app/`)

React + TypeScript + Vite + Mantine. Run `npm ci` and then `npm run dev` (port 5173,
proxies the API to 8000) or `npm run build` (makes `dist/`). Serving, routes and the
service worker are in `spa-serving-pwa.md`. The anonymous TV, sign-up and club pages are
in `public-pages.md`.

## `src/` layout

- `app/`: providers (query client, Mantine, theme sync, notifications). `router.tsx`:
  route tree (`createBrowserRouter`, lazy pages).
- `theme/`: the whole design system.
  - `palette.ts` / `tokens.ts` / `resolver.ts`: color ramps and the `--app-*` /
    `--color-*` variables, light and dark.
  - `theme.ts` + `components.ts`: Mantine component defaults and variants, styled by
    `components.module.css` (`Paper variant="row"`, `Text variant="eyebrow" | "score"`,
    scrolling `Tabs.List`).
  - `sport.ts` + `sport.css`: the padel-blue / tennis-green accent. Put `data-sport` on a
    row or page with `sportProps()` and read `var(--sport-accent)`. Never pick the colors
    by hand. `color="live"` is a separate live signal.
  - Fonts: Onest (body), Geologica (headings), JetBrains Mono (codes). All have Cyrillic.
  - Use `court` for primary UI, `tennis` for that sport, and the semantic
    success/warning/danger colors. Do not add hex colors for one screen.
- `ui/`: reusable presentational components (`PageHeader`, `Section`, `EmptyState`,
  `EventRow`, `StatusBadge`, `StatTile`, `ResponsiveSheet`/`BottomDrawer`,
  `ConfirmAction`, `CopyField`, `QrSheet`, `ScoreDigits`, `ScoreStepper`,
  `MutationError`). Look here before you build a new component.
- `shell/`: the chrome. `AppLayout` (Mantine `AppShell`), `TopBar`, `PagesNav`, bottom nav,
  menu sheet, `SupportFooter` (Ko-fi + GitHub, on every page, keep it), `DisplayMenu`,
  `hashMigration.ts` (maps old `/admin#/...` links at boot and never touches
  `/player#token=...`).
- `features/`: one folder per area. `hub` (admin home), `create` (tournament form: team
  builder, group draw, play-off options, convert from lobby), `mexicano` (shared scoring
  options), `tournaments` (workspace, match cards, standings, bracket, scoring), `lobbies`,
  `organization` (clubs, club events and pins, communities, users), `players` (admin
  profiles), `player` (Player Hub), `events` (public directory), `switcher` (dock,
  palette, open items), `info` (guide and schema generator), `payments`, `playercard`,
  `public` (shared public pieces, for example the safe `Markdown` renderer: use it for
  user-written Markdown and never inject raw HTML), `tv`, `register`, `club`.
- `admin/`: tournament settings drawer, player codes, play-offs and account pages.
  `player/`: the Hub session and API. `events/`: the anonymous events API.

## CSS budget

Styling is the theme plus CSS modules next to the components. The only global CSS is
`src/app.css` and the player-codes print sheet (`admin/tournament/tournament.css`), at
most 80 lines together. No `.mantine-*` selectors outside `src/theme/`.
`tests/test_react_frontend_guards.py` enforces both rules.

## i18n

- `i18n.ts` + `locales/es.json` and `locales/ru.json`. The English text is the key. Every
  new `t('...')` string (and every `success:` or thrown message) needs a Spanish and a
  Russian entry. `scripts/check_react_i18n.py` and `scripts/check_ru_style.py` check this.
- Never translate API enum values, IDs, routes or names that users entered.
- Language, theme and interface size are in `shell/DisplayMenu.tsx` (`amistoso-lang`,
  `amistoso-theme`, `amistoso-ui-scale`).

## Sessions and API clients

- `auth.tsx` (admin session, `padel-auth-*` keys, demo start) and `player/session.tsx` (Hub
  session, `padel-player-profile*` keys) are separate. Query keys are `['admin', ...]`,
  `['player', ...]`, `['public', ...]`.
- `playerApi` must never read `padel-auth-token` (guarded by
  `tests/test_react_frontend_guards.py`). Players exchange entry tokens at
  `/{tid}/player-auth` before they submit a score. Never send an admin JWT with a player
  action.
- The public event directory (`features/events`, `/api/public-events`) is anonymous and
  must not attach tokens. Private tournaments and unlisted/closed registrations must not
  appear there.
