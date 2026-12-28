import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { adminHeaders, chooseLanguage, expectFooter, patchTvSettings } from './helpers';

// What players and spectators see of a Pozo: the TV screen, the Hub card, the event page.

const PHONE = { width: 390, height: 844 };
const HD = { width: 1920, height: 1080 };
const stamp = () => `${Date.now()}-${Math.floor(Math.random() * 1000)}`;
const SHOTS = process.env.POZO_SHOTS;
const shot = async (page: Page, name: string, fullPage = false) => {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage });
};

const FIRST = ['Ana', 'Beto', 'Carla', 'Diego', 'Elena', 'Fabio', 'Gala', 'Hugo', 'Ines', 'Jon'];
const people = (n: number) =>
  Array.from({ length: n }, (_, i) =>
    i < 10 ? FIRST[i]! : `${FIRST[i % 10]} ${'BCDE'[Math.floor(i / 10) - 1]}.`,
  );

interface Match {
  id: string;
  position: number;
  court: string;
  round_number: number;
  team1: string[];
  team2: string[];
  team1_ids: string[];
  team2_ids: string[];
  status: string;
}
interface Secret {
  name: string;
  passphrase: string;
}

async function createPozo(
  request: APIRequestContext,
  label: string,
  players: number,
  courts: number,
  extra: object = {},
) {
  const headers = await adminHeaders(request);
  const name = `${label} ${stamp()}`;
  const created = await request.post('/api/tournaments/pozo', {
    headers,
    data: {
      name,
      player_names: people(players),
      court_names: Array.from({ length: courts }, (_, i) => `Court ${i + 1}`),
      num_rounds: 4,
      ...extra,
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  return { id: (await created.json()).id as string, name };
}

const status = async (request: APIRequestContext, id: string) =>
  (await request.get(`/api/tournaments/${id}/pozo/status`)).json();
const current = async (request: APIRequestContext, id: string) =>
  (await (await request.get(`/api/tournaments/${id}/pozo/matches`)).json())
    .current_matches as Match[];
async function post(request: APIRequestContext, id: string, path: string, data: object = {}) {
  const r = await request.post(`/api/tournaments/${id}/${path}`, {
    headers: await adminHeaders(request),
    data,
  });
  expect(r.ok(), `${path}: ${await r.text()}`).toBeTruthy();
}
const draw = async (request: APIRequestContext, id: string) =>
  post(request, id, 'pozo/next-round', {
    expected_round: (await status(request, id)).current_round,
  });
const record = (request: APIRequestContext, id: string, m: Match, score1: number, score2: number) =>
  post(request, id, 'pozo/record', { match_id: m.id, score1, score2 });
/** Every open match of the round; `winner` wins theirs. */
async function scoreOpen(request: APIRequestContext, id: string, winner?: string) {
  for (const m of await current(request, id))
    if (m.status !== 'completed') {
      const second = !!winner && m.team2_ids.includes(winner);
      await record(request, id, m, second ? 2 : 4, second ? 4 : 2);
    }
}

const secretsOf = async (request: APIRequestContext, id: string) =>
  (
    await (
      await request.get(`/api/tournaments/${id}/player-secrets`, {
        headers: await adminHeaders(request),
      })
    ).json()
  ).players as Record<string, Secret>;

async function profileFor(request: APIRequestContext, id: string, playerId: string) {
  const secret = (await secretsOf(request, id))[playerId]!;
  const created = await request.post('/api/player-profile', {
    data: {
      participant_passphrase: secret.passphrase,
      name: secret.name,
      email: `pozo-${stamp()}@example.com`,
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  return { token: (await created.json()).access_token as string, name: secret.name };
}

async function openHub(page: Page, token: string, name: string) {
  const loaded = page.waitForResponse(
    (r) => /\/api\/player-profile\/space\?/.test(r.url()) && r.ok(),
  );
  await page.goto(`/player#token=${encodeURIComponent(token)}`);
  await loaded;
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible();
}

const noSideScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
const now = (page: Page) => page.getByTestId('pozo-now');
const sheet = (page: Page) => page.getByRole('dialog', { name: 'Submit your score' });

async function enterScore(page: Page, a: number, b: number) {
  await now(page).getByRole('button', { name: 'Enter score' }).click();
  await sheet(page)
    .getByLabel(/^First side/)
    .fill(String(a));
  await sheet(page)
    .getByLabel(/^Second side/)
    .fill(String(b));
  await sheet(page).getByRole('button', { name: 'Submit score' }).click();
}

/** A player of the bottom court who wins round 1: they move up and change partner in round 2. */
async function mover(request: APIRequestContext, id: string) {
  const matches = await current(request, id);
  return matches.at(-1)!.team1_ids[0]!;
}

test('a player follows three rounds on a phone: court, partner, score, path', async ({
  page,
  request,
}) => {
  test.slow();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.setViewportSize(PHONE);
  const { id } = await createPozo(request, 'Player ladder', 9, 2, {
    shuffle_every: 1,
    round_timer_minutes: 12,
  });
  await draw(request, id);

  // Who rests in round 1 reads where they come back.
  const resting = (await status(request, id)).resting[0] as string;
  const rest = await profileFor(request, id, resting);
  await openHub(page, rest.token, rest.name);
  await expect(page.getByTestId('active-tournament').getByTestId('pozo-headline')).toHaveText(
    'You rest this round. You return on Court 2.',
  );
  await page.goto(`/player/matches/tournament/${id}`);
  await expect(now(page).getByTestId('pozo-headline')).toHaveText(
    'You rest this round. You return on Court 2.',
  );
  await expect(now(page).getByRole('button', { name: 'Enter score' })).toHaveCount(0);
  // No court played yet: no path card, and the table says who rests and where the others are.
  await expect(page.getByRole('heading', { name: 'Your courts' })).toHaveCount(0);
  await expect(page.getByTestId('your-courts')).toHaveCount(0);
  const courtCells = page.getByTestId('event-standings').getByTestId('ladder-court');
  await expect(courtCells.filter({ hasText: /^Court [12]$/ })).toHaveCount(8);
  await expect(courtCells.filter({ hasText: /^Rest$/ })).toHaveCount(1);
  await shot(page, 'player-390-resting');
  await page.goto(`/tv/${id}`);
  const tvCells = page.locator('[data-section="standings"] [data-testid="ladder-court"]');
  await expect(tvCells.filter({ hasText: /^Court [12]$/ })).toHaveCount(8);
  await expect(tvCells.filter({ hasText: /^Rest$/ })).toHaveCount(1);

  const playerId = await mover(request, id);
  const me = await profileFor(request, id, playerId);
  await page.context().clearCookies();
  await page.evaluate(() => localStorage.clear());
  await openHub(page, me.token, me.name);
  const card = page.getByTestId('active-tournament');
  await expect(card.getByTestId('pozo-headline')).toHaveText('You play on Court 2');
  await expect(card.getByRole('button', { name: 'Enter score' })).toBeEnabled({ timeout: 20_000 });
  await shot(page, 'hub-390');

  await page.goto(`/player/matches/tournament/${id}`);
  await expect(now(page).getByTestId('pozo-partner')).toContainText('Partner: ');
  await expect(now(page).getByTestId('pozo-against')).toContainText('Against: ');
  // The clock appears when the organizer starts it.
  await expect(page.getByTestId('event-round-timer')).toHaveCount(0);
  await post(request, id, 'round-timer', { action: 'start' });
  await expect(now(page).getByTestId('event-round-timer')).toContainText(/1[12]:\d\d/);

  // A level score is refused; nothing is sent.
  await enterScore(page, 3, 3);
  await expect(sheet(page)).toContainText('A match cannot end level. Play a golden point.');
  await sheet(page)
    .getByLabel(/^First side/)
    .fill('4');
  await sheet(page)
    .getByLabel(/^Second side/)
    .fill('2');
  await sheet(page).getByRole('button', { name: 'Submit score' }).click();
  await sheet(page).getByRole('button', { name: 'Send this score' }).click();
  await expect(sheet(page)).toHaveCount(0);
  await expect(now(page).getByTestId('pozo-result')).toHaveText('Won 4–2');

  await scoreOpen(request, id);
  await draw(request, id);
  await expect(now(page).getByTestId('pozo-headline')).toHaveText('You move up to Court 1');
  await expect(now(page).getByTestId('pozo-partner')).toContainText('New partner: ');
  await expect(page.getByTestId('your-courts')).toContainText('2 › 1');
  await expect(now(page).getByRole('button', { name: 'Enter score' })).toBeEnabled();
  expect(await noSideScroll(page)).toBeTruthy();
  await shot(page, 'player-390-moving-up', true);

  // No network: the score waits on the phone and goes by itself.
  await page.context().setOffline(true);
  const before = (await current(request, id))[0]!;
  await enterScore(page, 5, 1);
  await sheet(page).getByRole('button', { name: 'Send this score' }).click();
  await expect(now(page).getByTestId('unsent-score')).toContainText('Not sent yet: 5-1');
  await page.context().setOffline(false);
  await expect
    .poll(async () => (await current(request, id)).find((m) => m.id === before.id)?.status)
    .toBe('completed');
  await expect(page.getByTestId('unsent-score')).toHaveCount(0);

  await scoreOpen(request, id, playerId);
  await draw(request, id);
  await expect(now(page)).toContainText('Round 3 of 4');
  await expect(page.getByTestId('your-courts')).toHaveText(/2 › 1 › [12–]/);
  await expectFooter(page);

  // The event ends: the Hub history keeps the path and the place.
  await scoreOpen(request, id, playerId);
  await post(request, id, 'pozo/end');
  await post(request, id, 'pozo/finish');
  await page.goto('/player/matches?tab=finished');
  await expect(page.getByTestId('event-card').first()).toContainText('Player ladder');
  await page.goto(`/player/matches/tournament/${id}`);
  await expect(now(page)).toHaveCount(0);
  await expect(page.getByTestId('event-standings').getByTestId('ladder-row')).toHaveCount(9);
  await expect(page.getByTestId('tournament-path').getByTestId('path-headline')).toContainText(
    'of 9',
  );
  await expect(page.getByTestId('your-courts')).toContainText('2 › 1');
  await shot(page, 'player-390-finished', true);
  expect(errors).toEqual([]);
});

test('in the play-offs the final comes first and the courts of the rounds after it', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id } = await createPozo(request, 'Final order', 8, 2, { num_rounds: 2 });
  for (let round = 1; round <= 2; round += 1) {
    await draw(request, id);
    await scoreOpen(request, id);
  }
  const finalists = ((await status(request, id)).playoff_teams as string[][]).slice(0, 2).flat();
  const me = await profileFor(request, id, finalists[0]!);
  await openHub(page, me.token, me.name);
  await page.goto(`/player/matches/tournament/${id}`);
  const upNext = page.getByTestId('event-up-next');
  const courts = page.getByRole('heading', { name: 'Your courts' });
  const top = async (of: typeof courts) => (await of.boundingBox())!.y;
  // While the rounds run the courts lead the page.
  await expect(courts).toBeVisible();

  await post(request, id, 'pozo/end');
  await post(request, id, 'pozo/start-playoffs', { advancing_player_ids: finalists });
  await page.reload();
  await expect(upNext.getByTestId('player-match')).toHaveCount(1);
  await expect(courts).toHaveCount(1);
  expect(await top(upNext)).toBeLessThan(await top(courts));
  await shot(page, 'player-390-final-order', true);

  // After the final "Final places" is the only place on the page, also for who was not in it.
  const [final] = (await (await request.get(`/api/tournaments/${id}/pozo/playoffs`)).json())
    .pending as { id: string }[];
  await post(request, id, 'pozo/record-playoff', { match_id: final!.id, score1: 6, score2: 3 });
  const other = (await status(request, id)).leaderboard
    .map((r: { player_id: string }) => r.player_id)
    .find((pid: string) => !finalists.includes(pid)) as string;
  for (const who of [me, await profileFor(request, id, other)]) {
    await page.evaluate(() => localStorage.clear());
    await openHub(page, who.token, who.name);
    await page.goto(`/player/matches/tournament/${id}`);
    await expect(page.getByTestId('final-places')).toBeVisible();
    await expect(page.getByTestId('your-courts')).toBeVisible();
    await expect(page.getByTestId('path-headline')).toHaveCount(0);
  }
});

test('a score that arrives after the next draw is explained and can be dropped', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id } = await createPozo(request, 'Late score', 8, 2);
  await draw(request, id);
  const playerId = await mover(request, id);
  const me = await profileFor(request, id, playerId);
  await openHub(page, me.token, me.name);
  await page.goto(`/player/matches/tournament/${id}`);
  await expect(now(page).getByRole('button', { name: 'Enter score' })).toBeEnabled();
  await page.context().setOffline(true);
  await enterScore(page, 5, 1);
  await sheet(page).getByRole('button', { name: 'Send this score' }).click();
  await expect(now(page).getByTestId('unsent-score')).toBeVisible();
  // The organizer enters another result and draws round 2 meanwhile.
  await scoreOpen(request, id);
  await draw(request, id);
  await page.context().setOffline(false);
  const unsent = page.getByTestId('unsent-score');
  await expect(unsent).toHaveAttribute('data-state', 'conflict', { timeout: 20_000 });
  await expect(unsent).toContainText('Another score was recorded.');
  await expect(unsent).toContainText('Yours: 5-1');
  await unsent.getByRole('button', { name: 'Keep the recorded score' }).click();
  await expect(unsent).toHaveCount(0);
  await expect(page.getByTestId('unsent-banner')).toHaveCount(0);
});

test('a fixed team reads its court and opponents and opens a player card', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const names = people(8);
  const teams = [0, 2, 4, 6].map((i) => [names[i]!, names[i + 1]!]);
  const { id } = await createPozo(request, 'Team ladder', 8, 2, {
    team_mode: true,
    teams,
    team_names: ['Lobos', 'Osos', 'Pumas', 'Zorros'],
  });
  await draw(request, id);
  const top = (await current(request, id))[0]!;
  const roster = (await status(request, id)).team_roster as Record<string, string[]>;
  const me = await profileFor(request, id, roster[top.team1_ids[0]!]![0]!);
  await openHub(page, me.token, me.name);
  await page.goto(`/player/matches/tournament/${id}`);
  await expect(now(page).getByTestId('pozo-headline')).toHaveText('You play on Court 1');
  await expect(now(page).getByTestId('pozo-partner')).toHaveCount(0);
  await expect(now(page).getByTestId('pozo-against')).toContainText(top.team2[0]!);
  // A contact the other team shared is one tap away, as on every match card.
  const rival = roster[top.team2_ids[0]!]![0]!;
  const shared = await request.put(`/api/tournaments/${id}/player-secrets/${rival}/contact`, {
    headers: await adminHeaders(request),
    data: { contact: '+34 600 000 000' },
  });
  expect(shared.ok(), await shared.text()).toBeTruthy();
  await page.reload();
  await expect(now(page).getByTestId('match-contacts-button')).toBeVisible();
  await enterScore(page, 6, 2);
  await sheet(page).getByRole('button', { name: 'Send this score' }).click();
  await expect(now(page).getByTestId('pozo-result')).toHaveText('Won 6–2');
  await scoreOpen(request, id);
  await draw(request, id);
  await expect(now(page).getByTestId('pozo-headline')).toHaveText('You stay on Court 1');
  await expect(page.getByTestId('your-courts')).toHaveText(/1 › 1/);
  // The player card from the standings names the Pozo, not another format.
  await page.getByTestId('ladder-row').first().getByRole('button').click();
  await expect(page.getByTestId('tv-player-card')).toBeVisible();
});

test('a tennis fixed team finds its partner, court and opponents in the Hub and on TV', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const names = people(8);
  const teams = [0, 2, 4, 6].map((i) => [names[i]!, names[i + 1]!]);
  const { id, name } = await createPozo(request, 'Tennis teams', 8, 2, {
    sport: 'tennis',
    team_mode: true,
    teams,
  });
  await draw(request, id);
  const top = (await current(request, id))[0]!;
  const roster = (await status(request, id)).team_roster as Record<string, string[]>;
  const me = await profileFor(request, id, roster[top.team1_ids[0]!]![1]!);
  // A team without a name of its own is called by its members, so the partner is in it.
  const own = top.team1[0]!;
  expect(own).toContain(`${me.name}`);
  expect(own).toContain(' & ');

  await openHub(page, me.token, me.name);
  const card = page.getByTestId('active-tournament').filter({ hasText: name });
  await expect(card.getByTestId('pozo-headline')).toHaveText('You play on Court 1');
  await expect(card.getByTestId('pozo-against')).toContainText(top.team2[0]!);
  await page.goto(`/player/matches/tournament/${id}`);
  await expect(now(page).getByTestId('pozo-headline')).toHaveText('You play on Court 1');
  await expect(now(page).getByTestId('pozo-against')).toContainText(top.team2[0]!);
  const table = page.getByTestId('event-standings');
  await expect(table.locator('[data-self]')).toContainText(own);
  await expect(table.getByRole('columnheader', { name: 'Team', exact: true })).toBeVisible();

  await page.goto(`/tv/${id}`);
  const rows = page.locator('[data-section="standings"] [data-testid="ladder-row"]');
  await expect(rows.filter({ hasText: own }).getByTestId('ladder-court')).toHaveText('Court 1');
  await expect(rows.filter({ hasText: top.team2[0]! })).toHaveCount(1);
});

