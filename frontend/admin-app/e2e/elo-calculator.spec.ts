import { test, expect, type Locator, type Page } from '@playwright/test';
import { createTournament, expectFooter, loginAdmin } from './helpers';

// The ELO calculator: in "About ELO ratings" of the Player Hub and in the public guide. It asks an
// anonymous endpoint and must never send a token.

const calculator = (scope: Page | Locator) => scope.getByTestId('elo-calculator');
const change = (scope: Page | Locator) => scope.getByTestId('elo-change');
const box = (scope: Page | Locator, name: string) => scope.getByRole('textbox', { name });

async function sets(scope: Locator, scores: [number, number][]) {
  for (const [i, [mine, theirs]] of scores.entries()) {
    await scope.getByTestId(`elo-set-${i + 1}-1`).fill(String(mine));
    await scope.getByTestId(`elo-set-${i + 1}-2`).fill(String(theirs));
  }
}

const asked = (page: Page) =>
  page.waitForRequest((r) => r.url().endsWith('/api/explain/elo') && r.method() === 'POST');

test('public guide: one score, one answer, without a login', async ({ page }) => {
  await page.goto('/admin/info#info-elo');
  const calc = calculator(page);
  await expect(calc).toBeVisible();
  await expect(change(calc)).toHaveCount(0);
  await calc.getByRole('radiogroup', { name: 'Match type' }).getByText('Singles').click();

  // Half a set, or an unfinished match, shows the reason and no result.
  await calc.getByTestId('elo-set-1-1').fill('6');
  await expect(calc.getByText('Enter a score for both sides.')).toBeVisible();
  await calc.getByTestId('elo-set-1-2').fill('2');
  await expect(calc.getByText('Enter the deciding set.')).toBeVisible();
  await expect(change(calc)).toHaveCount(0);

  const sent = asked(page);
  await sets(calc, [
    [6, 2],
    [6, 2],
  ]);
  expect((await sent).headers().authorization).toBeUndefined();
  await expect(change(calc)).toContainText('+');
  await box(calc, "Opponent's rating").fill('1400');
  const strong = await (await asked(page)).response();
  await expect(change(calc)).toContainText(`+${Math.round((await strong!.json()).delta)}`);

  await box(calc, "Opponent's rating").fill('');
  await expect(change(calc)).toHaveCount(0);
  await box(calc, "Opponent's rating").fill('1000');
  await sets(calc, [
    [6, 2],
    [6, 5],
  ]);
  await expect(calc.getByText('Set 2 is not a finished set.')).toBeVisible();
  await expect(change(calc)).toHaveCount(0);

  await calc.getByRole('radiogroup', { name: 'Match format' }).getByText('Points').click();
  await calc.getByTestId('elo-points-1').fill('16');
  await calc.getByTestId('elo-points-2').fill('16');
  await expect(change(calc)).toContainText('0');
  await calc.getByRole('radiogroup', { name: 'Match format' }).getByText('1 set').click();
  await expect(calc.getByTestId('elo-set-2-1')).toHaveCount(0);
});

test('Player Hub: starts with the own rating and sends no token at all', async ({
  page,
  request,
}) => {
  const { id, headers } = await createTournament(request, 'mex', `ELO ${Date.now()}`);
  const secrets = (
    await (await request.get(`/api/tournaments/${id}/player-secrets`, { headers })).json()
  ).players as Record<string, { passphrase: string; name: string }>;
  const ana = Object.values(secrets).find((p) => p.name === 'Ana')!;
  const made = await request.post('/api/player-profile', {
    data: {
      participant_passphrase: ana.passphrase,
      name: 'Ana',
      email: `elo-${Date.now()}@example.com`,
    },
  });
  const passphrase = (await made.json()).profile.passphrase as string;

  // An organizer and a player are both logged in.
  await loginAdmin(page);
  await page.goto('/player/ratings');
  await page.getByLabel(/^Player passphrase/).fill(passphrase);
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await page.getByRole('button', { name: 'About ELO ratings' }).click();
  const dialog = page.getByRole('dialog', { name: 'About ELO ratings' });
  const calc = calculator(dialog);
  await expect(box(calc, 'Your rating')).toHaveValue('1000');
  await expect(box(calc, 'Your rated matches')).toHaveValue('0');
  await expect(dialog).toContainText('Everyone starts at 1000');
  expect(await page.evaluate(() => localStorage.getItem('padel-auth-token'))).toBeTruthy();
  expect(await page.evaluate(() => localStorage.getItem('padel-player-profile'))).toBeTruthy();

  const sent = asked(page);
  await sets(calc, [
    [6, 4],
    [6, 4],
  ]);
  const posted = await sent;
  expect(posted.headers().authorization).toBeUndefined();
  expect(posted.postDataJSON()).toMatchObject({ rating: 1000, partner_rating: 1000 });
  await expect(change(calc)).toContainText('+');
});

test('an unavailable calculator says so', async ({ page }) => {
  await page.route('**/api/explain/elo', (route) => route.fulfill({ status: 500, body: '' }));
  await page.goto('/admin/info#info-elo');
  const calc = calculator(page);
  await sets(calc, [
    [6, 2],
    [6, 2],
  ]);
  await expect(
    calc.getByText('The calculator is not available. Try again in a moment.'),
  ).toBeVisible();
});

test('keyboard only, and 320 px without sideways scroll', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await page.goto('/admin/info#info-elo');
  const calc = calculator(page);
  await calc.getByTestId('elo-set-1-1').focus();
  for (const digit of ['6', '2', '6', '3']) {
    await page.keyboard.type(digit);
    await page.keyboard.press('Tab');
  }
  await expect(change(calc)).toContainText('+');
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  expect(
    await calc.evaluate((el) =>
      [el, ...el.querySelectorAll('*')].every((node) => {
        const rect = node.getBoundingClientRect();
        return rect.width <= 1 || (rect.left >= -1 && rect.right <= window.innerWidth + 1);
      }),
    ),
  ).toBeTruthy();
  await expectFooter(page);
});
