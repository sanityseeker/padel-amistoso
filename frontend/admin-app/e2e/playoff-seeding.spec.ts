import { expect, test, type APIRequestContext, type Page } from '@playwright/test';
import { adminHeaders, createTournament, loginAdmin } from './helpers';

// Play-off start, the same for every format: external participants by score, manual seeding before the
// start, and "Edit seeding" until the first play-off result.

type Row = { player_id: string; player: string; group: string; group_rank: number; wins: number };
interface ApiMatch {
  id: string;
  status: string;
  round_label: string;
  team1: string[];
  team2: string[];
}

/** Fixed teams, two groups of four, every group match played: three wins down to none. */
async function groupsDone(request: APIRequestContext) {
  const { id, headers } = await createTournament(request, 'gp', `Seeding ${Date.now()}`, {
    team_mode: true,
  });
  const groups = await (await request.get(`/api/tournaments/${id}/gp/groups`)).json();
  for (const m of Object.values(groups.matches as Record<string, ApiMatch[]>).flat()) {
    const first = m.team1[0]! < m.team2[0]!;
    const res = await request.post(`/api/tournaments/${id}/gp/record-group`, {
      headers,
      data: { match_id: m.id, score1: first ? 21 : 9, score2: first ? 9 : 21 },
    });
    expect(res.ok()).toBeTruthy();
  }
  const rec = await (await request.get(`/api/tournaments/${id}/gp/recommend-playoffs`)).json();
  return { id, headers, rows: rec.recommended_participants as Row[] };
}

const seedNames = (page: Page) =>
  page
    .getByTestId('seed-row')
    .evaluateAll((rows) =>
      rows.map((row) => row.querySelector('select')!.getAttribute('aria-label')!.slice(8)),
    );
const savedSeeds = async (request: APIRequestContext, id: string, prefix = 'gp') => {
  const res = await request.get(`/api/tournaments/${id}/${prefix}/playoff-seeding`, {
    headers: await adminHeaders(request),
  });
  return (await res.json()).sides[0].entries.map((e: { name: string }[]) => e[0]!.name);
};

async function openStart(page: Page, id: string) {
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Start play-offs' }).click();
  return page.getByRole('dialog', { name: 'Start the play-offs?' });
}

test('an external participant is placed by score and the order is edited before the start', async ({
  page,
  request,
}) => {
  const { id } = await groupsDone(request);
  const dialog = await openStart(page, id);
  await expect(dialog.getByTestId('playoff-candidates')).toBeVisible();
  await expect(dialog.getByRole('checkbox', { checked: true })).toHaveCount(4);

  // Longer explanations open from the info button; Esc closes only the explanation.
  await dialog.getByRole('button', { name: 'More about: External participants' }).click();
  const help = page.getByText(/The score is compared with group wins/);
  await expect(help).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(help).toBeHidden();
  await expect(dialog).toBeVisible();

  // A typed name that was not added blocks the next step instead of getting lost.
  const nextStep = dialog.getByRole('button', { name: 'Next: seeding' });
  await dialog.getByLabel('External participant name').fill('Star');
  await expect(nextStep).toBeDisabled();
  await dialog.getByLabel('Seed score').fill('5');
  await dialog.getByRole('button', { name: 'Add participant' }).click();
  // A name that is already used is refused.
  await dialog.getByLabel('External participant name', { exact: true }).fill('star');
  await expect(dialog.getByText('This name is already taken')).toBeVisible();
  await dialog.getByLabel('External participant name', { exact: true }).fill('');
  await nextStep.click();

  await expect(dialog.getByTestId('seed-row')).toHaveCount(5);
  expect((await seedNames(page))[0]).toBe('Star');
  await expect(dialog.getByTestId('seed-row').first()).toContainText('Bye in the first round');

  // By keyboard: the pressed button keeps the focus while its row moves.
  const down = dialog.getByRole('button', { name: 'Move Star down' });
  await down.focus();
  await page.keyboard.press('Enter');
  await expect(down).toBeFocused();
  await page.keyboard.press('Enter');
  expect((await seedNames(page)).indexOf('Star')).toBe(2);
  await dialog.getByLabel('Seed of Star').selectOption('5');
  const order = await seedNames(page);
  expect(order[4]).toBe('Star');

  // Going back without a change keeps the order; a change brings the recommended one back.
  await dialog.getByRole('button', { name: 'Back' }).click();
  await nextStep.click();
  await expect(dialog.getByTestId('seed-row')).toHaveCount(5);
  expect(await seedNames(page)).toEqual(order);

  await dialog.getByRole('button', { name: 'Start play-offs' }).click();
  await expect(dialog).toBeHidden();
  expect(await savedSeeds(request, id)).toEqual(order);
});

