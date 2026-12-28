import { test, expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import {
  adminHeaders,
  createTournament,
  expectFooter,
  openTournament,
  patchTvSettings,
} from './helpers';

// Scores that survive a bad network: kept on the device, sent once, never over somebody else's.

interface Match {
  id: string;
  score: [number, number] | null;
  team1_ids: string[];
  team2_ids: string[];
}

// `page.route` does not see a request of a page that the service worker controls.
test.use({ serviceWorkers: 'block' });
const RECORD = '**/api/tournaments/*/mex/record';
const WORKSPACE = '**/api/tournaments/*/workspace';
const stamp = () => `${Date.now()}-${Math.floor(Math.random() * 1000)}`;

const matchOf = async (request: APIRequestContext, id: string) =>
  (await (await request.get(`/api/tournaments/${id}/mex/matches`)).json())
    .current_matches[0] as Match;

const historyOf = async (request: APIRequestContext, id: string, mid: string) =>
  (
    await (
      await request.get(`/api/tournaments/${id}/matches/${mid}/history`, {
        headers: await adminHeaders(request),
      })
    ).json()
  ).history as { action: string }[];

const stored = (page: Page) =>
  page.evaluate(() =>
    Object.keys(localStorage)
      .filter((key) => key.startsWith('amistoso-score-outbox:'))
      .map((key) => localStorage.getItem(key)!),
  );

/** A Mexicano of four (one match of 24 points) open in the organizer workspace. */
async function workspace(page: Page, request: APIRequestContext, name: string) {
  const full = `${name} ${stamp()}`;
  const { id } = await createTournament(request, 'mex', full);
  await openTournament(page, id, full);
  const match = await matchOf(request, id);
  return { id, match, name: full };
}

async function quickScore(page: Page, a: number, b: number) {
  await page.getByTestId('quick-score-1').fill(String(a));
  await page.getByTestId('quick-score-2').fill(String(b));
  await page.getByTestId('quick-score-save').click();
}

const unsent = (page: Page) => page.getByTestId('unsent-score');
const banner = (page: Page) => page.getByTestId('unsent-banner');
const sendNow = (page: Page) => banner(page).getByRole('button', { name: 'Send now' });
/** Leaves the match list of the workspace: its cards are off the screen. */
const playersTab = (page: Page) => page.getByRole('tab', { name: 'Players' }).click();
const matchesTab = (page: Page) => page.getByRole('tab', { name: /^(Matches|Overview)$/ }).click();
const serverScore = (request: APIRequestContext, id: string) => async () =>
  (await matchOf(request, id)).score;

test('an organizer score entered offline is sent by itself when the network returns', async ({
  page,
  context,
  request,
}) => {
  const { id } = await workspace(page, request, 'Outbox offline');
  await context.setOffline(true);
  await quickScore(page, 15, 9);
  await expect(unsent(page)).toContainText('Not sent yet: 15-9');
  await expect(banner(page)).toHaveCount(0);
  await expect(page.getByText(/The score is kept on this device/)).toBeVisible();
  await expect(page.getByTestId('quick-score')).toHaveCount(0);
  await context.setOffline(false);
  await expect.poll(serverScore(request, id)).toEqual([15, 9]);
  await expect(unsent(page)).toHaveCount(0);
  await expect(banner(page)).toHaveCount(0);
  await expect(page.getByText(/^Score sent:/)).toBeVisible();
});

test('the unsent score survives a reload', async ({ page, request }) => {
  const { id } = await workspace(page, request, 'Outbox reload');
  await page.route(RECORD, (route) => route.abort());
  await quickScore(page, 14, 10);
  await expect(unsent(page)).toBeVisible();
  await page.reload();
  await expect(unsent(page)).toContainText('14-10');
  // No credential is kept with the score.
  const [item] = await stored(page);
  const token = await page.evaluate(() => localStorage.getItem('padel-auth-token'));
  expect(item).not.toContain(token);
  await page.unroute(RECORD);
  await unsent(page).getByRole('button', { name: 'Send now' }).click();
  await expect.poll(serverScore(request, id)).toEqual([14, 10]);
  await expect(unsent(page)).toHaveCount(0);
});

test('a lost reply does not record the score twice', async ({ page, request }) => {
  const { id, match } = await workspace(page, request, 'Outbox lost reply');
  // The server gets the score, the browser never hears back and cannot refetch either.
  await page.route(RECORD, async (route) => {
    await route.fetch();
    await route.abort();
  });
  await page.route(WORKSPACE, (route) => route.abort());
  await quickScore(page, 13, 11);
  await expect(unsent(page)).toContainText('13-11');
  await page.unroute(RECORD);
  const replay = page.waitForResponse((r) => r.url().endsWith('/mex/record'));
  await unsent(page).getByRole('button', { name: 'Send now' }).click();
  expect(await (await replay).json()).toMatchObject({ ok: true, replayed: true });
  await expect(unsent(page)).toHaveCount(0);
  expect((await historyOf(request, id, match.id)).length).toBe(1);
});

test('an unsent score the server already has is dropped without a question', async ({
  page,
  request,
}) => {
  const { id, match } = await workspace(page, request, 'Outbox reconcile');
  await page.route(RECORD, async (route) => {
    await route.fetch();
    await route.abort();
  });
  await quickScore(page, 16, 8);
  await expect.poll(serverScore(request, id)).toEqual([16, 8]);
  await expect(unsent(page)).toHaveCount(0);
  expect((await historyOf(request, id, match.id)).length).toBe(1);
});

for (const choice of ['Keep the recorded score', 'Use my score'] as const)
  test(`another score in between is a conflict: ${choice}`, async ({ page, context, request }) => {
    const { id, match } = await workspace(page, request, 'Outbox conflict');
    await context.setOffline(true);
    await quickScore(page, 15, 9);
    await expect(unsent(page)).toBeVisible();
    const other = await request.post(`/api/tournaments/${id}/mex/record`, {
      headers: await adminHeaders(request),
      data: { match_id: match.id, score1: 10, score2: 14 },
    });
    expect(other.ok()).toBeTruthy();
    await context.setOffline(false);
    await expect(unsent(page)).toHaveAttribute('data-state', 'conflict');
    await expect(unsent(page)).toContainText('Recorded: 10-14');
    await expect(unsent(page)).toContainText('Yours: 15-9');
    expect(await serverScore(request, id)()).toEqual([10, 14]);
    await unsent(page).getByRole('button', { name: choice }).click();
    await expect(unsent(page)).toHaveCount(0);
    await expect
      .poll(serverScore(request, id))
      .toEqual(choice === 'Use my score' ? [15, 9] : [10, 14]);
    expect(await stored(page)).toHaveLength(0);
  });

test('a failed refetch keeps the workspace and its score form', async ({ page, request }) => {
  const { id } = await workspace(page, request, 'Outbox refetch');
  let aborted = 0;
  await page.route(WORKSPACE, (route) => {
    aborted += 1;
    return route.abort();
  });
  // Coming back to the tab refetches; one retry follows before the query is in error.
  await page.waitForTimeout(11_000);
  await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
  await expect.poll(() => aborted).toBeGreaterThan(1);
  await page.waitForTimeout(1500);
  await expect(page.getByTestId('match-row')).toHaveCount(1);
  await quickScore(page, 12, 12);
  await expect.poll(serverScore(request, id)).toEqual([12, 12]);
});

test('a reload without the server keeps the organizer logged in', async ({ page, request }) => {
  await workspace(page, request, 'Outbox login kept');
  await page.route('**/api/auth/me', (route) => route.abort());
  await page.reload();
  await expect(page.getByText('No connection. Check your network and try again.')).toBeVisible();
  await expect(page.getByLabel(/^Password/)).toHaveCount(0);
  expect(await page.evaluate(() => localStorage.getItem('padel-auth-token'))).toBeTruthy();
  // A Wi-Fi login page answers 200 with HTML: that is no verdict on the login either.
  await page.unroute('**/api/auth/me');
  await page.route('**/api/auth/me', (route) =>
    route.fulfill({ status: 200, contentType: 'text/html', body: '<html>Sign in</html>' }),
  );
  await page.getByRole('button', { name: 'Try again' }).click();
  await expect(page.getByText('No connection. Check your network and try again.')).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem('padel-auth-token'))).toBeTruthy();
  await page.unroute('**/api/auth/me');
  await page.getByRole('button', { name: 'Try again' }).click();
  await expect(page.getByTestId('match-row')).toHaveCount(1);
});

