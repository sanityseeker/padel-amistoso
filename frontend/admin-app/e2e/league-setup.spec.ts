import { test, expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { adminHeaders, expectFooter, fillNames, loginAdmin } from './helpers';

// "Find your setup" of a Dynamic League: setting cards, a made-up league that shows what the
// pairing balance does, and a review. Nothing changes before "Use these values".

const sheet = (page: Page) => page.getByRole('dialog', { name: 'Find your setup' });
const openButton = (page: Page) => page.getByRole('button', { name: 'Find your setup' });
const example = (page: Page) => sheet(page).getByTestId('league-example');
const number = (page: Page, name: 'Players' | 'Teams' | 'Rounds') =>
  sheet(page).getByRole('textbox', { name, exact: true });

const radio = (page: Page, group: 'Sport' | 'Entries', name: string) =>
  page.getByRole('radiogroup', { name: group }).getByText(name, { exact: true }).click();

// Tennis "Individual" is singles; padel "Individual" has rotating partners.
async function leagueForm(
  page: Page,
  players = 'Ana\nBeto\nCarla\nDiego',
  sport: 'Padel' | 'Tennis' = 'Tennis',
) {
  await loginAdmin(page);
  await page.goto('/admin/new?type=league');
  await radio(page, 'Sport', sport);
  if (players) await fillNames(page, 'players', players);
}

async function pick(page: Page, card: string) {
  await sheet(page)
    .getByRole('button', { name: new RegExp(`^${card}`) })
    .click();
}

const review = (page: Page) => sheet(page).getByRole('button', { name: 'Review changes' }).click();
const use = (page: Page) => sheet(page).getByRole('button', { name: 'Use these values' }).click();
const names = (n: number) => Array.from({ length: n }, (_, i) => `P${i + 1}`).join('\n');
const slider = (scope: Page | Locator) =>
  scope.getByRole('slider', { name: 'Balance between new opponents and similar level' });
const asked = (page: Page, match: Record<string, number>) =>
  page.waitForRequest(
    (r) =>
      r.url().endsWith('/api/explain/league') &&
      Object.entries(match).every(([key, value]) => r.postDataJSON()[key] === value),
  );

test('cards, the live example, apply, undo and the created league', async ({ page }) => {
  await leagueForm(page);
  await openButton(page).click();
  for (const card of ['Balance between new opponents and similar level', 'Minimum participation'])
    await expect(sheet(page).getByRole('button', { name: new RegExp(`^${card}`) })).toBeVisible();

  // Four entries are under the limit of the example: it starts with 6 players and the form's rounds.
  const first = asked(page, { players: 6, rounds: 6, pairing_closeness: 25 });
  await pick(page, 'Balance between new opponents and similar level');
  await first;
  await expect(number(page, 'Players')).toHaveValue('6');
  await sheet(page).getByRole('button', { name: '8 players, 6 rounds' }).click();
  for (let i = 0; i < 10; i += 1) await slider(sheet(page)).press('ArrowRight');
  await expect(sheet(page).getByTestId('example-rematches')).toContainText('4.4');
  await expect(sheet(page).getByText('Average of 5 simulated leagues')).toBeVisible();
  await expect(sheet(page).getByTestId('example-season').getByRole('row')).toHaveCount(7);
  const next = asked(page, { players: 8, pairing_closeness: 80 });
  await slider(sheet(page)).press('ArrowRight');
  await next;

  await review(page);
  await expect(sheet(page).getByTestId('change-pairing_closeness')).toBeChecked();
  await expect(sheet(page).getByText('Now: 0. New: 80.')).toBeVisible();
  await use(page);
  await expect(sheet(page)).toHaveCount(0);
  await expect(openButton(page)).toBeFocused();
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '80');
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '0');

  await openButton(page).click();
  await pick(page, 'Balance between new opponents and similar level');
  await review(page);
  await use(page);
  await openButton(page).click();
  await pick(page, 'Minimum participation');
  const table = sheet(page).getByTestId('participation-example');
  // The strongest player missed rounds: below the minimum, at the bottom.
  await expect(table.getByRole('row').last()).toContainText('Too few matches');
  await review(page);
  await expect(
    sheet(page).getByText('If the most active player has 6 matches, the others need 3.'),
  ).toBeVisible();
  await expect(sheet(page).getByText('Changes after the start')).toBeVisible();
  await use(page);

  const sent = page.waitForRequest(
    (r) => r.url().endsWith('/api/tournaments/mexicano') && r.method() === 'POST',
  );
  await page.getByRole('button', { name: 'Create tournament', exact: true }).click();
  expect((await sent).postDataJSON().league_config).toMatchObject({
    pairing_closeness: 25,
    min_participation_pct: 50,
    win_points: 3,
    best_of: 3,
  });
});

