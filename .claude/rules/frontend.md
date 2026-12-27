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
  `MutationError`, `InfoHeading`). Look here before you build a new component.
- Keep descriptions on screen short. Put longer explanations behind the info button of `InfoHeading`.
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

## Player Hub pages

- Hub: active tournaments, sign-ups, past tournaments, rating. Stats (route `/player/ratings`): trend, career
  statistics, `ClubStats`, leaderboard, results. Do not put statistics back on the Hub.
- `ScopePicker` (a row of pills, plus a sheet with the full list when they do not fit) narrows every list. Each pill counts its active tournaments and
  unpaid fees from `liveEntries`, so the player sees what the picked one hides.
  The server leaves out a community whose events all belong to the player's listed clubs
  (`_get_player_communities`), and the open community unless the player finished a tournament
  there without a club or has an event in progress there. With nothing picked, the Hub opens on a place with a live tournament.
- A closed sign-up stays in the Hub until it is archived or the player is placed in a tournament
  (also when the organizer added them by hand).
- The login step offers "Continue as {name}" from the entry saved at sign-up (`player/entryTokens.ts`);
  see `public-pages.md`.
- The nav dots are worked out in `PlayerLayout` and shared with the phone tab bar through `player/dots.ts`.
- `HubPushToggle` (all events) is for the Hub, `PushToggle` (one tournament) for the TV page.
- A browser has ONE push subscription for the whole site, also used by the organizer alerts
  (`features/organization/organizerPush.ts`). Use `src/pwa/push.ts`: each user keeps a
  `padel-push-*` key, and the subscription ends only when no key is left.

## First steps (onboarding lists)

- `ui/StepList` draws them: sign-up result (`register`), Hub (`player/components/FirstSteps`, only before
  the first played match), empty admin home (`hub/OrganizerFirstSteps`) and the workspace (until the
  organizer has a finished event). Progress comes from real state; only "hide" is stored (`firstSteps.ts`,
  keys `amistoso-first-steps:*`). The guide page restores hidden lists.
- A step's action button must not contain the name of a workspace button (`Next round`, `Continue`):
  both are on the screen at once.

## Find your setup (Mexicano)

- `features/mexicano/FindSetup` (button, apply and Undo) lazy-loads `SetupSheet`; the situations and their
  values are in `situations.ts`. It only writes into the caller's form, after the review step. The example
  comes from `POST /api/explain/mexicano`. A dialog that holds the button must honour `DialogEscapeLock`,
  or Esc closes both.

- `SetupButton` (button, sheet, Undo) is shared. A league uses
  `LeagueSetup` / `LeagueSetupSheet` (`leagueSituations.ts`); its example size never writes to the form.
  Singles and fixed pairs get the balance card, rotating partners the skill gap and teammate repeat cards.
  Cards are named after the settings they change; the description says the effect in play. No text may promise
  that the example numbers move in one direction.
- `features/info/EloCalculator` calls the anonymous `/api/explain/elo` with a plain `fetch`
  (`eloExample.ts`), never `api()` or `playerApi()`.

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
- Standings (`StandingsTable`) show columns by table width. At phone width a league keeps #, Player, the
  deciding column (Pts, or Pts/M when match counts differ), SD and GD; the other points column joins from
  380 px. A session Mexicano keeps Pts (plus Avg when it decides the rank); a set-scored group keeps W–L, SD
  and GD, a points group W–L and PD. The other values open in the row details. Under a group or league table,
  `TieBreakInfo` explains the order (`status.tie_rule`); never re-sort the server order.
- Player League calls ("I can't play", my-availability) go through `leaguePlayerApi` in
  `player/api.ts` with the tournament player token, never the admin token.

## Score outbox (`features/outbox`)

- First entries and organizer edits through the `record*` endpoints are stored in localStorage
  (`amistoso-score-outbox:<role>:<tid>:<matchId>`, never a token) before the request and sent later.
  Corrections, accept, escalate, resolve, clear, Undo, format changes and rounds are not queued: they
  use `networkMode: 'always'` and fail with `NetworkError` (`network.ts`).
- `OutboxHost` picks the role by path: `/admin` organizer (`adminSend.ts`, the only file that may use
  `api()`), `/player` and `/tv/` player (`playerSend.ts`, tournament tokens only). Other pages send nothing.
- The banner leaves out an item while its `UnsentScore` notice has a layout box (`markShown`).
  Its "Open event" link passes the match (`reveal.ts`); a page that can hide a match opens it there.
- A failed refetch must not replace a loaded page, and only a 401/403 from `/auth/me` drops the organizer
  login.

## Pozo (`features/pozo`, `features/roundtimer`)

- A tennis Pozo asks Singles or Doubles first. Doubles uses the padel rules (`entryRules`), not the
  tennis Mexicano flip. Singles is `team_mode` without `team_roster`: never read `team_mode` alone as
  fixed teams.
- The organizer's timer panel is one row on a phone in every state and language: the courts must stay
  on the first screen. There Reset is an icon (its `aria-label` carries the word, also the
  "Confirm: reset" step) and "Time is up" is small text. `e2e/pozo.spec.ts` checks the height.
- A Pozo story is a second organizer story (`MORE_STORIES` in `features/guide/guide.ts`, `?story=`).
  `guide-shots/z-pozo.spec.ts` sorts last so its event is in no other picture, and runs alone with
  `playwright test -c playwright.guide.config.ts z-pozo`.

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