test('a real 401 still logs the organizer out', async ({ page, request }) => {
  await workspace(page, request, 'Outbox 401');
  await page.route('**/api/auth/me', (route) =>
    route.fulfill({ status: 401, json: { detail: 'Token has expired' } }),
  );
  await page.reload();
  await expect(page.getByLabel(/^Password/)).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem('padel-auth-token'))).toBeNull();
});

test('an expired organizer login keeps the score until the next log in', async ({
  page,
  request,
}) => {
  const { id } = await workspace(page, request, 'Outbox expired');
  await page.route(RECORD, (route) =>
    route.fulfill({
      status: 403,
      json: { detail: 'You do not have permission to record this score' },
    }),
  );
  await page.route('**/api/auth/me', (route) =>
    route.fulfill({ status: 401, json: { detail: 'Token has expired' } }),
  );
  await quickScore(page, 17, 7);
  await expect(page.getByLabel(/^Password/)).toBeVisible();
  await expect(banner(page)).toContainText('1 score is not sent yet');
  // A send run does not take a score that waits for a login.
  await expect(sendNow(page)).toHaveCount(0);
  await page.unroute(RECORD);
  await page.unroute('**/api/auth/me');
  await page.getByLabel(/^Username/).fill('admin');
  await page.getByLabel(/^Password/).fill('test-admin-2026');
  await page.getByRole('button', { name: 'Log in', exact: true }).click();
  await expect.poll(serverScore(request, id)).toEqual([17, 7]);
  await expect(banner(page)).toHaveCount(0);
});

