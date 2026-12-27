import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { adminHeaders, chooseLanguage, expectFooter, fillNames, loginAdmin } from './helpers';

// The Pozo tile of /admin/new: defaults, the computed lines, and what is sent to the server.

const players = (n: number) => Array.from({ length: n }, (_, i) => `P${i + 1}`).join('\n');
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };

const interval = (page: Page) => page.getByLabel(/^New partners every/);
const line = (page: Page) => page.getByTestId('pozo-partners');
const summary = (page: Page) => page.getByTestId('pozo-summary').filter({ visible: true });
const create = (page: Page) =>
  page.getByRole('button', { name: 'Create tournament', exact: true }).click();
const shape = (page: Page) => page.getByRole('radiogroup', { name: 'Singles or doubles' });
const radio = (page: Page, group: 'Sport' | 'Entries' | 'Singles or doubles', name: string) =>
  page.getByRole('radiogroup', { name: group }).getByText(name, { exact: true }).click();
const fitsWidth = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);

async function pozoForm(page: Page, names = players(8), courts?: string) {
  await loginAdmin(page);
  await page.goto('/admin/new?type=pozo');
  await expect(page.getByRole('radio', { name: 'Pozo (ladder)' })).toBeChecked();
  if (names) await fillNames(page, 'players', names);
  if (courts !== undefined) await fillNames(page, 'courts', courts);
}

async function submit(page: Page) {
  const sent = page.waitForRequest(
    (r) => r.url().endsWith('/api/tournaments/pozo') && r.method() === 'POST',
  );
  await create(page);
  const body = (await sent).postDataJSON();
  await expect(page).toHaveURL(/\/admin\/t\/[^/]+$/);
  return { body, id: page.url().split('/').pop()! };
}

for (const [device, viewport] of [
  ['a phone', PHONE],
  ['a desktop', DESKTOP],
] as const) {
  test(`pozo: name, players and courts are enough on ${device}`, async ({ page, request }) => {
    const errors: string[] = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.setViewportSize(viewport);
    await pozoForm(page);
    const name = `Pozo ${device} ${Date.now()}`;
    await page.getByLabel('Tournament name').fill(name);
    await expect(page.getByLabel(/^Rounds/)).toHaveValue('8');
    await expect(interval(page)).toHaveValue('1');
    await expect(page.getByLabel('Minutes per match')).toHaveValue('15');
    await expect(line(page)).toHaveText('New partners in every round from round 2.');
    await expect(summary(page)).toContainText('8 play, 0 rest each round');
    await expect(summary(page)).toContainText('about 2 h 40 min');
    await expect(page.getByText('The first court is the top court.')).toBeVisible();
    // The strength of a player has no use: the first round is drawn at random.
    await expect(page.getByRole('radiogroup', { name: 'Seeding' })).toHaveCount(0);
    await expect(page.getByRole('switch', { name: 'Assign courts' })).toHaveCount(0);
    expect(await fitsWidth(page)).toBe(true);

    const { body, id } = await submit(page);
    expect(body).toMatchObject({
      name,
      sport: 'padel',
      team_mode: false,
      unit: 'games',
      num_rounds: 8,
      shuffle_every: 1,
      round_timer_minutes: 15,
      time_limit_minutes: null,
      court_names: ['Court 1', 'Court 2'],
      community_id: 'open',
    });
    expect(body.player_names).toHaveLength(8);
    expect(body).not.toHaveProperty('seeding');
    expect(body.teams).toBeUndefined();

    const status = await (await request.get(`/api/tournaments/${id}/pozo/status`)).json();
    expect(status).toMatchObject({ num_rounds: 8, shuffle_every: 1, current_round: 0 });
    await expect(page.getByRole('heading', { name })).toBeVisible();
    await expect(page.getByRole('heading', { name })).toHaveAttribute('title', /^Pozo \(ladder\)/);
    await expectFooter(page);
    expect(errors).toEqual([]);
  });
}

