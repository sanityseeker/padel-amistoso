import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import {
  adminHeaders,
  createTournament,
  expectFooter,
  openTournament,
  patchTvSettings,
} from './helpers';

// The round countdown: started by the organizer, the same on the TV and on the player's event page.

const stamp = () => `${Date.now()}-${Math.floor(Math.random() * 1000)}`;
const panel = (page: Page) => page.getByTestId('round-timer');
const tvTimer = (page: Page) => page.getByTestId('tv-round-timer');

const post = async (request: APIRequestContext, id: string, action: string, minutes?: number) => {
  const res = await request.post(`/api/tournaments/${id}/round-timer`, {
    headers: await adminHeaders(request),
    data: { action, minutes },
  });
  expect(res.ok()).toBeTruthy();
};

/** Seconds on the clock inside `testid`. */
const seconds = async (page: Page, testid: string) => {
  const text = await page.getByTestId(testid).getByRole('timer').innerText();
  const [m, s] = text.split(':').map(Number);
  return m! * 60 + s!;
};

async function mexicano(request: APIRequestContext, name: string) {
  const full = `${name} ${stamp()}`;
  const { id } = await createTournament(request, 'mex', full);
  return { id, name: full };
}

/** The Player Hub event page of the first player, in a page of its own. */
async function hubEvent(page: Page, request: APIRequestContext, id: string) {
  const secrets = (
    await (
      await request.get(`/api/tournaments/${id}/player-secrets`, {
        headers: await adminHeaders(request),
      })
    ).json()
  ).players as Record<string, { name: string; passphrase: string }>;
  const player = Object.values(secrets)[0]!;
  const created = await request.post('/api/player-profile', {
    data: {
      participant_passphrase: player.passphrase,
      name: player.name,
      email: `timer-${stamp()}@example.com`,
    },
  });
  expect(created.ok()).toBeTruthy();
  const hubLoaded = page.waitForResponse(
    (r) => /\/api\/player-profile\/space\?/.test(r.url()) && r.ok(),
  );
  await page.goto(`/player#token=${encodeURIComponent((await created.json()).access_token)}`);
  await hubLoaded;
  await page.goto(`/player/matches/tournament/${id}`);
}

test('the organizer starts, pauses and resets; TV and Hub follow without a reload', async ({
  page,
  context,
  browser,
  request,
}) => {
  const { id, name } = await mexicano(request, 'Timer flow');
  await openTournament(page, id, name);
  const tv = await context.newPage();
  await tv.goto(`/tv/${id}`);
  await expect(tv.getByTestId('tv-page')).toBeVisible();
  await expect(tvTimer(tv)).toHaveCount(0);
  const hubContext = await browser.newContext();
  const hub = await hubContext.newPage();
  await hubEvent(hub, request, id);

  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await page.getByRole('menuitem', { name: 'Round timer' }).click();
  await expect(panel(page).getByRole('timer')).toHaveText('15:00');
  await panel(page).getByLabel('Minutes').fill('10');
  await panel(page).getByLabel('Minutes').press('Enter');
  await expect(panel(page).getByRole('timer')).toHaveText('10:00');
  // Ready shows the full time on the TV; the Hub waits for the start.
  await expect(tvTimer(tv).getByRole('timer')).toHaveText('10:00');
  await expect(tvTimer(tv)).toContainText('Round 1');
  await expect(hub.getByTestId('event-round-timer')).toHaveCount(0);

  await panel(page).getByRole('button', { name: 'Start' }).click();
  await expect(tvTimer(tv)).toHaveAttribute('data-state', 'running');
  await expect(hub.getByTestId('event-round-timer')).toHaveAttribute('data-state', 'running');
  const [a, b] = [await seconds(tv, 'tv-round-timer'), await seconds(hub, 'event-round-timer')];
  expect(Math.abs(a - b)).toBeLessThanOrEqual(2);

  await panel(page).getByRole('button', { name: 'Pause' }).click();
  await expect(tvTimer(tv)).toContainText('Paused');
  await expect(hub.getByTestId('event-round-timer')).toContainText('Paused');
  const frozen = await seconds(tv, 'tv-round-timer');
  await tv.waitForTimeout(1500);
  expect(await seconds(tv, 'tv-round-timer')).toBe(frozen);
  await panel(page).getByRole('button', { name: 'Continue' }).click();
  await expect(tvTimer(tv)).toHaveAttribute('data-state', 'running');

  // A running round is reset on the second tap only.
  await panel(page).getByRole('button', { name: 'Reset' }).click();
  await expect(tvTimer(tv)).toHaveAttribute('data-state', 'running');
  await panel(page).getByRole('button', { name: 'Confirm: reset' }).click();
  await expect(tvTimer(tv).getByRole('timer')).toHaveText('10:00');
  await panel(page).getByRole('button', { name: 'Hide timer' }).click();
  await expect(panel(page)).toHaveCount(0);
  await expect(tvTimer(tv)).toHaveCount(0);
  await hubContext.close();
});