test('a score for a match that is gone can only be discarded, with two taps', async ({
  page,
  context,
  request,
}) => {
  await workspace(page, request, 'Outbox gone');
  await context.setOffline(true);
  await quickScore(page, 15, 9);
  await expect(unsent(page)).toBeVisible();
  await page.route(RECORD, (route) =>
    route.fulfill({ status: 404, json: { detail: 'Match not found' } }),
  );
  await context.setOffline(false);
  await expect(unsent(page)).toHaveAttribute('data-state', 'rejected');
  await expect(unsent(page)).toContainText('Match not found');
  // A refused score can be tried again from the banner too.
  await playersTab(page);
  const again = page.waitForRequest((r) => r.url().endsWith('/mex/record'));
  await sendNow(page).click();
  await again;
  await matchesTab(page);
  await expect(unsent(page)).toHaveAttribute('data-state', 'rejected');
  await unsent(page).getByRole('button', { name: 'Discard', exact: true }).click();
  expect(await stored(page)).toHaveLength(1);
  await unsent(page).getByRole('button', { name: 'Confirm: discard' }).click();
  await expect(unsent(page)).toHaveCount(0);
  expect(await stored(page)).toHaveLength(0);
});

test('two tabs send one score once', async ({ page, context, request }) => {
  const { id, match, name } = await workspace(page, request, 'Outbox tabs');
  const second = await context.newPage();
  await second.goto(`/admin/t/${id}`);
  await expect(second.getByRole('heading', { name })).toBeVisible();
  await context.setOffline(true);
  await quickScore(page, 15, 9);
  await expect(unsent(second)).toBeVisible();
  await context.setOffline(false);
  await expect.poll(serverScore(request, id)).toEqual([15, 9]);
  await expect(banner(page)).toHaveCount(0);
  await expect(banner(second)).toHaveCount(0);
  expect((await historyOf(request, id, match.id)).length).toBe(1);
});