// The ladder has its own spec; the generic parts of the workspace must hold up in every phase.
test('pozo: the workspace shows a running event without errors', async ({ page, request }) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await pozoForm(page);
  const { id } = await submit(page);
  const headers = await adminHeaders(request);
  const post = async (path: string, data: object = {}) => {
    const r = await request.post(`/api/tournaments/${id}/pozo/${path}`, { headers, data });
    expect(r.ok(), `${path}: ${await r.text()}`).toBeTruthy();
  };
  await post('next-round', { expected_round: 0 });
  await page.reload();
  const cards = page.locator('[data-match-id]');
  await expect(cards).toHaveCount(2);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const settings = page.getByRole('dialog', { name: 'Tournament settings' });
  for (const tab of ['Scoring', 'TV screen', 'Courts and rounds']) {
    await settings.getByRole('tab', { name: tab, exact: true }).click();
    await expect(settings.getByRole('tabpanel')).toBeVisible();
  }
  await page.keyboard.press('Escape');

  const matches = await (await request.get(`/api/tournaments/${id}/pozo/matches`)).json();
  for (const m of matches.current_matches as { id: string }[])
    await post('record', { match_id: m.id, score1: 4, score2: 2 });
  await post('end');
  await post('finish');
  await page.reload();
  await page.getByText('All matches', { exact: true }).click();
  await expect(cards).toHaveCount(2);
  expect(errors).toEqual([]);
});

test('pozo: the partner interval says in which rounds pairs change', async ({ page }) => {
  await pozoForm(page);
  await interval(page).fill('3');
  await expect(line(page)).toHaveText('New partners in rounds 4 and 7.');
  await interval(page).fill('5');
  await expect(line(page)).toHaveText('New partners in round 6.');
  // An interval that never comes is accepted, and the line says what happens.
  for (const never of ['10', '0']) {
    await interval(page).fill(never);
    await expect(line(page)).toHaveText('Partners stay the same for the whole event.');
  }
  await interval(page).fill('3');
  await page.getByRole('switch', { name: 'Rolling rounds' }).check();
  await expect(page.getByLabel(/^Rounds/)).toBeDisabled();
  await expect(line(page)).toHaveText('New partners in rounds 4, 7, 10 and so on.');

  await page.getByLabel('Minutes per match').fill('');
  await page
    .getByRole('radiogroup', { name: 'Score in' })
    .getByText('Points', { exact: true })
    .click();
  await page.getByRole('button', { name: 'More options' }).click();
  await page.getByLabel('Total time (minutes)').fill('120');
  await expect(summary(page)).toContainText('about 2 h');
  const { body } = await submit(page);
  expect(body).toMatchObject({
    num_rounds: 0,
    shuffle_every: 3,
    unit: 'points',
    round_timer_minutes: null,
    time_limit_minutes: 120,
  });
});

test('pozo: an interval of 10 is sent as it is', async ({ page }) => {
  await pozoForm(page);
  await interval(page).fill('10');
  const { body } = await submit(page);
  expect(body).toMatchObject({ num_rounds: 8, shuffle_every: 10 });
});

test('pozo: who rests, and a warning above four', async ({ page }) => {
  await pozoForm(page, players(14), 'Centre\nSide\nBack');
  await expect(summary(page)).toContainText('12 play, 2 rest each round');
  await expect(summary(page)).not.toContainText('More than 4');
  await fillNames(page, 'courts', 'Centre\nSide');
  await expect(summary(page)).toContainText('8 play, 6 rest each round');
  await expect(summary(page)).toContainText('More than 4 players rest each round. Add a court.');
});

test('pozo: fixed teams have no partner setting', async ({ page }) => {
  await pozoForm(page, '');
  await interval(page).fill('3');
  await radio(page, 'Entries', 'Team');
  await expect(interval(page)).toHaveCount(0);
  await expect(line(page)).toHaveCount(0);
  for (let team = 1; team <= 4; team += 1) {
    if (team > 2) await page.getByRole('button', { name: 'Add team' }).click();
    for (const slot of [1, 2])
      await page.getByLabel(`Team ${team}, player ${slot}`).fill(`T${team}${slot}`);
  }
  await expect(summary(page)).toContainText('8 play, 0 rest each round');
  const { body } = await submit(page);
  expect(body).toMatchObject({ team_mode: true, shuffle_every: 0 });
  expect(body.teams).toHaveLength(4);
  expect(body.player_names).toHaveLength(8);
});