test('a device with a wrong clock shows the same countdown', async ({ page, browser, request }) => {
  const { id } = await mexicano(request, 'Timer clocks');
  await post(request, id, 'start', 10);
  await page.goto(`/tv/${id}`);
  await expect(tvTimer(page).getByRole('timer')).toBeVisible();
  const context = await browser.newContext();
  const wrong = await context.newPage();
  await wrong.clock.install({ time: Date.now() + 3_600_000 });
  await wrong.goto(`/tv/${id}`);
  await expect(tvTimer(wrong).getByRole('timer')).toBeVisible();
  const [a, b] = [await seconds(page, 'tv-round-timer'), await seconds(wrong, 'tv-round-timer')];
  expect(Math.abs(a - b)).toBeLessThanOrEqual(2);
  await context.close();
});

test('a TV with manual refresh still shows the start, and a new round starts fresh', async ({
  page,
  request,
}) => {
  const { id } = await mexicano(request, 'Timer manual');
  await patchTvSettings(request, id, { refresh_interval: 0 });
  await page.goto(`/tv/${id}`);
  await expect(page.getByTestId('tv-page')).toBeVisible();
  // Wait for the live data, so the screen knows the round and listens.
  await expect(page.getByTestId('tv-court').first()).toBeVisible();
  await post(request, id, 'start', 10);
  await expect(tvTimer(page)).toHaveAttribute('data-state', 'running');

  await patchTvSettings(request, id, { refresh_interval: -1 });
  await page.reload();
  await expect(tvTimer(page)).toHaveAttribute('data-state', 'running');
  const headers = await adminHeaders(request);
  const matches = (await (await request.get(`/api/tournaments/${id}/mex/matches`)).json())
    .current_matches as { id: string }[];
  for (const match of matches)
    await request.post(`/api/tournaments/${id}/mex/record`, {
      headers,
      data: { match_id: match.id, score1: 14, score2: 10 },
    });
  await request.post(`/api/tournaments/${id}/mex/next-round`, { headers, data: {} });
  await expect(tvTimer(page)).toHaveAttribute('data-state', 'ready');
  await expect(tvTimer(page).getByRole('timer')).toHaveText('10:00');
  await expect(tvTimer(page)).toContainText('Round 2');
});

test('the countdown ends on the screen by itself', async ({ page, request }) => {
  const { id } = await mexicano(request, 'Timer end');
  await page.route(`**/api/tournaments/${id}/round-timer`, (route) =>
    route.fulfill({
      json: { available: true, state: 'running', minutes: 10, remaining_seconds: 2 },
    }),
  );
  await page.goto(`/tv/${id}`);
  await expect(tvTimer(page).getByRole('status')).toHaveText('Time is up');
});

test('group stages have a timer; leagues and play-offs do not', async ({ page, request }) => {
  const group = `Timer groups ${stamp()}`;
  const { id } = await createTournament(request, 'gp', group);
  await openTournament(page, id, group);
  const item = page.getByRole('menuitem', { name: 'Round timer' });
  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await item.click();
  await expect(panel(page)).toBeVisible();

  const po = `Timer playoff ${stamp()}`;
  const playoff = await createTournament(request, 'po', po);
  const league = `Timer league ${stamp()}`;
  const created = await request.post('/api/tournaments/mexicano', {
    headers: await adminHeaders(request),
    data: { name: league, player_names: ['Ana', 'Beto', 'Carla', 'Diego'], league: true },
  });
  expect(created.ok()).toBeTruthy();
  for (const [tid, name] of [
    [playoff.id, po],
    [(await created.json()).id as string, league],
  ]) {
    await page.goto(`/admin/t/${tid}`);
    await expect(page.getByRole('heading', { name })).toBeVisible();
    await page.getByRole('button', { name: 'Workspace menu' }).click();
    await expect(page.getByRole('menuitem', { name: 'TV view' })).toBeVisible();
    await expect(item).toHaveCount(0);
    await page.keyboard.press('Escape');
  }
});

for (const size of [
  { width: 390, height: 844 },
  { width: 1920, height: 1080 },
])
  test(`the TV clock fits a ${size.width}px screen`, async ({ page, request }) => {
    const { id } = await mexicano(request, 'Timer size');
    await post(request, id, 'start', 180);
    await page.setViewportSize(size);
    await page.goto(`/tv/${id}`);
    await expect(tvTimer(page).getByRole('timer')).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBeTruthy();
    await expectFooter(page);
  });