test('on a phone the banner and the match row do not scroll sideways', async ({
  page,
  context,
  request,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await workspace(page, request, 'Outbox phone');
  await context.setOffline(true);
  await page.getByRole('button', { name: /^Record score:/ }).click();
  await page.getByTestId('score-1').fill('15');
  await page.getByRole('button', { name: 'Save score' }).click();
  await expect(unsent(page)).toBeVisible();
  await expect(banner(page)).toHaveCount(0);
  await playersTab(page);
  await banner(page).getByRole('button', { name: 'Show' }).click();
  await expect(banner(page).getByTestId('unsent-item')).toContainText('15-9');
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
  ).toBeTruthy();
  await expectFooter(page);
  await matchesTab(page);
  await expect(banner(page)).toHaveCount(0);
  // Editing the unsent score starts from it and replaces it.
  await unsent(page).getByRole('button', { name: 'Edit' }).click();
  await expect(page.getByTestId('score-1')).toHaveValue('15');
  await page.getByTestId('score-1').fill('11');
  await page.getByRole('button', { name: 'Save score' }).click();
  await expect(unsent(page)).toContainText('11-13');
  expect(await stored(page)).toHaveLength(1);
});

test('the banner shows a score only while its match is off the screen', async ({
  page,
  request,
}) => {
  await workspace(page, request, 'Outbox banner');
  await page.route(RECORD, (route) => route.abort());
  await quickScore(page, 15, 9);
  await expect(unsent(page)).toBeVisible();
  await expect(banner(page)).toHaveCount(0);
  // Another filter of the same event.
  const filter = (name: string) => page.locator('label', { hasText: new RegExp(`^${name}$`) });
  await filter('Completed').click();
  await expect(banner(page)).toContainText('1 score is not sent yet');
  await filter('To play').click();
  await expect(banner(page)).toHaveCount(0);
  // Another tab of the same event.
  await playersTab(page);
  await expect(sendNow(page)).toBeVisible();
  await matchesTab(page);
  await expect(banner(page)).toHaveCount(0);
  // Another page.
  await page.goto('/admin');
  await expect(banner(page)).toContainText('1 score is not sent yet');
});

test('a conflict asks for a decision and offers no dead button', async ({
  page,
  context,
  request,
}) => {
  const first = await workspace(page, request, 'Outbox decide');
  await context.setOffline(true);
  await quickScore(page, 15, 9);
  await expect(unsent(page)).toBeVisible();
  const other = await request.post(`/api/tournaments/${first.id}/mex/record`, {
    headers: await adminHeaders(request),
    data: { match_id: first.match.id, score1: 10, score2: 14 },
  });
  expect(other.ok()).toBeTruthy();
  await context.setOffline(false);
  await expect(unsent(page)).toHaveAttribute('data-state', 'conflict');
  await expect(banner(page)).toHaveCount(0);

  await playersTab(page);
  await expect(banner(page)).toContainText('1 score needs your decision');
  await expect(banner(page)).not.toContainText('not sent yet');
  await expect(sendNow(page)).toHaveCount(0);
  // Nothing is left to send, so there is nothing to explain about sending.
  await expect(banner(page).getByRole('button', { name: /^More about/ })).toHaveCount(0);
  // The way to the decision shows without a tap on "Show".
  await banner(page).getByRole('link', { name: 'Open event' }).click();
  await expect(unsent(page)).toContainText('Recorded: 10-14');
  await expect(banner(page)).toHaveCount(0);

  // With a second score that only waits, both counts are told and the button sends that one.
  const second = await createTournament(request, 'mex', `Outbox waits ${stamp()}`);
  await page.route(`**/api/tournaments/${second.id}/mex/record`, (route) => route.abort());
  await page.goto(`/admin/t/${second.id}`);
  await quickScore(page, 12, 12);
  await expect(unsent(page)).toBeVisible();
  await expect(banner(page)).toContainText('1 score needs your decision');
  await expect(banner(page)).not.toContainText('not sent yet');
  await page.goto('/admin');
  await expect(banner(page)).toContainText('1 score needs your decision · 1 score is not sent yet');
  // Wait until the button can be clicked while the request still fails: once it can succeed, the
  // automatic retry may send the score, and then the button is gone.
  await sendNow(page).click({ trial: true });
  await page.unroute(`**/api/tournaments/${second.id}/mex/record`);
  await sendNow(page).click();
  await expect.poll(serverScore(request, second.id)).toEqual([12, 12]);
  await expect(banner(page)).not.toContainText('not sent yet');
  await expect(sendNow(page)).toHaveCount(0);
});

