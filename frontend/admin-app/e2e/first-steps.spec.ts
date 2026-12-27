import { execFileSync } from 'node:child_process';
import { resolve } from 'node:path';
import { test, expect, type Page } from '@playwright/test';
import { expectFooter, fillNames } from './helpers';

// A fresh organizer account, made the way an invite e-mail leads to one.
function inviteToken(email: string): string {
  const code = `
import sys
import backend.api  # noqa: F401  (import order: avoids a circular import)
from backend.auth.models import UserRole
from backend.auth.store import AuthTokenType, user_store
print(user_store.create_auth_token(sys.argv[1], AuthTokenType.INVITE, role=UserRole.USER))
`;
  return execFileSync(resolve('../../.venv/bin/python'), ['-c', code, email], {
    cwd: '../..',
    env: { ...process.env, PADEL_DATA_DIR: process.env.AMISTOSO_E2E_DATA_DIR },
  })
    .toString()
    .trim();
}

async function newOrganizer(page: Page) {
  const who = `steps_${Date.now()}`;
  await page.goto(`/?invite_token=${inviteToken(`${who}@example.com`)}`);
  await page.getByLabel(/^Username/).fill(who);
  await page.getByLabel(/^Password/).fill('first-password-1');
  await page.getByLabel(/^Confirm password/).fill('first-password-1');
  await page.getByRole('button', { name: 'Create account' }).click();
  await expect(page.getByRole('heading', { name: 'Tournaments', exact: true })).toBeVisible();
  return who;
}

const noSidewaysScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

test('a new organizer is led from an empty hub through the first event', async ({ page }) => {
  await newOrganizer(page);
  const steps = page.getByTestId('first-steps');
  await expect(steps.getByRole('heading', { name: 'Run your first event' })).toBeVisible();
  await expect(steps.getByRole('listitem')).toHaveCount(4);
  await expect(steps.getByRole('link', { name: 'Open a sign-up page' })).toBeVisible();
  await expect(steps.getByRole('link', { name: 'Read the guide' })).toBeVisible();
  // No demo site is configured here.
  await expect(steps.getByRole('link', { name: 'Practise on the demo site' })).toHaveCount(0);
  await expectFooter(page);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await noSidewaysScroll(page)).toBeTruthy();
  await page.setViewportSize({ width: 1280, height: 720 });
  // A search keeps the usual empty result.
  await page.getByLabel('Search tournaments').fill('nothing like this');
  await expect(page.getByText('No tournaments found', { exact: true })).toBeVisible();
  await page.getByLabel('Search tournaments').fill('');

  await steps.getByRole('link', { name: 'Create a tournament' }).click();
  await expect(page).toHaveURL(/\/admin\/new\?type=mexicano$/);
  await expect(page.getByRole('radio', { name: 'Mexicano + Play-offs' })).toBeChecked();
  await fillNames(page, 'players', 'Ana\nBeto\nCarla\nDiego');
  await page.getByRole('button', { name: 'Create tournament', exact: true }).click();
  await expect(page).toHaveURL(/\/admin\/t\//);
  const tid = page.url().split('/admin/t/')[1]!.split('?')[0]!;
  const open = steps.getByRole('listitem').filter({ hasText: 'To do' });
  await expect(open).toHaveCount(3);
  await expectFooter(page);

  // The page's own main button starts the round: the list adds no second one.
  await expect(steps.getByRole('button', { name: 'Go to the next step' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Start first round' }).first().click();
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(open).toHaveCount(2);

  const token = await page.evaluate(() => localStorage.getItem('padel-auth-token'));
  const headers = { Authorization: `Bearer ${token}` };
  const matches = await (
    await page.request.get(`/api/tournaments/${tid}/mex/matches`, { headers })
  ).json();
  const match = matches.current_matches[0];
  expect(
    (
      await page.request.post(`/api/tournaments/${tid}/mex/record`, {
        headers,
        data: { match_id: match.id, score1: 20, score2: 12 },
      })
    ).ok(),
  ).toBeTruthy();
  await page.reload();
  await expect(open).toHaveCount(1);
  // Finishing is offered only after the rounds have ended.
  await expect(steps.getByRole('button', { name: 'Finish tournament' })).toHaveCount(0);
  await expect(steps.getByRole('button', { name: 'Copy public link' })).toBeVisible();

  // Hidden once, hidden after a reload; the guide brings the list back.
  await steps.getByRole('button', { name: 'Hide first steps' }).click();
  await expect(steps).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Match centre' })).toBeVisible();
  await expect(steps).toHaveCount(0);
  await page.goto('/guide/organizers');
  await page.getByRole('button', { name: 'Show first steps again' }).click();
  await expect(page.getByRole('button', { name: 'Show first steps again' })).toHaveCount(0);
  await page.goto(`/admin/t/${tid}`);
  await expect(steps).toBeVisible();

  expect(
    (await page.request.post(`/api/tournaments/${tid}/mex/end`, { headers })).ok(),
  ).toBeTruthy();
  await page.reload();
  await steps.getByRole('button', { name: 'Finish tournament' }).click();
  await expect(page.getByRole('dialog', { name: 'Finish this tournament?' })).toBeVisible();

  // A finished event ends the first steps.
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Match centre' })).toBeVisible();
  await expect(steps).toHaveCount(0);
});

test('the empty hub offers the demo site when one is configured', async ({ page }) => {
  await page.route('**/api/config', async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), demo_url: 'https://demo.example.com' },
    });
  });
  await newOrganizer(page);
  const steps = page.getByTestId('first-steps');
  await expect(steps.getByRole('link', { name: 'Practise on the demo site' })).toHaveAttribute(
    'href',
    'https://demo.example.com/admin',
  );
});

test.describe('demo instance', () => {
  test.use({ baseURL: `http://127.0.0.1:${Number(process.env.AMISTOSO_E2E_PORT ?? 8011) + 1}` });

  test('an empty sandbox shows the steps and can fill in example names', async ({ page }) => {
    await page.goto('/admin');
    await page.getByTestId('start-demo').click();
    const steps = page.getByTestId('first-steps');
    await expect(steps.getByRole('heading', { name: 'Run your first event' })).toBeVisible();
    await expect(steps.getByRole('link', { name: 'Open a sign-up page' })).toHaveCount(0);
    await expect(steps.getByRole('link', { name: 'Practise on the demo site' })).toHaveCount(0);
    await expectFooter(page);
    await steps.getByRole('link', { name: 'Create a tournament' }).click();
    const first = page.getByRole('textbox', { name: 'Player 1', exact: true });
    await first.fill('Zoe');
    await page.getByRole('button', { name: 'Fill in example names' }).click();
    await expect(page.getByText('8 players', { exact: true })).toBeVisible();
    await expect(first).toHaveValue('Zoe');
    await expect(page.getByRole('button', { name: 'Fill in example names' })).toBeDisabled();
  });
});