test('the organizer changes the size of the example, never the form', async ({ page }) => {
  await leagueForm(page, names(11));
  await page.getByRole('textbox', { name: 'Rounds' }).fill('9');
  await openButton(page).click();
  const start = asked(page, { players: 11, rounds: 9 });
  await pick(page, 'Balance between new opponents and similar level');
  await start;
  await expect(number(page, 'Players')).toHaveValue('11');
  await expect(number(page, 'Rounds')).toHaveValue('9');
  await expect(sheet(page).getByTestId('example-season')).toContainText('No match: rest');
  await expect(sheet(page).getByRole('button', { pressed: true })).toHaveCount(0);

  const custom = asked(page, { players: 7, rounds: 12 });
  await number(page, 'Players').fill('7');
  await number(page, 'Rounds').fill('12');
  await custom;
  await expect(
    sheet(page).getByText('With 7 players, rematches start after round 7.'),
  ).toBeVisible();
  await expect(sheet(page).getByTestId('example-season').getByRole('row')).toHaveCount(13);

  // Out of range: a message, no request, and the last example stays.
  let requests = 0;
  page.on('request', (r) => {
    if (r.url().endsWith('/api/explain/league')) requests += 1;
  });
  await number(page, 'Players').fill('50');
  await expect(sheet(page).getByText('From 6 to 32')).toBeVisible();
  await page.waitForTimeout(600);
  expect(requests).toBe(0);
  await expect(sheet(page).getByTestId('example-season').getByRole('row')).toHaveCount(13);
  await number(page, 'Players').blur();
  await expect(number(page, 'Players')).toHaveValue('32');

  await page.keyboard.press('Escape');
  await expect(sheet(page)).toHaveCount(0);
  await expect(page.getByRole('textbox', { name: 'Rounds' })).toHaveValue('9');
  await expect(page.getByLabel(/^Players/)).toHaveValue(names(11));
});

test('a refused request keeps the last example', async ({ page }) => {
  let refuse = false;
  await page.route('**/api/explain/league', (route) =>
    refuse
      ? route.fulfill({ status: 429, json: { detail: 'Too many example requests.' } })
      : route.continue(),
  );
  await leagueForm(page, '');
  await openButton(page).click();
  await pick(page, 'Balance between new opponents and similar level');
  // No entries yet: 8 players, 6 rounds.
  await expect(number(page, 'Players')).toHaveValue('8');
  await expect(sheet(page).getByTestId('example-rematches')).toContainText('0.2');
  refuse = true;
  await slider(sheet(page)).press('ArrowRight');
  await expect(
    sheet(page).getByText('Too many example requests. Try again in a moment.'),
  ).toBeVisible();
  await expect(sheet(page).getByTestId('example-rematches')).toContainText('0.2');
});

test('a changed value stays unticked; usual values reset only the two settings', async ({
  page,
}) => {
  await leagueForm(page);
  await slider(page).press('ArrowRight');
  await page.getByRole('textbox', { name: 'Win', exact: true }).fill('5');
  await openButton(page).click();
  await pick(page, 'Balance between new opponents and similar level');
  await slider(sheet(page)).press('ArrowRight');
  await review(page);
  await expect(sheet(page).getByTestId('change-pairing_closeness')).not.toBeChecked();
  await expect(sheet(page).getByText('You changed this')).toHaveCount(1);
  await page.keyboard.press('Escape');
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '25');

  await openButton(page).click();
  await sheet(page).getByRole('button', { name: 'Back to usual values' }).click();
  await expect(sheet(page).getByTestId('change-pairing_closeness')).toBeChecked();
  await use(page);
  await expect(slider(page)).toHaveAttribute('aria-valuenow', '0');
  await expect(page.getByRole('textbox', { name: 'Win', exact: true })).toHaveValue('5');
  await expectFooter(page);
});

test('rotating partners: the settings that apply to them, apply and undo', async ({ page }) => {
  await leagueForm(page, '', 'Padel');
  await openButton(page).click();
  const card = (name: string) => sheet(page).getByRole('button', { name: new RegExp(`^${name}`) });
  await expect(card('Balance between')).toHaveCount(0);
  await expect(card('Minimum participation')).toBeVisible();
  await pick(page, 'Skill gap limit');
  await review(page);
  await expect(sheet(page).getByText('Now: No limit. New: 1.')).toBeVisible();
  await use(page);
  await openButton(page).click();
  await pick(page, 'Teammate repeat weight');
  await review(page);
  await use(page);
  await page.getByRole('button', { name: 'Advanced settings' }).click();
  const gap = page.getByRole('textbox', { name: 'Skill gap limit' });
  const repeat = page.getByRole('textbox', { name: 'Teammate repeat weight' });
  await expect(gap).toHaveValue('1');
  await expect(repeat).toHaveValue('3');
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(repeat).toHaveValue('2');
  await expect(gap).toHaveValue('1');
  await openButton(page).click();
  await sheet(page).getByRole('button', { name: 'Back to usual values' }).click();
  await use(page);
  await expect(gap).toHaveValue('');

  // Fixed pairs have the balance instead of the weights.
  await radio(page, 'Entries', 'Team');
  await openButton(page).click();
  await expect(card('Skill gap limit')).toHaveCount(0);
  await pick(page, 'Balance between');
  await expect(number(page, 'Teams')).toBeVisible();
});