test('a score is confirmed or disputed, and a level correction is refused', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id } = await createPozo(request, 'Dispute ladder', 8, 2);
  await patchTvSettings(request, id, { score_confirmation: 'required' });
  await draw(request, id);
  const top = (await current(request, id))[0]!;
  const first = await profileFor(request, id, top.team1_ids[0]!);
  const second = await profileFor(request, id, top.team2_ids[0]!);
  const as = async (who: { token: string; name: string }) => {
    await page.goto('/player');
    await page.evaluate(() => localStorage.clear());
    // The token link differs only by its hash: leave the page so the Hub loads again.
    await page.goto('about:blank');
    await openHub(page, who.token, who.name);
    await page.goto(`/player/matches/tournament/${id}`);
  };
  await as(first);
  await enterScore(page, 6, 2);
  await sheet(page).getByRole('button', { name: 'Send this score' }).click();
  await expect(now(page).getByTestId('pozo-result')).toHaveText('Submitted score: 6–2');

  await as(second);
  await expect(now(page).getByTestId('pozo-result')).toHaveText('Submitted score: 2–6');
  await expect(now(page).getByRole('button', { name: 'Confirm score' })).toBeVisible();
  await now(page).getByRole('button', { name: 'Correct score' }).click();
  const correction = page.getByRole('dialog', { name: 'Correct the score' });
  await correction.getByLabel(/^First side/).fill('4');
  await correction.getByLabel(/^Second side/).fill('4');
  await correction.getByRole('button', { name: 'Send correction' }).click();
  await expect(correction).toContainText('A match cannot end level. Play a golden point.');
  await correction.getByLabel(/^Second side/).fill('6');
  await correction.getByRole('button', { name: 'Send correction' }).click();
  await expect(correction).toHaveCount(0);

  await as(first);
  await expect(now(page)).toContainText('The other side proposes 4-6 instead of 6-2.');
  await now(page).getByRole('button', { name: 'Accept correction' }).click();
  await expect(now(page).getByTestId('pozo-result')).toHaveText('Lost 4–6');
});