/** "Open event" of the only item in the banner. */
async function openEvent(page: Page) {
  const show = banner(page).getByRole('button', { name: 'Show' });
  await show.click();
  await banner(page).getByRole('link', { name: 'Open event' }).click();
}

test('"Open event" on the open event brings a hidden match back', async ({ page, request }) => {
  const { id, match } = await workspace(page, request, 'Outbox reveal');
  const recorded = await request.post(`/api/tournaments/${id}/mex/record`, {
    headers: await adminHeaders(request),
    data: { match_id: match.id, score1: 10, score2: 14 },
  });
  expect(recorded.ok()).toBeTruthy();
  await page.reload();
  await page.route(RECORD, (route) => route.abort());
  const filter = (name: string) => page.locator('label', { hasText: new RegExp(`^${name}$`) });
  await filter('All matches').click();
  await page.getByRole('button', { name: /^Edit score:/ }).click();
  await page.getByTestId('score-1').fill('15');
  await page.getByRole('button', { name: 'Save score' }).click();
  await expect(unsent(page)).toBeVisible();
  // "To play" is the plain address of the event, and it hides a finished match.
  await filter('To play').click();
  await expect(unsent(page)).toHaveCount(0);
  await expect(banner(page).getByRole('button', { name: /^More about/ })).toBeVisible();
  await openEvent(page);
  await expect(unsent(page)).toBeVisible();
  await expect(banner(page)).toHaveCount(0);
  // The same from another tab.
  await playersTab(page);
  await openEvent(page);
  await expect(unsent(page)).toBeVisible();
});

// ---- Players ------------------------------------------------------------------------------------

interface Secret {
  name: string;
  passphrase: string;
  token: string;
}

async function playersOf(request: APIRequestContext, name: string) {
  const { id } = await createTournament(request, 'mex', `${name} ${stamp()}`);
  await patchTvSettings(request, id, { allow_player_scoring: true });
  const secrets = (
    await (
      await request.get(`/api/tournaments/${id}/player-secrets`, {
        headers: await adminHeaders(request),
      })
    ).json()
  ).players as Record<string, Secret>;
  const match = await matchOf(request, id);
  const playerId = match.team1_ids[0]!;
  return { id, match, secrets, playerId, me: secrets[playerId]! };
}

/** Signs in to the Player Hub as the first player of the match and opens the event page. */
async function eventPage(page: Page, request: APIRequestContext, name: string) {
  const setup = await playersOf(request, name);
  await signIn(page, request, setup.me);
  await page.goto(`/player/matches/tournament/${setup.id}`);
  await expect(page.getByRole('button', { name: 'Enter score' })).toBeVisible();
  return setup;
}

/** Makes a Player Hub profile for a player and signs in with it. */
async function signIn(page: Page, request: APIRequestContext, player: Secret) {
  const created = await request.post('/api/player-profile', {
    data: {
      participant_passphrase: player.passphrase,
      name: player.name,
      email: `outbox-${stamp()}@example.com`,
    },
  });
  expect(created.ok()).toBeTruthy();
  const session = await created.json();
  const hubLoaded = page.waitForResponse(
    (r) => /\/api\/player-profile\/space\?/.test(r.url()) && r.ok(),
  );
  await page.goto(`/player#token=${encodeURIComponent(session.access_token)}`);
  await hubLoaded;
}

async function playerScore(page: Page, a: number, b: number, within: Page | Locator = page) {
  await within.getByRole('button', { name: 'Enter score' }).first().click();
  const sheet = page.getByRole('dialog', { name: 'Submit your score' });
  await sheet.getByLabel(/^First side/).fill(String(a));
  await sheet.getByLabel(/^Second side/).fill(String(b));
  await sheet.getByRole('button', { name: 'Submit score' }).click();
  await sheet.getByRole('button', { name: 'Send this score' }).click();
  await expect(sheet).not.toBeVisible();
}

