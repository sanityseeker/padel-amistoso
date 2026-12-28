import { test, expect, type Locator, type Page } from '@playwright/test';
import { createTournament, expectFooter, fillNames, loginAdmin, openTournament } from './helpers';

// "Find your setup": setting cards next to the Mexicano settings, in the create form and in the
// settings drawer. Nothing changes before "Use these values".

const sheet = (page: Page) => page.getByRole('dialog', { name: 'Find your setup' });
const openButton = (scope: Page | Locator) =>
  scope.getByRole('button', { name: 'Find your setup' });

async function createForm(page: Page, players = 'Ana\nBeto\nCarla\nDiego') {
  await loginAdmin(page);
  await page.goto('/admin/new?type=mexicano');
  await fillNames(page, 'players', players);
}

async function pick(page: Page, card: string) {
  await sheet(page)
    .getByRole('button', { name: new RegExp(`^${card}`) })
    .click();
}

const review = (page: Page) => sheet(page).getByRole('button', { name: 'Review changes' }).click();
const use = (page: Page) => sheet(page).getByRole('button', { name: 'Use these values' }).click();

async function advanced(page: Page) {
  await page.getByRole('button', { name: 'Advanced settings' }).click();
  return {
    bonus: page.getByRole('textbox', { name: 'Win bonus' }),
    discount: page.getByRole('textbox', { name: 'Loss discount' }),
    gap: page.getByRole('textbox', { name: 'Skill gap limit' }),
  };
}

test('create form: the example, a slider, apply and undo', async ({ page }) => {
  let created = 0;
  page.on('request', (r) => {
    if (r.method() === 'POST' && r.url().endsWith('/api/tournaments/mexicano')) created += 1;
  });
  await createForm(page);
  // Found without opening "Advanced settings".
  await expect(openButton(page)).toBeVisible();
  await openButton(page).click();
  await expect(sheet(page).getByText('Select what to change')).toBeVisible();
  await pick(page, 'Win bonus and loss discount');
  const suggested = sheet(page).getByTestId('example-suggested');
  await expect(suggested.getByRole('row', { name: /Elena/ })).toBeVisible();
  await expect(
    sheet(page).getByText('Elena has more wins and now ranks above Beto.'),
  ).toBeVisible();
  const reason = sheet(page).getByText(/^Winners get/);
  await expect(reason).toHaveText('Winners get 2 extra points. Losers keep 90% of their points.');
  const asked = page.waitForRequest(
    (r) => r.url().endsWith('/api/explain/mexicano') && r.postDataJSON().win_bonus === 3,
  );
  await sheet(page).getByRole('slider', { name: 'Win bonus' }).press('ArrowRight');
  await asked;
  await expect(reason).toContainText('3 extra points');

  await review(page);
  await expect(sheet(page).getByTestId('change-win_bonus')).toBeChecked();
  await expect(sheet(page).getByTestId('change-loss_discount')).toBeChecked();
  await expect(sheet(page).getByText('Now: 0. New: 3.')).toBeVisible();
  // A new tournament has no saved scores.
  await expect(sheet(page).getByText('Saved scores do not change.')).toHaveCount(0);
  await use(page);
  await expect(sheet(page)).toHaveCount(0);
  await expect(openButton(page)).toBeFocused();
  const fields = await advanced(page);
  await expect(fields.bonus).toHaveValue('3');
  await expect(fields.discount).toHaveValue('0.9');
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(fields.bonus).toHaveValue('0');
  await expect(fields.discount).toHaveValue('1');
  // The button stays when the settings are open, and there is only one.
  await expect(openButton(page)).toHaveCount(1);
  await expect(page).toHaveURL(/\/admin\/new/);
  expect(created).toBe(0);
  await expectFooter(page);
});

