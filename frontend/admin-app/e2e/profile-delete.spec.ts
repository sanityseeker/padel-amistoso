import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { createTournament, expectFooter } from './helpers';

// Every test makes its own profile: a deletion cannot be undone.
async function setup(request: APIRequestContext, label: string) {
  const { id, headers } = await createTournament(request, 'mex', `${label} ${Date.now()}`);
  const secrets = (
    await (await request.get(`/api/tournaments/${id}/player-secrets`, { headers })).json()
  ).players as Record<string, { name: string; passphrase: string }>;
  const ana = Object.values(secrets).find((p) => p.name === 'Ana')!;
  const created = await (
    await request.post('/api/player-profile', {
      data: {
        participant_passphrase: ana.passphrase,
        name: 'Ana',
        email: `delete-${Date.now()}-${Math.random().toString(16).slice(2)}@example.com`,
      },
    })
  ).json();
  return {
    id,
    headers,
    token: created.access_token as string,
    passphrase: created.profile.passphrase as string,
  };
}

async function finish(request: APIRequestContext, id: string, headers: Record<string, string>) {
  const matches = (await (await request.get(`/api/tournaments/${id}/mex/matches`)).json())
    .current_matches as { id: string; score_to?: number; effective_points_target?: number }[];
  for (const match of matches) {
    const total = match.effective_points_target ?? 24;
    const scored = await request.post(`/api/tournaments/${id}/mex/record`, {
      headers,
      data: { match_id: match.id, score1: total - 8, score2: 8 },
    });
    expect(scored.ok(), await scored.text()).toBeTruthy();
  }
  for (const step of ['end', 'finish']) {
    const done = await request.post(`/api/tournaments/${id}/mex/${step}`, { headers });
    expect(done.ok(), await done.text()).toBeTruthy();
  }
}

async function openMe(page: Page, token: string) {
  const space = page.waitForResponse(
    (r) => r.url().includes('/api/player-profile/space') && r.ok(),
  );
  await page.goto(`/player#token=${encodeURIComponent(token)}`);
  await space;
  await page.waitForFunction(() => !!localStorage.getItem('padel-player-profile'));
  await page.goto('/player/me');
  await page.getByRole('button', { name: 'Delete my profile' }).click();
  return page.getByRole('dialog', { name: 'Delete your profile' });
}

test('a player in a running event is told why the profile stays', async ({ page, request }) => {
  const { token } = await setup(request, 'Delete blocked');
  const dialog = await openMe(page, token);
  await expect(dialog.getByText('You are in a running event')).toBeVisible();
  await expect(dialog.getByRole('listitem').filter({ hasText: 'Delete blocked' })).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Delete for ever' })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Close' }).last().click();
  await expect(dialog).toBeHidden();
  await expectFooter(page);
});

test('a wrong passphrase keeps the session; the right one deletes the profile', async ({
  page,
  request,
}) => {
  const { id, headers, token, passphrase } = await setup(request, 'Delete done');
  await finish(request, id, headers);
  const dialog = await openMe(page, token);
  const submit = dialog.getByRole('button', { name: 'Delete for ever' });
  await expect(submit).toBeDisabled();
  await expect(dialog.getByText('Your results stay under the name Anon.')).toBeVisible();

  const field = dialog
    .getByRole('textbox', { name: 'Your player passphrase' })
    .or(dialog.locator('input[type="password"]'));
  await field.fill('not-my-passphrase');
  await submit.click();
  await expect(dialog.getByText('Wrong passphrase')).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem('padel-player-profile'))).toBeTruthy();

  await field.fill(passphrase);
  await submit.click();
  await expect(page.getByText('Your profile is deleted.')).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem('padel-player-profile'))).toBeNull();

  await page.goto(`/tv/${id}`);
  await expect(page.getByText(/Anon [A-Z0-9]{4}/).first()).toBeVisible();
  await expect(page.getByText('Ana', { exact: true })).toHaveCount(0);
});

test('Cancel closes the delete sheet and keeps the profile', async ({ page, request }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { id, headers, token, passphrase } = await setup(request, 'Delete cancel');
  await finish(request, id, headers);
  let deletions = 0;
  page.on('request', (r) => {
    if (r.url().endsWith('/api/player-profile/delete')) deletions++;
  });
  const dialog = await openMe(page, token);
  await dialog.locator('input[type="password"]').fill(passphrase);
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(dialog).toBeHidden();
  expect(deletions).toBe(0);
  expect(await page.evaluate(() => localStorage.getItem('padel-player-profile'))).toBeTruthy();
});
