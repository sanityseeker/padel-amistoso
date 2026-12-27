import { test, expect, type Page } from '@playwright/test';
import { expectFooter } from './helpers';

const PHONE = { width: 390, height: 844 };

/** The part of a slide deck that must always be on the screen, and nothing wider than it. */
async function expectFits(page: Page) {
  const deck = page.getByTestId('guide-deck');
  const size = page.viewportSize()!;
  for (const target of [
    deck.getByRole('navigation'),
    deck.getByRole('button', { name: /^(Next|Next stage|Done)$/ }),
    deck.getByRole('button', { name: 'Back' }),
  ]) {
    const box = (await target.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(size.width);
    expect(box.y + box.height).toBeLessThanOrEqual(size.height);
  }
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
  ).toBeTruthy();
}

test('guide: a shared link opens one task as slides, without a login', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/guide/players?task=confirm');
  const deck = page.getByTestId('guide-deck');
  await expect(deck.getByText('Step 1 of 3', { exact: true })).toBeVisible();
  await expect(deck.getByRole('button', { name: 'Back' })).toBeDisabled();
  const picture = deck.getByRole('img', { name: 'Screenshot of step 1' });
  await expect
    .poll(() => picture.evaluate((el) => (el as HTMLImageElement).naturalWidth))
    .toBeGreaterThan(0);
  await expectFits(page);

  // The ringed control goes on, and lies on the screen although the picture is larger than it.
  const spots = page.getByRole('button', { name: 'Tap the highlighted control to continue' });
  // The next slide waits beside this one, out of reach of the keyboard.
  await expect(deck.locator('[inert]').filter({ has: spots })).toHaveCount(1);
  const spot = spots.first();
  await expect(spot).toBeInViewport({ ratio: 1 });
  await spot.click();
  await expect(deck.getByText('Step 2 of 3', { exact: true })).toBeVisible();
  await deck.getByRole('button', { name: 'Next', exact: true }).click();
  await expect(deck.getByText('Step 3 of 3', { exact: true })).toBeVisible();
  await deck.getByRole('button', { name: 'Done' }).click();
  await expect(deck).toHaveCount(0);
  await expect(page).toHaveURL(/\/guide\/players$/);
  await expectFooter(page);

  await page.getByRole('tab', { name: 'For organizers' }).click();
  await expect(page).toHaveURL(/\/guide\/organizers$/);
  await expect(
    page.getByTestId('guide-organizers').getByText('Run a Dynamic League'),
  ).toBeVisible();
});

test('guide: the first event is a deck with its stages at the top', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/guide/organizers');
  await page.getByRole('button', { name: 'Start with stage 1' }).click();
  await expect(page).toHaveURL(/\?stage=1$/);
  const deck = page.getByTestId('guide-deck');
  await expect(deck.getByRole('heading', { name: 'Find out who plays' })).toBeInViewport();
  await expectFits(page);
  const next = deck.getByRole('button', { name: 'Next', exact: true });
  await next.click();
  await expect(deck.getByRole('img', { name: 'Screenshot of step 1' })).toBeInViewport();
  await next.click();
  await next.click();
  await expect(deck.getByText('What the players see')).toBeInViewport();
  await deck.getByRole('button', { name: 'I have seven or nine players.' }).click();
  await expect(deck.getByText(/some players rest in each round/)).toBeVisible();
  await deck.getByRole('button', { name: 'Next stage' }).click();
  await expect(page).toHaveURL(/\?stage=2$/);
  await expect(deck.getByRole('heading', { name: 'Make the tournament' })).toBeInViewport();

  // The bar jumps to a stage, the arrow keys move one slide.
  await deck.getByRole('button', { name: '7. Finish the evening' }).click();
  await expect(page).toHaveURL(/\?stage=7$/);
  await expect(deck.getByRole('heading', { name: 'Finish the evening' })).toBeInViewport();
  await page.keyboard.press('ArrowLeft');
  await expect(page).toHaveURL(/\?stage=6$/);
  await expect(deck.getByText('What the players see')).toBeInViewport();

  // The phone's back button closes the slides.
  await page.goBack();
  await expect(deck).toHaveCount(0);
  await expect(page.getByTestId('guide-story')).toBeVisible();
});