test('a player score entered offline on the event page is sent later', async ({
  page,
  context,
  request,
}) => {
  const { id } = await eventPage(page, request, 'Outbox hub');
  await context.setOffline(true);
  await playerScore(page, 14, 10);
  await expect(unsent(page)).toContainText('Not sent yet: 14-10');
  await expect(page.getByRole('button', { name: 'Enter score' })).toHaveCount(0);
  await expect(banner(page)).toHaveCount(0);
  await page.getByRole('link', { name: 'Profile' }).first().click();
  await expect(banner(page)).toContainText('1 score is not sent yet');
  await context.setOffline(false);
  await expect.poll(serverScore(request, id)).toEqual([14, 10]);
  await expect(banner(page)).toHaveCount(0);
});

test('the opponent was first: the player sees both scores and can confirm theirs', async ({
  page,
  context,
  request,
}) => {
  const { id, match, secrets } = await eventPage(page, request, 'Outbox hub conflict');
  await patchTvSettings(request, id, { score_confirmation: 'required' });
  await context.setOffline(true);
  await playerScore(page, 14, 10);
  const auth = await request.post(`/api/tournaments/${id}/player-auth`, {
    data: { passphrase: secrets[match.team2_ids[0]!]!.passphrase },
  });
  const opponent = await request.post(`/api/tournaments/${id}/mex/record`, {
    headers: { Authorization: `Bearer ${(await auth.json()).access_token}` },
    data: { match_id: match.id, score1: 9, score2: 15 },
  });
  expect(opponent.ok()).toBeTruthy();
  await context.setOffline(false);
  await expect(unsent(page)).toContainText('Recorded: 9-15');
  await expect(unsent(page)).toContainText('Yours: 14-10');
  await expect(unsent(page)).toContainText('Correct the recorded score if it is wrong.');
  await expect(page.getByRole('button', { name: 'Confirm score' })).toBeVisible();
  await unsent(page).getByRole('button', { name: 'Keep the recorded score' }).click();
  await expect(unsent(page)).toHaveCount(0);
  expect(await serverScore(request, id)()).toEqual([9, 15]);
});

test('an expired player login gets one fresh token and sends', async ({ page, request }) => {
  const { id } = await eventPage(page, request, 'Outbox player expired');
  let posts = 0;
  await page.route(RECORD, (route) =>
    ++posts === 1
      ? route.fulfill({
          status: 403,
          json: { detail: 'You do not have permission to record this score' },
        })
      : route.continue(),
  );
  const fresh = page.waitForRequest((r) => r.url().includes(`/${id}/player-auth`));
  await playerScore(page, 14, 10);
  await fresh;
  await expect.poll(serverScore(request, id)).toEqual([14, 10]);
  expect(posts).toBe(2);
  expect(await stored(page)).toHaveLength(0);
});

test('a waiting player score never travels with the organizer login', async ({
  page,
  context,
  request,
}) => {
  const organizer = await workspace(page, request, 'Outbox both');
  const adminToken = await page.evaluate(() => localStorage.getItem('padel-auth-token'));
  const posts: { url: string; authorization: string }[] = [];
  page.on('request', (r) => {
    if (r.method() === 'POST' && r.url().endsWith('/mex/record'))
      posts.push({ url: r.url(), authorization: r.headers()['authorization'] ?? '' });
  });
  await page.route(`**/api/tournaments/${organizer.id}/mex/record`, (route) => route.abort());
  await quickScore(page, 15, 9);
  await expect(unsent(page)).toBeVisible();

  const { id } = await eventPage(page, request, 'Outbox both player');
  posts.length = 0;
  await context.setOffline(true);
  await playerScore(page, 14, 10);
  await context.setOffline(false);
  await expect.poll(serverScore(request, id)).toEqual([14, 10]);
  expect(posts.length).toBeGreaterThan(0);
  for (const post of posts) {
    expect(post.url).toContain(id);
    expect(post.authorization).toMatch(/^Bearer /);
    expect(post.authorization).not.toContain(adminToken!);
  }
  // The organizer's score still waits for an organizer page.
  expect(await stored(page)).toHaveLength(1);
});