test('pozo: tennis singles is 1 v 1', async ({ page }) => {
  await pozoForm(page, players(4));
  await radio(page, 'Sport', 'Tennis');
  // Doubles is the first choice, as in padel: four people are too few.
  await expect(shape(page).getByRole('radio', { name: 'Doubles' })).toBeChecked();
  await expect(
    page.getByRole('status').filter({ hasText: 'Add at least 8 players.' }),
  ).toBeVisible();
  await radio(page, 'Singles or doubles', 'Singles');
  await expect(page.getByRole('radiogroup', { name: 'Entries' })).toHaveCount(0);
  await expect(interval(page)).toHaveCount(0);
  await expect(summary(page)).toContainText('4 play, 0 rest each round');
  await expect(page.getByLabel('Tournament name')).toHaveValue(/^Tennis · Pozo · Singles · /);
  const { body } = await submit(page);
  expect(body).toMatchObject({ sport: 'tennis', team_mode: true, shuffle_every: 0 });
  expect(body.teams).toBeUndefined();
  expect(body.player_names).toHaveLength(4);
});

test('pozo: too few courts or players is said at the field and stops the submit', async ({
  page,
}) => {
  await page.setViewportSize(PHONE);
  await pozoForm(page, players(8), 'Only one');
  let posted = 0;
  page.on('request', (r) => {
    if (r.url().endsWith('/api/tournaments/pozo')) posted += 1;
  });
  const courts = page.getByRole('status').filter({ hasText: 'A Pozo needs at least 2 courts.' });
  await expect(courts).toBeVisible();
  await create(page);
  await expect(page.getByRole('alert')).toContainText('A Pozo needs at least 2 courts.');

  await fillNames(page, 'courts', 'One\nTwo');
  await expect(courts).toHaveCount(0);
  await fillNames(page, 'players', players(7));
  await expect(
    page.getByRole('status').filter({ hasText: 'Add at least 8 players.' }),
  ).toBeVisible();
  await create(page);
  await expect(page.getByRole('alert')).toContainText('Add at least 8 players.');
  expect(posted).toBe(0);
});