test('the seeding is edited after the start until the first result', async ({ page, request }) => {
  const { id, headers } = await groupsDone(request);
  expect(
    (await request.post(`/api/tournaments/${id}/gp/start-playoffs`, { headers, data: {} })).ok(),
  ).toBeTruthy();
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('tab', { name: 'Bracket' }).click();
  await expect(page.getByTestId('bracket-diagram')).toBeVisible();
  await page.getByRole('button', { name: 'Edit seeding' }).click();
  const dialog = page.getByRole('dialog', { name: 'Edit seeding' });
  await expect(dialog.getByTestId('seed-row')).toHaveCount(4);
  const save = dialog.getByRole('button', { name: 'Save' });
  await expect(save).toBeDisabled();
  const before = await seedNames(page);
  await dialog.getByLabel(`Seed of ${before[0]}`).selectOption('2');
  const order = await seedNames(page);
  // Seed 1 now meets seed 4 of its own group: allowed, but marked.
  await expect(dialog.getByText('Same group')).toHaveCount(4);
  const picture = page.getByTestId('bracket-diagram');
  const oldPicture = await picture.innerHTML();
  await save.click();
  await expect(dialog).toBeHidden();
  await expect.poll(() => picture.innerHTML()).not.toBe(oldPicture);
  expect(await savedSeeds(request, id)).toEqual(order);

  // A result arrives while the dialog is open: the list locks by itself.
  await page.getByRole('button', { name: 'Edit seeding' }).click();
  await dialog.getByLabel(`Seed of ${before[0]}`).selectOption('1');
  const [match] = (await (await request.get(`/api/tournaments/${id}/gp/playoffs`)).json()).pending;
  expect(
    (
      await request.post(`/api/tournaments/${id}/gp/record-playoff`, {
        headers,
        data: { match_id: match.id, score1: 21, score2: 10 },
      })
    ).ok(),
  ).toBeTruthy();
  await expect(dialog.getByText(/The seeding is locked/)).toBeVisible();
  await expect(save).toBeDisabled();
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(page.getByRole('button', { name: 'Edit seeding' })).toHaveCount(0);
  expect(await savedSeeds(request, id)).toEqual(order);
});

test.describe('phone', () => {
  test.use({ viewport: { width: 360, height: 740 } });
  test('the start dialog fits and the seeding is reordered by tap', async ({ page, request }) => {
    const { id } = await groupsDone(request);
    const dialog = await openStart(page, id);
    await dialog.getByLabel('External participant name').fill('Someone With A Rather Long Name');
    await dialog.getByRole('button', { name: 'Add participant' }).click();
    await dialog.getByText('Gold / Silver split', { exact: true }).click();
    await dialog.getByText('Single elimination', { exact: true }).click();
    await dialog.getByRole('button', { name: 'Next: seeding' }).click();
    await expect(dialog.getByTestId('seed-row')).toHaveCount(5);
    expect((await seedNames(page))[4]).toBe('Someone With A Rather Long Name');
    await dialog.getByRole('button', { name: 'Move Someone With A Rather Long Name up' }).click();
    expect((await seedNames(page))[3]).toBe('Someone With A Rather Long Name');
    const overflow = await dialog.evaluate((el) =>
      [el, ...el.querySelectorAll('*')].some(
        (n) => n.scrollWidth > n.clientWidth + 1 && getComputedStyle(n).overflowX === 'auto',
      ),
    );
    expect(overflow).toBe(false);
  });
});