test('a player scores offline from the spectator screen', async ({ page, context, request }) => {
  const { id, me } = await playersOf(request, 'Outbox TV');
  await page.goto(`/tv/${id}?player_token=${encodeURIComponent(me.token)}`);
  await expect(page.getByRole('button', { name: 'Enter score' })).toBeVisible();
  await context.setOffline(true);
  await playerScore(page, 14, 10);
  await expect(unsent(page)).toContainText('14-10');
  await expect(banner(page)).toHaveCount(0);
  await context.setOffline(false);
  await expect.poll(serverScore(request, id)).toEqual([14, 10]);
  await expect(unsent(page)).toHaveCount(0);
});

test('a final score in between stays on the event page with the way out', async ({
  page,
  context,
  request,
}) => {
  const { id, match } = await eventPage(page, request, 'Outbox hub final');
  await context.setOffline(true);
  await playerScore(page, 14, 10);
  const organizer = await request.post(`/api/tournaments/${id}/mex/record`, {
    headers: await adminHeaders(request),
    data: { match_id: match.id, score1: 9, score2: 15 },
  });
  expect(organizer.ok()).toBeTruthy();
  await context.setOffline(false);
  await expect(unsent(page)).toContainText('Recorded: 9-15');
  await expect(unsent(page)).toContainText('Ask the organizer to change it.');
  await unsent(page).getByRole('button', { name: 'Keep the recorded score' }).click();
  await expect(unsent(page)).toHaveCount(0);
  expect(await serverScore(request, id)()).toEqual([9, 15]);
});

test('"Open event" opens the folded section that holds the match', async ({ page, request }) => {
  // Four matches on two courts: a player whose match waits for a court finds it under "Later".
  const players = Array.from({ length: 16 }, (_, i) => `Player ${i + 1}`);
  const { id } = await createTournament(request, 'gp', `Outbox later ${stamp()}`, {
    player_names: players,
  });
  await patchTvSettings(request, id, { allow_player_scoring: true });
  const headers = await adminHeaders(request);
  const secrets = (
    await (await request.get(`/api/tournaments/${id}/player-secrets`, { headers })).json()
  ).players as Record<string, Secret>;
  const groups = (await (await request.get(`/api/tournaments/${id}/gp/groups`)).json()) as {
    matches: Record<string, (Match & { on_court: boolean })[]>;
  };
  const queued = Object.values(groups.matches)
    .flat()
    .find((m) => !m.on_court)!;
  await signIn(page, request, secrets[queued.team1_ids[0]!]!);
  await page.route('**/gp/record-group', (route) => route.abort());
  await page.goto(`/player/matches/tournament/${id}`);
  const later = page.getByTestId('event-later');
  await playerScore(page, 6, 3, later);
  await expect(unsent(page)).toBeVisible();
  await later.getByRole('button', { name: 'Later' }).click();
  await openEvent(page);
  await expect(unsent(page)).toBeVisible();
  await expect(banner(page)).toHaveCount(0);
});

test('a Wi-Fi login page is not taken for success', async ({ page, request }) => {
  const { id } = await workspace(page, request, 'Outbox captive');
  await page.route(RECORD, (route) =>
    route.fulfill({ status: 200, contentType: 'text/html', body: '<html>Sign in</html>' }),
  );
  await quickScore(page, 15, 9);
  await expect(unsent(page)).toContainText('Not sent yet: 15-9');
  await page.unroute(RECORD);
  await unsent(page).getByRole('button', { name: 'Send now' }).click();
  await expect.poll(serverScore(request, id)).toEqual([15, 9]);
});

// ---- Chunks that cannot be loaded ---------------------------------------------------------------