test('a changed value stays unticked, and leaving changes nothing', async ({ page }) => {
  await createForm(page);
  const fields = await advanced(page);
  await fields.bonus.fill('5');
  await openButton(page).click();
  await pick(page, 'Win bonus and loss discount');
  await review(page);
  await expect(sheet(page).getByTestId('change-win_bonus')).not.toBeChecked();
  await expect(sheet(page).getByText('You changed this')).toHaveCount(1);
  await page.keyboard.press('Escape');
  await expect(sheet(page)).toHaveCount(0);
  await expect(fields.bonus).toHaveValue('5');
  await expect(fields.discount).toHaveValue('1');

  await openButton(page).click();
  await pick(page, 'Win bonus and loss discount');
  await review(page);
  await use(page);
  await expect(fields.bonus).toHaveValue('5');
  await expect(fields.discount).toHaveValue('0.9');

  // Back to the usual values goes through the same review.
  await openButton(page).click();
  await sheet(page).getByRole('button', { name: 'Back to usual values' }).click();
  await expect(sheet(page).getByTestId('change-win_bonus')).toBeChecked();
  await expect(sheet(page).getByTestId('change-loss_discount')).toBeChecked();
  await use(page);
  await expect(fields.bonus).toHaveValue('0');
  await expect(fields.discount).toHaveValue('1');
  await openButton(page).click();
  await sheet(page).getByRole('button', { name: 'Back to usual values' }).click();
  await expect(sheet(page).getByText('These values are already set.')).toBeVisible();
});

test('the skill gap follows the points, and shorter matches change points and rounds', async ({
  page,
}) => {
  await createForm(page);
  await page.getByRole('textbox', { name: 'Points per match' }).fill('24');
  await openButton(page).click();
  await pick(page, 'Skill gap limit and teammate repeat weight');
  await expect(sheet(page).getByRole('slider', { name: 'Skill gap limit' })).toHaveAttribute(
    'aria-valuetext',
    '36',
  );
  await expect(sheet(page).getByTestId('example-suggested')).toContainText('Partner difference');
  await review(page);
  await expect(sheet(page).getByText('Now: No limit. New: 36.')).toBeVisible();
  await use(page);
  const fields = await advanced(page);
  await expect(fields.gap).toHaveValue('36');
  await expect(page.getByRole('textbox', { name: 'Teammate repeat weight' })).toHaveValue('3');
  await expect(page.getByRole('textbox', { name: 'Balance tolerance' })).toHaveValue('0.2');

  await page.getByRole('textbox', { name: 'Points per match' }).fill('32');
  await openButton(page).click();
  await pick(page, 'Points per match and rounds');
  await review(page);
  await use(page);
  await expect(page.getByRole('textbox', { name: 'Points per match' })).toHaveValue('24');
  await expect(page.getByRole('textbox', { name: 'Rounds' })).toHaveValue('8');
});

test('too many players suggests rounds with equal rests', async ({ page }) => {
  await createForm(page, 'A\nB\nC\nD\nE\nF\nG\nH\nI\nJ');
  await openButton(page).click();
  await pick(page, 'Rounds');
  await expect(sheet(page).getByTestId('example-usual')).toContainText(
    'Rests for each player: 1–2',
  );
  await expect(sheet(page).getByTestId('example-suggested')).toContainText('Rounds: 5');
  await review(page);
  await use(page);
  await expect(page.getByRole('textbox', { name: 'Rounds' })).toHaveValue('5');

  // Nobody rests with eight players on two courts.
  await page.getByLabel(/^Players/).fill('A\nB\nC\nD\nE\nF\nG\nH');
  await openButton(page).click();
  await pick(page, 'Rounds');
  await expect(sheet(page).getByText('No player rests.')).toBeVisible();
  await expect(sheet(page).getByRole('button', { name: 'Review changes' })).toHaveCount(0);
  await page.keyboard.press('Escape');

  await page.getByLabel(/^Players/).fill('');
  await openButton(page).click();
  await pick(page, 'Rounds');
  await expect(sheet(page).getByText('Enter the players first.')).toBeVisible();
});

test('without the example the suggested values can still be used', async ({ page }) => {
  await page.route('**/api/explain/mexicano', (route) => route.fulfill({ status: 500, body: '' }));
  await createForm(page);
  await openButton(page).click();
  await pick(page, 'Rival strength');
  await expect(
    sheet(page).getByText('The example is not available. You can still use the suggested values.'),
  ).toBeVisible();
  await review(page);
  await use(page);
  await advanced(page);
  await expect(page.getByRole('textbox', { name: 'Rival strength' })).toHaveValue('0.5');
  await expect(page.getByRole('textbox', { name: 'Matches before strength counts' })).toHaveValue(
    '2',
  );
});