test('a hidden schedule gives players and the TV no courts', async ({ page, request }) => {
  await page.setViewportSize(PHONE);
  const { id } = await createPozo(request, 'Secret ladder', 8, 2, { round_timer_minutes: 10 });
  await draw(request, id);
  const me = await profileFor(request, id, await mover(request, id));
  await patchTvSettings(request, id, { hide_schedule: true });
  await openHub(page, me.token, me.name);
  await page.goto(`/player/matches/tournament/${id}`);
  await expect(page.getByText('The organizer has not published the schedule yet.')).toBeVisible();
  await expect(now(page)).toHaveCount(0);
  await page.goto(`/tv/${id}`);
  await expect(page.getByText('The organizer has not published the schedule yet.')).toBeVisible();
  await expect(page.getByTestId('tv-ladder')).toHaveCount(0);
});

/** Every court is on the screen, whole, without scrolling in any direction. */
async function expectWholeLadder(page: Page, courts: number) {
  const rows = page.getByTestId('tv-ladder-court');
  await expect(rows).toHaveCount(courts);
  for (const row of await rows.all()) await expect(row).toBeInViewport({ ratio: 1 });
  await expect(page.getByTestId('tv-round-timer')).toBeInViewport({ ratio: 1 });
  await expect(page.getByTestId('tv-resting')).toBeInViewport({ ratio: 1 });
  expect(await noSideScroll(page)).toBeTruthy();
  const clipped = await page
    .getByTestId('tv-ladder')
    .evaluate(
      (el) =>
        [...el.querySelectorAll<HTMLElement>('*')].filter(
          (n) => n.clientWidth > 1 && n.scrollWidth > n.clientWidth + 1,
        ).length,
    );
  expect(clipped).toBe(0);
}