test.describe('a chunk that cannot be loaded', () => {
  // The service worker would serve the shell chunks from its cache.
  test.use({ serviceWorkers: 'block' });

  // The Events page: not loaded or preloaded by the Player Hub until its link is used.
  const EVENTS_CHUNK = '**/admin-assets/EventsPage-*.js';
  const eventsLink = (page: Page) =>
    page.getByRole('navigation', { name: 'Pages' }).getByRole('link', { name: 'Events' });
  const bootId = (page: Page) => page.evaluate(() => window.__bootId);

  test('a failed background preload offline leaves the page and its unsent score', async ({
    page,
    context,
    request,
  }) => {
    await eventPage(page, request, 'Chunk preload');
    const boot = await bootId(page);
    await context.setOffline(true);
    const failed = page.waitForEvent('requestfailed', (r) => r.url().includes('/EventsPage-'));
    await eventsLink(page).hover();
    await failed;
    await playerScore(page, 14, 10);
    await expect(unsent(page)).toContainText('Not sent yet: 14-10');
    expect(await bootId(page)).toBe(boot);
    await context.setOffline(false);
    await eventsLink(page).click();
    await expect(page.getByRole('tab', { name: /^Live/ })).toBeVisible();
    expect(await bootId(page)).toBe(boot);
  });

  test('a stylesheet that failed offline is loaded with its page later', async ({
    page,
    context,
    request,
  }) => {
    // Logged in without opening an admin page, so its styles are not in the browser cache.
    const login = await request.post('/api/auth/login', {
      data: { username: 'admin', password: 'test-admin-2026' },
    });
    await page.addInitScript(
      (session) => {
        localStorage.setItem('padel-auth-token', session.access_token);
        localStorage.setItem('padel-auth-username', session.username);
        localStorage.setItem('padel-auth-role', session.role);
      },
      await login.json(),
    );
    await page.goto('/events');
    await expect(page.getByRole('tab', { name: /^Live/ })).toBeVisible();
    const admin = page
      .getByRole('navigation', { name: 'Pages' })
      .getByRole('link', { name: 'Admin' });
    await context.setOffline(true);
    const failed = page.waitForEvent('requestfailed', (r) =>
      /\/TournamentsHub-.*\.css$/.test(r.url()),
    );
    await admin.hover();
    await failed;
    await context.setOffline(false);
    await admin.click();
    await expect
      .poll(() =>
        page.evaluate(() =>
          [...document.styleSheets].some(
            (sheet) => sheet.href?.includes('/TournamentsHub-') && sheet.cssRules.length > 0,
          ),
        ),
      )
      .toBe(true);
  });

  test('a missing chunk reloads once while the server answers', async ({ page }) => {
    let loads = 0;
    page.on('load', () => loads++);
    await page.route(EVENTS_CHUNK, (route) => route.fulfill({ status: 404 }));
    await page.goto('/player');
    const boot = await bootId(page);
    await eventsLink(page).hover();
    await expect.poll(() => loads).toBe(2);
    expect(await bootId(page)).not.toBe(boot);
    const failed = page.waitForEvent('requestfailed', (r) => r.url().includes('/EventsPage-'));
    const answered = page.waitForResponse((r) => r.url().includes('/EventsPage-'));
    await eventsLink(page).hover();
    await Promise.race([failed, answered]);
    await page.waitForTimeout(1000);
    expect(loads).toBe(2);
  });

  test('a page opened offline shows the error screen and loads once online', async ({
    page,
    context,
  }) => {
    await page.goto('/player');
    await expect(page.getByRole('heading', { name: 'Player Hub' })).toBeVisible();
    const boot = await bootId(page);
    await context.setOffline(true);
    await eventsLink(page).click();
    await expect(page.getByRole('heading', { name: 'Something went wrong' })).toBeVisible();
    await expectFooter(page);
    await page.getByRole('button', { name: 'Reload' }).click();
    await expect(page.getByRole('alert')).toHaveText(
      'No connection. Check your network and try again.',
    );
    expect(await bootId(page)).toBe(boot);
    await context.setOffline(false);
    await page.getByRole('button', { name: 'Reload' }).click();
    await expect(page.getByRole('tab', { name: /^Live/ })).toBeVisible();
  });
});