for (const [name, size] of Object.entries({
  'small phone': { width: 320, height: 568 },
  'phone on its side': { width: 844, height: 390 },
  tablet: { width: 820, height: 1180 },
  desktop: { width: 1440, height: 900 },
}))
  test(`guide: every slide of a story fits a ${name}`, async ({ page }) => {
    // Three stories, one click and one measurement per slide: too much for the usual limit.
    test.slow();
    await page.setViewportSize(size);
    for (const [address, stages] of [
      ['players?', 7],
      ['organizers?', 7],
      ['organizers?story=pozo&', 4],
    ] as const) {
      await page.goto(`/guide/${address}stage=1`);
      const deck = page.getByTestId('guide-deck');
      const on = deck.getByRole('button', { name: /^(Next|Next stage|Done)$/ });
      await expect(on).toBeVisible();
      for (let guard = 0; (await on.textContent()) !== 'Done'; guard++) {
        expect(guard).toBeLessThan(60);
        await expectFits(page);
        await on.click();
      }
      await expect(page).toHaveURL(new RegExp(`[?&]stage=${stages}$`));
    }
  });

test('guide: the Pozo story is a second story of the organizers', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/guide/organizers');
  const card = page.getByTestId('guide-story-pozo');
  await expect(card.getByRole('heading', { name: 'Run a Pozo' })).toBeVisible();
  await card.getByRole('button', { name: 'Run the rounds' }).click();
  await expect(page).toHaveURL(/\?story=pozo&stage=2$/);
  const deck = page.getByTestId('guide-deck');
  await expect(deck.getByRole('heading', { name: 'Run the rounds' })).toBeInViewport();
  await deck.getByRole('button', { name: 'Next', exact: true }).click();
  const picture = deck.getByRole('img', { name: 'Screenshot of step 1' });
  await expect
    .poll(() => picture.evaluate((el) => (el as HTMLImageElement).naturalWidth))
    .toBeGreaterThan(0);
  // A move to another stage stays in this story, and the link opens it again.
  await deck.getByRole('button', { name: '4. Finish with a final' }).click();
  await expect(page).toHaveURL(/\?story=pozo&stage=4$/);
  await page.reload();
  await expect(deck.getByRole('heading', { name: 'Finish with a final' })).toBeInViewport();

  // Players have one story: an address that names another shows the guide.
  await page.goto('/guide/players?story=pozo&stage=1');
  await expect(page.getByTestId('guide-players')).toBeVisible();
  await expect(deck).toHaveCount(0);
});

test('guide: a picture opens large, and Escape closes only the picture', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/guide/organizers?task=scoring');
  const deck = page.getByTestId('guide-deck');
  await deck.getByRole('button', { name: 'Screenshot of step 1: Enlarge' }).click();
  const large = page.getByRole('dialog', { name: 'Screenshot of step 1' });
  await expect(large.getByRole('img', { name: 'Screenshot of step 1' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(large).toHaveCount(0);
  await expect(deck).toBeVisible();
});

test('guide: the runbook downloads as one file with its pictures inside', async ({ page }) => {
  await page.goto('/guide/organizers');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download runbook' }).click();
  const file = await download;
  expect(file.suggestedFilename()).toBe('amistoso-organizers-en.html');
  const chunks: Buffer[] = [];
  for await (const chunk of await file.createReadStream()) chunks.push(chunk as Buffer);
  const html = Buffer.concat(chunks).toString('utf8');
  expect(html).toContain('Run your first event');
  expect(html).toContain('Run a Dynamic League');
  // The further story is in the file too, with its stages.
  expect(html).toContain('Finish with a final');
  expect(html).toContain('src="data:image/webp;base64,');
  expect(html).not.toContain('[[');
});

test('guide: the Info page and the player login lead to it', async ({ page }) => {
  await page.goto('/admin/info');
  await expect(page.getByTestId('guide-players')).toBeVisible();
  await page.getByRole('tab', { name: 'For organizers' }).click();
  await expect(page.getByTestId('guide-organizers')).toBeVisible();
  await page.goto('/player');
  await page.getByRole('link', { name: 'How to use the app' }).click();
  await expect(page).toHaveURL(/\/guide\/players$/);
});