test('keyboard only', async ({ page }) => {
  await createForm(page);
  await openButton(page).focus();
  await page.keyboard.press('Enter');
  await expect(sheet(page)).toBeVisible();
  const tabTo = async (target: Locator) => {
    for (let i = 0; i < 20; i += 1) {
      if (await target.evaluate((el) => el === document.activeElement)) return;
      await page.keyboard.press('Tab');
    }
    await expect(target).toBeFocused();
  };
  await tabTo(sheet(page).getByRole('button', { name: /^Win bonus and loss discount/ }));
  await page.keyboard.press('Enter');
  await expect(
    sheet(page).getByRole('heading', { name: 'Win bonus and loss discount' }),
  ).toBeFocused();
  await tabTo(sheet(page).getByRole('slider', { name: 'Win bonus' }));
  await page.keyboard.press('ArrowRight');
  await tabTo(sheet(page).getByRole('button', { name: 'Review changes' }));
  await page.keyboard.press('Enter');
  await tabTo(sheet(page).getByTestId('change-loss_discount'));
  await page.keyboard.press('Space');
  await tabTo(sheet(page).getByRole('button', { name: 'Use these values' }));
  await page.keyboard.press('Enter');
  await expect(openButton(page)).toBeFocused();
  const fields = await advanced(page);
  await expect(fields.bonus).toHaveValue('3');
  await expect(fields.discount).toHaveValue('1');
});

test('settings drawer: the form is filled, Save still decides, Esc closes the sheet only', async ({
  page,
  request,
}) => {
  const name = `Setup ${Date.now()}`;
  const { id, headers } = await createTournament(request, 'mex', name, { win_bonus: 5 });
  const saved: unknown[] = [];
  page.on('request', (r) => {
    if (r.method() === 'PATCH') saved.push(r.url());
  });
  await openTournament(page, id, name);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: 'Tournament settings' });
  await drawer.getByRole('tab', { name: 'Courts and pairing' }).click();
  await openButton(drawer).click();
  // Points per match cannot be edited here, so "Points per match and rounds" is not offered.
  await expect(sheet(page).getByRole('button', { name: /^Rounds/ })).toBeVisible();
  await expect(
    sheet(page).getByRole('button', { name: /^Points per match and rounds/ }),
  ).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(sheet(page)).toHaveCount(0);
  await expect(drawer).toBeVisible();
  await expect(openButton(drawer)).toBeFocused();

  await openButton(drawer).click();
  await pick(page, 'Skill gap limit');
  // 24 points per match.
  await expect(sheet(page).getByRole('slider', { name: 'Skill gap limit' })).toHaveAttribute(
    'aria-valuetext',
    '36',
  );
  await sheet(page).getByRole('button', { name: 'Back', exact: true }).click();
  await pick(page, 'Win bonus and loss discount');
  await review(page);
  await expect(sheet(page).getByTestId('change-win_bonus')).not.toBeChecked();
  await expect(sheet(page).getByText('Saved scores do not change.')).toBeVisible();
  await use(page);
  await expect(drawer.getByRole('textbox', { name: 'Win bonus' })).toHaveValue('5');
  await expect(drawer.getByRole('textbox', { name: 'Loss discount' })).toHaveValue('0.9');
  // Undo is inside the drawer, where the keyboard can reach it.
  await drawer.getByRole('button', { name: 'Undo' }).press('Enter');
  await expect(drawer.getByRole('textbox', { name: 'Loss discount' })).toHaveValue('1');
  await expect(openButton(drawer)).toBeFocused();
  await drawer.getByRole('textbox', { name: 'Loss discount' }).fill('0.9');
  expect(saved).toHaveLength(0);
  await drawer.getByRole('button', { name: 'Save Mexicano settings' }).click();
  await expect
    .poll(async () => {
      const status = await request.get(`/api/tournaments/${id}/mex/status`, { headers });
      return (await status.json()).loss_discount;
    })
    .toBe(0.9);
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);
});

test('fits a 390 px phone at every step', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await createForm(page, 'A\nB\nC\nD\nE\nF\nG\nH\nI\nJ');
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
  await openButton(page).click();
  await expect(sheet(page).getByText('Select what to change')).toBeVisible();
  await fits();
  for (const card of [
    'Skill gap limit',
    'Win bonus and loss discount',
    'Rival strength',
    'Rounds',
    'Points per match and rounds',
  ]) {
    await pick(page, card);
    // "Points per match and rounds" has sliders only.
    if (card !== 'Points per match and rounds')
      await expect(sheet(page).getByTestId('example-suggested')).toBeVisible();
    await fits();
    await review(page);
    await fits();
    await sheet(page).getByRole('button', { name: 'Back', exact: true }).click();
    await sheet(page).getByRole('button', { name: 'Back', exact: true }).click();
  }
});