test('pozo: a finished event is repeated with a changed interval', async ({ page, request }) => {
  await page.setViewportSize(PHONE);
  const headers = await adminHeaders(request);
  const name = `Repeat ladder ${Date.now()}`;
  const created = await request.post('/api/tournaments/pozo', {
    headers,
    data: {
      name,
      player_names: players(8).split('\n'),
      court_names: ['Garden', 'Centre'],
      num_rounds: 6,
      shuffle_every: 2,
      unit: 'points',
      round_timer_minutes: 9,
      time_limit_minutes: 90,
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const id = (await created.json()).id as string;
  const post = async (path: string, data: object = {}) => {
    const r = await request.post(`/api/tournaments/${id}/pozo/${path}`, { headers, data });
    expect(r.ok(), `${path}: ${await r.text()}`).toBeTruthy();
  };
  await post('next-round', { expected_round: 0 });
  const matches = await (await request.get(`/api/tournaments/${id}/pozo/matches`)).json();
  for (const m of matches.current_matches as { id: string }[])
    await post('record', { match_id: m.id, score1: 16, score2: 9 });
  await post('finish');

  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await page.getByRole('menuitem', { name: 'Repeat event' }).click();
  await expect(page.getByRole('radio', { name: 'Pozo (ladder)' })).toBeChecked();
  await expect(page.getByLabel('Tournament name')).toHaveValue(name);
  await expect(page.getByLabel(/^Rounds/)).toHaveValue('6');
  await expect(interval(page)).toHaveValue('2');
  await expect(page.getByLabel('Minutes per match')).toHaveValue('9');
  await page.getByRole('button', { name: 'More options' }).click();
  await expect(page.getByLabel('Total time (minutes)')).toHaveValue('90');
  await interval(page).fill('3');
  await fillNames(page, 'players', players(8));
  const { body, id: copy } = await submit(page);
  expect(body).toMatchObject({
    court_names: ['Garden', 'Centre'],
    num_rounds: 6,
    shuffle_every: 3,
    unit: 'points',
    round_timer_minutes: 9,
    time_limit_minutes: 90,
  });
  expect(copy).not.toBe(id);
  const status = await (await request.get(`/api/tournaments/${copy}/pozo/status`)).json();
  expect(status).toMatchObject({ shuffle_every: 3, current_round: 0, unit: 'points' });
  expect(status.courts.map((c: { name: string }) => c.name)).toEqual(['Garden', 'Centre']);
});

/** Ten sign-ups, the first two of them a confirmed pair. */
async function lobbyWithPair(request: APIRequestContext) {
  const headers = await adminHeaders(request);
  const created = await request.post('/api/registrations', {
    headers,
    data: { name: `Ladder lobby ${Date.now()}`, partner_signup: true },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const id = (await created.json()).id as string;
  const names = players(10).split('\n');
  for (const [i, name] of names.entries()) {
    const r = await request.post(`/api/registrations/${id}/register`, {
      data: { player_name: name, ...(i < 2 ? { partner_name: names[1 - i] } : {}) },
    });
    expect(r.ok(), await r.text()).toBeTruthy();
  }
  return id;
}

for (const entries of ['Individual', 'Team'] as const) {
  test(`pozo: a lobby with a pair and singles is converted on a phone as ${entries}`, async ({
    page,
    request,
  }) => {
    const errors: string[] = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.setViewportSize(PHONE);
    const lobby = await lobbyWithPair(request);
    await loginAdmin(page);
    await page.goto(`/admin/new?from=${lobby}&type=group_playoff`);
    await page.getByRole('radio', { name: 'Pozo (ladder)' }).click();
    await expect(page.getByRole('radio', { name: 'Pozo (ladder)' })).toBeChecked();
    // The pair makes fixed teams the first choice.
    const mode = page.getByRole('radiogroup', { name: 'Entries' });
    await expect(mode.getByRole('radio', { name: 'Team' })).toBeChecked();
    if (entries === 'Individual') {
      await mode.getByText('Individual', { exact: true }).click();
      await expect(interval(page)).toHaveValue('1');
      await expect(summary(page)).toContainText('8 play, 2 rest each round');
    } else {
      await page.getByRole('button', { name: 'Auto pair' }).click();
      await expect(interval(page)).toHaveCount(0);
      await expect(summary(page)).toContainText('8 play, 2 rest each round');
    }
    // The first round is drawn at random: a strength would do nothing.
    await expect(page.getByText(/strength/i)).toHaveCount(0);
    expect(await fitsWidth(page)).toBe(true);
    await page.getByRole('button', { name: 'Convert to tournament', exact: true }).click();
    await expect(page).toHaveURL(/\/admin\/t\/[^/]+$/);

    const id = page.url().split('/').pop()!;
    const status = await (await request.get(`/api/tournaments/${id}/pozo/status`)).json();
    const names = (status.players as { name: string }[]).map((p) => p.name);
    if (entries === 'Individual') {
      expect(names.sort()).toEqual(players(10).split('\n').sort());
      expect(status).toMatchObject({ team_mode: false, shuffle_every: 1 });
    } else {
      expect(names).toHaveLength(5);
      expect(names).toContain('P1 & P2');
      expect(status).toMatchObject({ team_mode: true, shuffle_every: 0 });
    }
    await expect(
      page.getByTestId('action-bar').getByRole('button', { name: 'Start first round' }),
    ).toBeVisible();
    expect(errors).toEqual([]);
  });
}

for (const [language, tile, changes, rest, time] of [
  [
    'Español',
    'Pozo',
    'Nuevas parejas en las rondas 4 y 7.',
    'En cada ronda juegan 12 y descansan 2',
    'unas 2 h 40 min',
  ],
  [
    'Русский',
    'Лесенка',
    'Новые партнёры в раундах 4 и 7.',
    'В каждом раунде играют: 12, отдыхают: 2',
    'около 2 ч 40 мин',
  ],
] as const) {
  test(`pozo: the form in ${language} fits 320 px`, async ({ page }) => {
    await pozoForm(page, players(14), 'A\nB\nC');
    await interval(page).fill('3');
    await chooseLanguage(page, language);
    await page.setViewportSize({ width: 320, height: 700 });
    await expect(page.getByRole('radio', { name: tile })).toBeChecked();
    await expect(line(page)).toHaveText(changes);
    await expect(summary(page)).toContainText(rest);
    await expect(summary(page)).toContainText(time);
    expect(await fitsWidth(page)).toBe(true);
  });
}
