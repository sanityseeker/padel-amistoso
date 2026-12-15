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
  `guide` (player and organizer runbooks: `stories.json` (a first event, stage by stage) and `guide.json` (single tasks) are the only text sources, `[[label]]`
  names a control; both open in the slide deck `GuideDeck.tsx`; screenshots and ring positions come from `npm run guide:shots`), `public` (shared public pieces, for example the safe `Markdown` renderer: use it for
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

## Dynamic League (Mexicano League in the code)

- In the UI it is a format of its own, never a kind of Mexicano: tile `?type=league` in
  `create/NewTournamentPage.tsx` (form: `kind="mexicano" league`). The API `type` stays `mexicano`, and every
  event payload has a `league` flag next to it. Name formats with `formatType(type, league)` and the
  rounds stage with `roundsTitle(league)` (`api.ts`); do not write "Mexicano" for a league.
- `PairingBalance` (new opponents against similar level) shows only for singles and fixed pairs (`team_mode`).
- Scoring ctx `'mex-league'` (`admin/tournament/scoring.ts`): sets only, endpoint
  `mex/record-tennis`. Code that tests `ctx === 'mex'` (points target) skips leagues on
  purpose. A pending league match must take the league decider: wrap settings with
  `league/model.ts withLeagueDecider`. Helpers (round status, window text, error
  translation, `leagueScoreLock` for draft rounds) are in `features/tournaments/league/`.
- League matches are best of 1 or 3 (`MatchShape.bestOf: 1 | 3`); score entry always has three set rows.
- Standings (`StandingsTable`) show columns by table width. At phone width a league keeps #, Player, Pts
  and Pts/M; a session Mexicano keeps Pts (plus Avg when it decides the rank); a group keeps the
  difference. The other values open in the row details.
- Player League calls ("I can't play", my-availability) go through `leaguePlayerApi` in
  `player/api.ts` with the tournament player token, never the admin token.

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