test('the TV shows three courts, a running clock, zero and the next round', async ({
  page,
  request,
}) => {
  const { id } = await createPozo(request, 'Hall ladder', 13, 3, {
    round_timer_minutes: 1,
    shuffle_every: 1,
  });
  await draw(request, id);
  await scoreOpen(request, id);
  await draw(request, id);
  await page.setViewportSize(HD);
  await page.goto(`/tv/${id}`);
  await expectWholeLadder(page, 3);
  await expect(page.getByTestId('tv-pozo-round')).toHaveText('Round 2 of 4');
  await expect(page.getByText('New partners this round')).toBeVisible();
  await expect(page.getByTestId('tv-ladder-court').first()).toContainText('Top court');
  await expect(page.getByTestId('tv-resting')).toContainText('(next: Court 3)');
  const timer = page.getByTestId('tv-round-timer');
  await expect(timer).toContainText('01:00');
  await post(request, id, 'round-timer', { action: 'start' });
  await expect(timer).toHaveAttribute('data-state', 'running');
  await expect(timer).toContainText(/00:5\d/, { timeout: 10_000 });
  await shot(page, 'tv-1920-3-courts');
  // The server says two seconds are left: the screen reaches zero by itself.
  await page.route('**/round-timer', (route) =>
    route.fulfill({
      json: { available: true, state: 'running', minutes: 1, remaining_seconds: 2 },
    }),
  );
  await page.reload();
  await expect(timer).toContainText('Time is up', { timeout: 10_000 });
  await expect(page.getByTestId('golden-point')).toHaveText('Level? Golden point.');
  await page.unroute('**/round-timer');
  await shot(page, 'tv-1920-time-up');

  // Results stay on the screen until the next round is drawn.
  await scoreOpen(request, id);
  await expect(page.getByTestId('tv-score').first()).toHaveText('4–2');
  await expect(page.getByTestId('tv-ladder-court')).toHaveCount(3);
  await draw(request, id);
  await expect(page.getByTestId('tv-pozo-round')).toHaveText('Round 3 of 4');
  await expect(timer).toContainText('01:00');
  await expect(page.getByTestId('golden-point')).toHaveCount(0);
  await expect(page.locator('[data-section="standings"] [data-testid="ladder-row"]')).toHaveCount(
    13,
  );

  // A name opens that player's card.
  await page.getByTestId('tv-team-1').first().getByRole('button').first().click();
  await expect(page.getByTestId('tv-player-card')).toBeVisible();
  await page.keyboard.press('Escape');
  await expectFooter(page);

  await page.setViewportSize(PHONE);
  expect(await noSideScroll(page)).toBeTruthy();
  await shot(page, 'tv-390', true);
  await page.setViewportSize({ width: 320, height: 800 });
  await chooseLanguage(page, 'Русский');
  await expect(page.getByTestId('tv-pozo-round')).toHaveText('Раунд 3 из 4');
  expect(await noSideScroll(page)).toBeTruthy();
  // The long badge wraps: nothing is cut to an ellipsis.
  const badge = page.getByText('В следующем раунде новые партнёры');
  expect(await badge.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  await shot(page, 'tv-320-ru', true);
  await chooseLanguage(page, 'Español');
  await expect(page.getByTestId('tv-pozo-round')).toHaveText('Ronda 3 de 4');
  expect(await noSideScroll(page)).toBeTruthy();
});

test('ten courts fit the TV at 1920x1080 and 1280x720', async ({ page, request }) => {
  const { id } = await createPozo(request, 'Big ladder', 42, 10, {
    round_timer_minutes: 15,
    shuffle_every: 1,
  });
  await draw(request, id);
  await scoreOpen(request, id);
  await draw(request, id);
  await page.setViewportSize(HD);
  await page.goto(`/tv/${id}`);
  await expectWholeLadder(page, 10);
  await shot(page, 'tv-1920-10-courts');
  await page.setViewportSize({ width: 1280, height: 720 });
  await expectWholeLadder(page, 10);
  await shot(page, 'tv-1280-10-courts');
});

test('the player page reads in Russian and Spanish at 320 px', async ({ page, request }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const { id } = await createPozo(request, 'Narrow ladder', 9, 2, {
    shuffle_every: 1,
    round_timer_minutes: 10,
  });
  await draw(request, id);
  const playerId = await mover(request, id);
  const me = await profileFor(request, id, playerId);
  await scoreOpen(request, id, playerId);
  await draw(request, id);
  await post(request, id, 'round-timer', { action: 'start' });
  await openHub(page, me.token, me.name);
  await page.goto(`/player/matches/tournament/${id}`);
  await chooseLanguage(page, 'Русский');
  await expect(now(page).getByTestId('pozo-headline')).toHaveText('Вы поднимаетесь на Court 1');
  await expect(now(page).getByTestId('pozo-partner')).toContainText('Новый партнёр: ');
  expect(await noSideScroll(page)).toBeTruthy();
  await shot(page, 'player-320-ru', true);
  await chooseLanguage(page, 'Español');
  await expect(now(page).getByTestId('pozo-headline')).toHaveText('Subes a Court 1');
  expect(await noSideScroll(page)).toBeTruthy();
});
