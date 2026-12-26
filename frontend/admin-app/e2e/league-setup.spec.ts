import { test, expect, type Locator, type Page } from '@playwright/test';
import { expectFooter, fillNames, loginAdmin } from './helpers';

// "Find your setup" of a Dynamic League: situation cards, a made-up league that shows what the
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
  for (const card of [
    'Meet many opponents',
    'Closer matches, few rematches',
    'Close matches first',
    'Some players miss rounds',
  ])
    await expect(sheet(page).getByRole('button', { name: new RegExp(`^${card}`) })).toBeVisible();

  // Four entries are under the limit of the example: it starts with 6 players and the form's rounds.
  const first = asked(page, { players: 6, rounds: 6, pairing_closeness: 75 });
  await pick(page, 'Close matches first');
  await first;
  await expect(number(page, 'Players')).toHaveValue('6');
  await sheet(page).getByRole('button', { name: '8 players, 6 rounds' }).click();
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
  await pick(page, 'Closer matches');
  await review(page);
  await use(page);
  await openButton(page).click();
  await pick(page, 'Some players miss rounds');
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
  await pick(page, 'Meet many opponents');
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
  await pick(page, 'Meet many opponents');
  // No entries yet: 8 players, 6 rounds.
  await expect(number(page, 'Players')).toHaveValue('8');
  await expect(sheet(page).getByTestId('example-rematches')).toContainText('0.0');
  refuse = true;
  await slider(sheet(page)).press('ArrowRight');
  await expect(
    sheet(page).getByText('Too many example requests. Try again in a moment.'),
  ).toBeVisible();
  await expect(sheet(page).getByTestId('example-rematches')).toContainText('0.0');
});

test('a changed value stays unticked; usual values reset only the two settings', async ({
  page,
}) => {
  await leagueForm(page);
  await slider(page).press('ArrowRight');
  await page.getByRole('textbox', { name: 'Win', exact: true }).fill('5');
  await openButton(page).click();
  await pick(page, 'Close matches first');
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

test('rotating partners: no button, the example sits next to the setting', async ({ page }) => {
  await leagueForm(page, '', 'Padel');
  await expect(openButton(page)).toHaveCount(0);
  const table = page.getByTestId('participation-example');
  await expect(table.getByRole('row').nth(1)).not.toContainText('Too few matches');
  await page.getByRole('textbox', { name: 'Minimum participation (%)' }).fill('50');
  await expect(table.getByRole('row').last()).toContainText('Too few matches');
  // Fixed pairs have the button and no table next to the setting.
  await radio(page, 'Entries', 'Team');
  await expect(openButton(page)).toBeVisible();
  await expect(table).toHaveCount(0);
  await openButton(page).click();
  await pick(page, 'Meet many opponents');
  await expect(number(page, 'Teams')).toBeVisible();
  await page.keyboard.press('Escape');
  // Tennis "Team" is 2 v 2 with rotating partners.
  await radio(page, 'Sport', 'Tennis');
  await expect(openButton(page)).toHaveCount(0);
  await expect(table).toBeVisible();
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
  await tabTo(sheet(page).getByRole('button', { name: /^Close matches first/ }));
  await page.keyboard.press('Enter');
  await expect(sheet(page).getByRole('heading', { name: 'Close matches first' })).toBeFocused();
  await expect(example(page).getByTestId('example-season')).toBeVisible();
  await fits();
  await tabTo(sheet(page).getByRole('button', { name: 'Review changes' }));
  await page.keyboard.press('Enter');
  await fits();
  await tabTo(sheet(page).getByRole('button', { name: 'Use these values' }));
  await page.keyboard.press('Enter');
  await expect(openButton(page)).toBeFocused();
});