async function runningLeague(
  page: Page,
  request: APIRequestContext,
  extra: Record<string, unknown>,
) {
  const headers = await adminHeaders(request);
  const created = await request.post('/api/tournaments/mexicano', {
    headers,
    data: {
      name: `Setup league ${Date.now()}`,
      league: true,
      player_names: names(8).split('\n'),
      num_rounds: 6,
      ...extra,
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const { id } = await created.json();
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: 'Tournament settings' });
  await drawer.getByRole('tab', { name: 'Pairing' }).click();
  const status = async () =>
    (await request.get(`/api/tournaments/${id}/mex/status`, { headers })).json();
  return { drawer, status };
}

test('settings of a running league, rotating partners: Save decides', async ({ page, request }) => {
  const { drawer, status } = await runningLeague(page, request, { sport: 'padel' });
  const open = drawer.getByRole('button', { name: 'Find your setup' });
  await expect(open).toHaveCount(1);
  await open.click();
  // The minimum participation is fixed once the league exists.
  await expect(sheet(page).getByRole('button', { name: /^Teammate repeat/ })).toBeVisible();
  await expect(sheet(page).getByRole('button', { name: /^Minimum/ })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(sheet(page)).toHaveCount(0);
  await expect(drawer).toBeVisible();
  await open.click();
  await pick(page, 'Skill gap limit');
  await review(page);
  await use(page);
  const gap = drawer.getByRole('textbox', { name: 'Skill gap limit' });
  await expect(gap).toHaveValue('1');
  await drawer.getByRole('button', { name: 'Undo' }).click();
  await expect(gap).toHaveValue('');
  await open.click();
  await pick(page, 'Teammate repeat weight');
  await review(page);
  await use(page);
  expect((await status()).teammate_repeat_weight).toBe(2);
  await drawer.getByRole('button', { name: 'Save settings' }).click();
  await expect.poll(async () => (await status()).teammate_repeat_weight).toBe(3);
});

test('settings of a running league, singles: the balance saves at once, with undo', async ({
  page,
  request,
}) => {
  const { drawer, status } = await runningLeague(page, request, {
    sport: 'tennis',
    team_mode: true,
  });
  const open = drawer.getByRole('button', { name: 'Find your setup' });
  const closeness = async () => (await status()).league_config.pairing_closeness;
  await expect(open).toHaveCount(1);
  await open.click();
  await expect(sheet(page).getByRole('button', { name: /^Minimum/ })).toHaveCount(0);
  await pick(page, 'Balance between');
  await expect(number(page, 'Players')).toHaveValue('8');
  await review(page);
  await use(page);
  await expect.poll(closeness).toBe(25);
  await expect(slider(drawer)).toHaveAttribute('aria-valuenow', '25');
  await drawer.getByRole('button', { name: 'Undo' }).click();
  await expect.poll(closeness).toBe(0);
});

test('keyboard only, and 320 px without sideways scroll', async ({ page }) => {
  await leagueForm(page);
  await page.setViewportSize({ width: 320, height: 720 });
  const fits = async () => {
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBeTruthy();
    expect(
      await sheet(page).evaluate((el) =>
        [el, ...el.querySelectorAll('*')].every((node) => {
          const box = node.getBoundingClientRect();
          return box.width <= 1 || (box.left >= -1 && box.right <= window.innerWidth + 1);
        }),
      ),
    ).toBeTruthy();
  };
  const tabTo = async (target: Locator) => {
    for (let i = 0; i < 30; i += 1) {
      if (await target.evaluate((el) => el === document.activeElement)) return;
      await page.keyboard.press('Tab');
    }
    await expect(target).toBeFocused();
  };
  await openButton(page).focus();
  await page.keyboard.press('Enter');
  await expect(sheet(page)).toBeVisible();
  await fits();
  await tabTo(
    sheet(page).getByRole('button', { name: /^Balance between new opponents and similar level/ }),
  );
  await page.keyboard.press('Enter');
  await expect(
    sheet(page).getByRole('heading', { name: 'Balance between new opponents and similar level' }),
  ).toBeFocused();
  await expect(example(page).getByTestId('example-season')).toBeVisible();
  await fits();
  await tabTo(sheet(page).getByRole('button', { name: 'Review changes' }));
  await page.keyboard.press('Enter');
  await fits();
  await tabTo(sheet(page).getByRole('button', { name: 'Use these values' }));
  await page.keyboard.press('Enter');
  await expect(openButton(page)).toBeFocused();
});