test('rotating pairs: the play-offs can start before every group round is played', async ({
  page,
  request,
}) => {
  const { id, headers } = await createTournament(request, 'gp', `Early ${Date.now()}`);
  const groups = await (await request.get(`/api/tournaments/${id}/gp/groups`)).json();
  for (const m of Object.values(groups.matches as Record<string, ApiMatch[]>).flat())
    await request.post(`/api/tournaments/${id}/gp/record-group`, {
      headers,
      data: { match_id: m.id, score1: 21, score2: 12 },
    });
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await page.getByRole('menuitem', { name: 'Start play-offs' }).click();
  const dialog = page.getByRole('dialog', { name: 'Start the play-offs?' });
  // An odd number of players cannot form pairs.
  await dialog.getByRole('checkbox', { checked: true }).first().uncheck();
  await expect(dialog.getByText(/3 players cannot form pairs/)).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Next: seeding' })).toBeDisabled();
  await dialog.getByLabel('External participant name').fill('Guest');
  await dialog.getByRole('button', { name: 'Add participant' }).click();
  await dialog.getByRole('button', { name: 'Next: seeding' }).click();
  await expect(dialog.getByTestId('seed-row')).toHaveCount(2);
  await expect(dialog.getByTestId('seed-list-main')).toContainText('Guest');
  await dialog.getByRole('button', { name: 'Start play-offs' }).click();
  await expect(dialog).toBeHidden();
});

test('Mexicano: the same two steps, with points instead of group wins', async ({
  page,
  request,
}) => {
  const { id, headers } = await createTournament(request, 'mex', `Mex seeding ${Date.now()}`, {
    player_names: Array.from({ length: 8 }, (_, i) => `M${i + 1}`),
    team_mode: true,
  });
  const { current_matches } = await (
    await request.get(`/api/tournaments/${id}/mex/matches`)
  ).json();
  for (const [i, m] of (current_matches as ApiMatch[]).entries())
    await request.post(`/api/tournaments/${id}/mex/record`, {
      headers,
      data: { match_id: m.id, score1: 13 + i, score2: 11 - i },
    });
  expect((await request.post(`/api/tournaments/${id}/mex/end`, { headers })).ok()).toBeTruthy();
  const dialog = await openStart(page, id);
  await expect(dialog.getByRole('checkbox', { checked: true })).toHaveCount(4);
  await expect(dialog.getByText('Score (points)')).toBeVisible();
  await dialog.getByLabel('External participant name').fill('Guest');
  await dialog.getByLabel('Seed score').fill('500');
  await dialog.getByRole('button', { name: 'Add participant' }).click();
  await dialog.getByText('Mirror (Espejo)', { exact: true }).click();
  await dialog.getByRole('button', { name: 'Next: seeding' }).click();
  await expect(dialog.getByTestId('seed-row')).toHaveCount(5);
  expect((await seedNames(page))[0]).toBe('Guest');
  await expect(dialog.getByTestId('seed-row').nth(1)).toContainText('#1');
  await dialog.getByLabel('Seed of Guest').selectOption('3');
  const order = await seedNames(page);
  await dialog.getByRole('button', { name: 'Start play-offs' }).click();
  await expect(dialog).toBeHidden();
  expect(await savedSeeds(request, id, 'mex')).toEqual(order);
  const status = await (await request.get(`/api/tournaments/${id}/mex/status`)).json();
  expect(status).toMatchObject({ phase: 'playoffs', espejo: true, seeding_editable: true });

  await page.getByRole('tab', { name: 'Bracket' }).click();
  await page.getByRole('button', { name: 'Edit seeding' }).click();
  const edit = page.getByRole('dialog', { name: 'Edit seeding' });
  await edit.getByLabel('Seed of Guest').selectOption('1');
  await edit.getByRole('button', { name: 'Save' }).click();
  await expect(edit).toBeHidden();
  expect((await savedSeeds(request, id, 'mex'))[0]).toBe('Guest');
});

test('direct play-off: the seeding is edited before the first result', async ({
  page,
  request,
}) => {
  const { id } = await createTournament(request, 'po', `Po seeding ${Date.now()}`);
  const before = await savedSeeds(request, id, 'po');
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await page.getByRole('menuitem', { name: 'Edit seeding' }).click();
  const dialog = page.getByRole('dialog', { name: 'Edit seeding' });
  await dialog.getByTestId('seed-row').first().getByRole('combobox').selectOption('2');
  await dialog.getByRole('button', { name: 'Save' }).click();
  await expect(dialog).toBeHidden();
  expect((await savedSeeds(request, id, 'po')).slice(0, 2)).toEqual([before[1], before[0]]);
});
