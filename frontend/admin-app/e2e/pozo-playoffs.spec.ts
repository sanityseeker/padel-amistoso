import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { adminHeaders, chooseLanguage, expectFooter, openTournament } from './helpers';

// What follows the rounds of a Pozo: the end dialog, the play-offs and the finished event.

const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 900 };
const HD = { width: 1920, height: 1080 };
const NAMES = ['Ana', 'Beto', 'Carla', 'Diego', 'Elena', 'Fabio', 'Gala', 'Hugo', 'Ines'];
const stamp = () => `${Date.now()}-${Math.floor(Math.random() * 1000)}`;
const SHOTS = process.env.POZO_SHOTS;
const shot = async (page: Page, name: string, fullPage = false) => {
  if (!SHOTS) return;
  // Let sheets finish sliding and toasts stay out of the picture.
  await page.waitForTimeout(500);
  await page.screenshot({ path: `${SHOTS}/s11-${name}.png`, fullPage });
};

interface Match {
  id: string;
  court: string;
  round_label: string;
  team1: string[];
  team2: string[];
  team1_ids: string[];
  team2_ids: string[];
  status: string;
}

async function createPozo(request: APIRequestContext, label: string, extra: object = {}) {
  const headers = await adminHeaders(request);
  const name = `${label} ${stamp()}`;
  const created = await request.post('/api/tournaments/pozo', {
    headers,
    data: {
      name,
      player_names: NAMES.slice(0, 8),
      court_names: ['Court 1', 'Court 2'],
      num_rounds: 2,
      ...extra,
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  return { id: (await created.json()).id as string, name };
}

const status = async (request: APIRequestContext, id: string) =>
  (await request.get(`/api/tournaments/${id}/pozo/status`)).json();
const current = async (request: APIRequestContext, id: string) =>
  (await (await request.get(`/api/tournaments/${id}/pozo/matches`)).json())
    .current_matches as Match[];
const playoffs = async (request: APIRequestContext, id: string) =>
  (await (await request.get(`/api/tournaments/${id}/pozo/playoffs`)).json()) as {
    matches: Match[];
    pending: Match[];
  };
async function post(request: APIRequestContext, id: string, path: string, data: object = {}) {
  const r = await request.post(`/api/tournaments/${id}/${path}`, {
    headers: await adminHeaders(request),
    data,
  });
  expect(r.ok(), `${path}: ${await r.text()}`).toBeTruthy();
}
/** Rounds drawn and scored, team 1 winning every match. */
async function play(request: APIRequestContext, id: string, rounds = 2) {
  for (let i = 0; i < rounds; i += 1) {
    await post(request, id, 'pozo/next-round', {
      expected_round: (await status(request, id)).current_round,
    });
    for (const m of await current(request, id))
      await post(request, id, 'pozo/record', { match_id: m.id, score1: 4, score2: 2 });
  }
}
const recordPlayoff = (request: APIRequestContext, id: string, m: Match) =>
  post(request, id, 'pozo/record-playoff', { match_id: m.id, score1: 6, score2: 3 });

const dialog = (page: Page) => page.getByRole('dialog');
const choice = (page: Page, value: string) => dialog(page).getByTestId(`end-choice-${value}`);
const primary = (page: Page, name: string) => page.getByRole('button', { name, exact: true });
const noSideScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
const places = (page: Page) => page.getByTestId('final-places').getByTestId('final-place');
const matchRow = (page: Page, text: string) =>
  page.getByTestId('match-row').filter({ hasText: text });
async function menu(page: Page, item: string) {
  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await page.getByRole('menuitem', { name: item }).click();
}
/** A final has nothing to seed: one tap starts it. */
async function startFinal(page: Page) {
  await expect(dialog(page).getByRole('button', { name: 'Next: seeding' })).toHaveCount(0);
  await dialog(page).getByRole('button', { name: 'Start final' }).click();
  await expect(dialog(page)).toHaveCount(0);
}

async function profileFor(request: APIRequestContext, id: string, playerId: string) {
  const secrets = (
    await (
      await request.get(`/api/tournaments/${id}/player-secrets`, {
        headers: await adminHeaders(request),
      })
    ).json()
  ).players as Record<string, { name: string; passphrase: string }>;
  const secret = secrets[playerId]!;
  const created = await request.post('/api/player-profile', {
    data: {
      participant_passphrase: secret.passphrase,
      name: secret.name,
      email: `pozo-${stamp()}@example.com`,
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  return { token: (await created.json()).access_token as string, name: secret.name };
}

async function openHub(page: Page, token: string, name: string) {
  const loaded = page.waitForResponse(
    (r) => /\/api\/player-profile\/space\?/.test(r.url()) && r.ok(),
  );
  await page.goto(`/player#token=${encodeURIComponent(token)}`);
  await loaded;
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible();
}

test('a final from the phone: one tap, the player enters the score, champions', async ({
  page,
  browser,
  request,
}) => {
  test.slow();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Final ladder', {
    player_names: NAMES,
    court_names: ['Centre', 'Garden'],
  });
  await play(request, id);
  await openTournament(page, id, name);
  await primary(page, 'End rounds').click();

  // Only what fits two courts, the final chosen, each choice with its players.
  await expect(choice(page, '1')).toBeChecked();
  await expect(choice(page, '1')).toContainText('Recommended');
  await expect(choice(page, '2')).toBeVisible();
  await expect(choice(page, '4')).toHaveCount(0);
  const before = await status(request, id);
  const rowName = (pid: string) =>
    before.leaderboard.find((r: { player_id: string }) => r.player_id === pid).player as string;
  const finalists = (before.playoff_teams as string[][]).slice(0, 2);
  for (const team of finalists)
    await expect(choice(page, '1')).toContainText(team.map(rowName).join(' & '));
  await expect(dialog(page).getByRole('switch', { name: 'Third-place match' })).toHaveCount(0);
  await dialog(page)
    .getByRole('button', { name: /^More about/ })
    .click();
  await expect(page.getByText('Pairs of the last round stay together.')).toBeVisible();
  await page.keyboard.press('Escape');
  await dialog(page).getByRole('radiogroup', { name: 'Score in' }).getByText('Points').click();
  await shot(page, 'end-dialog-390');
  await startFinal(page);

  const [final] = (await playoffs(request, id)).pending;
  expect(final!.court).toBe('Centre');
  expect(new Set([...final!.team1_ids, ...final!.team2_ids])).toEqual(new Set(finalists.flat()));
  await expect(matchRow(page, 'Centre')).toBeVisible();
  await expect(matchRow(page, 'Centre')).toContainText(final!.team1[0]!);

  // The finalist reads the final as the next match and enters its score.
  const me = await profileFor(request, id, final!.team1_ids[0]!);
  const other = await browser.newContext({ viewport: PHONE });
  const player = await other.newPage();
  player.on('pageerror', (e) => errors.push(e.message));
  await openHub(player, me.token, me.name);
  const card = player.getByTestId('active-tournament');
  await expect(card).toContainText('Centre');
  await shot(player, 'final-hub-390');
  await player.goto(`/player/matches/tournament/${id}`);
  const upNext = player.getByTestId('event-up-next');
  await expect(upNext.getByTestId('player-match')).toHaveCount(1);
  for (const text of [...final!.team1, ...final!.team2, 'Centre'])
    await expect(upNext).toContainText(text);
  await shot(player, 'final-player-390', true);
  await upNext.getByRole('button', { name: 'Enter score' }).click();
  const sheet = player.getByRole('dialog', { name: 'Submit your score' });
  await sheet.getByLabel(/^First side/).fill('16');
  await sheet.getByLabel(/^Second side/).fill('9');
  await sheet.getByRole('button', { name: 'Submit score' }).click();
  await sheet.getByRole('button', { name: 'Send this score' }).click();
  await expect(sheet).toHaveCount(0);
  await expect.poll(async () => (await status(request, id)).phase).toBe('finished');

  // Champion, the places (play-off first, then the ladder) and the ladder.
  await expect(places(player)).toHaveCount(2 + 3);
  await expect(places(player).first()).toContainText(final!.team1.join(' & '));
  await expect(places(player).first()).toHaveAttribute('data-self', '');
  await expect(player.getByTestId('ladder-row')).toHaveCount(9);
  // The table holds the ladder places, so it is not called the final standings.
  await expect(player.getByRole('heading', { name: 'Final standings' })).toHaveCount(0);
  await expect(player.getByRole('button', { name: /Pozo rounds/ })).toBeVisible();
  await shot(player, 'finished-player-390', true);
  expect(await noSideScroll(player)).toBeTruthy();
  await other.close();

  await expect(page.getByTestId('workspace-header')).toContainText(
    `Champions: ${final!.team1.join(' & ')}`,
  );
  await expect(places(page).nth(1)).toContainText(final!.team2.join(' & '));
  await expect(
    page.getByRole('radiogroup', { name: 'Stage' }).getByText('Pozo rounds'),
  ).toBeVisible();
  await shot(page, 'finished-390', true);
  await page.setViewportSize(DESKTOP);
  await expect(page.getByTestId('ladder-row')).toHaveCount(9);
  await shot(page, 'finished-1280', true);
  expect(await noSideScroll(page)).toBeTruthy();
  await expectFooter(page);
  expect(errors).toEqual([]);
});

test('semi-finals with a match for 3rd place, the final on the top court', async ({
  page,
  request,
}) => {
  await page.setViewportSize(DESKTOP);
  const { id, name } = await createPozo(request, 'Semis');
  await play(request, id);
  await openTournament(page, id, name);
  await primary(page, 'End rounds').click();
  await shot(page, 'end-dialog-1280');
  await choice(page, '2').click();
  await expect(choice(page, '2').getByTestId('end-team')).toHaveCount(4);
  await dialog(page).getByRole('switch', { name: 'Third-place match' }).check({ force: true });
  await shot(page, 'end-dialog-semis-1280');
  await dialog(page).getByRole('button', { name: 'Next: seeding' }).click();
  await expect(dialog(page)).toContainText('Step 2 of 2: seeding');
  await expect(dialog(page).getByTestId('seed-row')).toHaveCount(4);
  // No external participants, and no points that mean nothing.
  await expect(dialog(page)).not.toContainText('External');
  await expect(dialog(page)).not.toContainText('pts');
  // A pair has one place, not one per partner.
  for (const row of await dialog(page).getByTestId('seed-row').all())
    await expect(row.getByText(/^#\d+$/)).toHaveCount(1);
  await shot(page, 'end-seeding-1280');
  await dialog(page).getByRole('button', { name: 'Start play-offs' }).click();
  await expect(dialog(page)).toHaveCount(0);

  const semis = (await playoffs(request, id)).pending;
  expect(semis.map((m) => m.court)).toEqual(['Court 1', 'Court 2']);
  for (const semi of semis) await recordPlayoff(request, id, semi);
  const last = (await playoffs(request, id)).pending;
  expect(Object.fromEntries(last.map((m) => [m.round_label, m.court]))).toEqual({
    Final: 'Court 1',
    '3rd Place': 'Court 2',
  });
  for (const match of last) await recordPlayoff(request, id, match);
  await expect(places(page)).toHaveCount(4);
  await expect(places(page).getByTestId('final-place-number')).toHaveText(['1', '2', '3', '4']);
  // Team 1 wins every match: the loser of the final stays above both of the 3rd-place match.
  const match = (label: string) => last.find((m) => m.round_label === label)!;
  const expected = ['Final', '3rd Place'].flatMap((label) => [
    match(label).team1.join(' & '),
    match(label).team2.join(' & '),
  ]);
  for (const [i, team] of expected.entries()) await expect(places(page).nth(i)).toContainText(team);
});

test('fixed teams play a final', async ({ page, request }) => {
  await page.setViewportSize(PHONE);
  const teams = Array.from({ length: 4 }, (_, i) => [`A${i}`, `B${i}`]);
  const { id, name } = await createPozo(request, 'Team final', {
    player_names: teams.flat(),
    teams,
    team_names: ['Lobos', 'Osos', 'Pumas', 'Zorros'],
    team_mode: true,
    shuffle_every: 0,
  });
  await play(request, id);
  const top = (await current(request, id))[0]!;
  await openTournament(page, id, name);
  await primary(page, 'End rounds').click();
  await expect(choice(page, '1')).toContainText(/(Lobos|Osos|Pumas|Zorros) vs /);
  await startFinal(page);
  const [final] = (await playoffs(request, id)).pending;
  // The winner of court 1 is in it.
  expect([...final!.team1, ...final!.team2]).toContain(top.team1[0]);
  await recordPlayoff(request, id, final!);
  await expect(places(page)).toHaveCount(4);
  await expect(places(page).first()).toContainText(final!.team1[0]!);
});

test('a partner who left: another player takes the place in the final', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Leaver', { player_names: NAMES });
  await play(request, id);
  const [leaver, widow] = (await status(request, id)).playoff_teams[0] as string[];
  const resting = (await status(request, id)).resting[0] as string;
  const gone = await request.delete(`/api/tournaments/${id}/players/${leaver}`, {
    headers: await adminHeaders(request),
  });
  expect(gone.ok(), await gone.text()).toBeTruthy();
  const after = await status(request, id);
  expect(after.playoff_teams[0]).toEqual([widow, resting]);
  const rowName = (pid: string) =>
    after.leaderboard.find((r: { player_id: string }) => r.player_id === pid).player as string;
  await openTournament(page, id, name);
  await primary(page, 'End rounds').click();
  await expect(choice(page, '1')).toContainText(`${rowName(widow!)} & ${rowName(resting)}`);
  await expect(choice(page, '1')).not.toContainText(rowName(leaver!));
  await startFinal(page);
  const [final] = (await playoffs(request, id)).pending;
  expect(final!.team1_ids).toEqual([widow, resting]);
});

test('finish without play-offs: the partners on place 1 are champions together', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Table result');
  await play(request, id);
  const first = (await status(request, id)).leaderboard
    .filter((r: { rank: number }) => r.rank === 1)
    .map((r: { player: string }) => r.player)
    .join(' & ');
  await openTournament(page, id, name);
  await primary(page, 'End rounds').click();
  await expect(choice(page, 'finish')).toContainText(`Champions: ${first}`);
  await choice(page, 'finish').click();
  await expect(dialog(page).getByRole('radiogroup', { name: 'Score in' })).toHaveCount(0);
  await dialog(page).getByRole('button', { name: 'Finish tournament' }).click();
  await expect(page.getByTestId('workspace-header')).toContainText(`Champions: ${first}`);
  await expect(places(page).getByTestId('final-place-number')).toHaveText(['1', '3', '5', '7']);
  await expect(places(page).first()).toContainText(first);
  await page.goto(`/tv/${id}`);
  await expect(page.getByTestId('tv-champion')).toContainText(first);
  await expect(places(page)).toHaveCount(4);
});

test('ended rounds can be reopened until the play-offs start', async ({ page, request }) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Undo end', { num_rounds: 2 });
  await play(request, id);
  await openTournament(page, id, name);
  await primary(page, 'End rounds').click();
  await choice(page, '2').click();
  await dialog(page).getByRole('button', { name: 'Next: seeding' }).click();
  await expect(dialog(page)).toContainText('Step 2 of 2: seeding');
  // Back to the choice, then away: the rounds stay ended and the dialog opens again.
  await dialog(page).getByRole('button', { name: 'Back' }).click();
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();
  await expect(page.getByTestId('phase-note')).toContainText('Start the play-offs');
  await primary(page, 'Start play-offs').click();
  await expect(choice(page, '1')).toBeChecked();
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();

  await menu(page, 'Undo end of rounds');
  await expect(primary(page, 'End rounds')).toBeVisible();

  // One more round, also from ended rounds; its undo takes everything back.
  await post(request, id, 'pozo/end');
  await expect(primary(page, 'Start play-offs')).toBeVisible();
  await menu(page, 'One more round');
  const state = async () => {
    const s = await status(request, id);
    return [s.current_round, s.num_rounds, s.rounds_ended];
  };
  await expect.poll(state).toEqual([3, 3, false]);
  await page
    .getByRole('alert')
    .filter({ hasText: 'Round 3 drawn' })
    .getByRole('button', { name: 'Undo' })
    .click();
  await expect.poll(state).toEqual([2, 2, true]);
});

test('a refused final says why and leaves the rounds as the tap found them', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Refused final');
  await play(request, id);
  const refuse = () =>
    page.route('**/pozo/start-playoffs', (route) =>
      route.fulfill({
        status: 400,
        json: { detail: 'These play-offs do not fit the courts in play' },
      }),
    );
  await refuse();
  await openTournament(page, id, name);
  await primary(page, 'End rounds').click();
  await dialog(page).getByRole('button', { name: 'Start final' }).click();
  await expect(dialog(page)).toContainText('These play-offs do not fit the courts in play');
  // This tap ended the rounds, so they are open again.
  await expect.poll(async () => (await status(request, id)).rounds_ended).toBe(false);
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();
  await expect(primary(page, 'End rounds')).toBeVisible();

  // Rounds that were ended before the tap stay ended.
  await post(request, id, 'pozo/end');
  await primary(page, 'Start play-offs').click();
  await dialog(page).getByRole('button', { name: 'Start final' }).click();
  await expect(dialog(page)).toContainText('These play-offs do not fit the courts in play');
  expect((await status(request, id)).rounds_ended).toBe(true);
  await page.unroute('**/pozo/start-playoffs');
  await startFinal(page);
  await expect.poll(async () => (await status(request, id)).phase).toBe('playoffs');
});

test('a score corrected behind the open dialog: the final waits for the new teams', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Corrected');
  await play(request, id);
  const last = await current(request, id);
  // Without live updates the dialog keeps the teams it opened with.
  await page.route('**/api/**/events', (route) => route.abort());
  await openTournament(page, id, name);
  await primary(page, 'End rounds').click();
  const offered = await choice(page, '1').innerText();
  await post(request, id, 'pozo/record', { match_id: last[0]!.id, score1: 2, score2: 4 });
  await dialog(page).getByRole('button', { name: 'Start final' }).click();
  await expect(dialog(page)).toContainText('The teams changed; look at them again');
  await expect.poll(() => choice(page, '1').innerText()).not.toBe(offered);
  const after = await status(request, id);
  expect([after.phase, after.rounds_ended]).toEqual(['rounds', false]);

  await startFinal(page);
  const [final] = (await playoffs(request, id)).pending;
  expect(new Set([...final!.team1_ids, ...final!.team2_ids])).toEqual(
    new Set((after.playoff_teams as string[][]).slice(0, 2).flat()),
  );
});

test('a stale screen that changes a winner after the start is told why not', async ({
  page,
  request,
}) => {
  await page.setViewportSize(DESKTOP);
  const { id, name } = await createPozo(request, 'Stale');
  await play(request, id);
  // Without live updates this screen still shows the ladder.
  await page.route('**/api/**/events', (route) => route.abort());
  await openTournament(page, id, name);
  const top = (await current(request, id))[0]!;
  const card = page.locator(`[data-match-id="${top.id}"]`);
  await card.getByRole('button', { name: /^Edit score/ }).click();
  await card.getByTestId('score-1').fill('1');
  await post(request, id, 'pozo/end');
  const teams = (await status(request, id)).playoff_teams.slice(0, 2) as string[][];
  await post(request, id, 'pozo/start-playoffs', { advancing_player_ids: teams.flat() });
  await card.getByRole('button', { name: 'Save score' }).click();
  await expect(
    page.getByRole('alert').filter({
      hasText: 'The winner of the last round cannot change after the play-offs start',
    }),
  ).toBeVisible();
});

test('the TV shows the final on the top court', async ({ page, request }) => {
  await page.setViewportSize(HD);
  const { id } = await createPozo(request, 'Hall final', { player_names: NAMES });
  await play(request, id);
  await post(request, id, 'pozo/end');
  const teams = (await status(request, id)).playoff_teams.slice(0, 2) as string[][];
  await post(request, id, 'pozo/start-playoffs', { advancing_player_ids: teams.flat() });
  const [final] = (await playoffs(request, id)).pending;
  await page.goto(`/tv/${id}`);
  for (const text of [...final!.team1, ...final!.team2, 'Court 1'])
    await expect(page.locator('[data-section="courts"]')).toContainText(text);
  // A final alone is not blown up to the width of the TV.
  const drawing = page.getByTestId('tv-bracket').getByRole('img').locator('svg');
  await expect(drawing).toBeVisible();
  expect((await drawing.boundingBox())!.width).toBeLessThan(HD.width / 2);
  await shot(page, 'tv-final-1920');
  await recordPlayoff(request, id, final!);
  await expect(page.getByTestId('tv-champion')).toContainText(final!.team1.join(' & '));
  await expect(places(page)).toHaveCount(5);
  await shot(page, 'tv-finished-1920', true);
});

test('the end dialog, the play-off and the result fit 320 px in Russian', async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 320, height: 700 });
  const players = Array.from({ length: 16 }, (_, i) => `Maximiliano-Alejandro Fernández ${i + 1}`);
  const { id, name } = await createPozo(request, 'Narrow end', {
    player_names: players,
    court_names: Array.from({ length: 4 }, (_, i) => `Pista central cubierta número ${i + 1}`),
  });
  await play(request, id);
  await openTournament(page, id, name);
  await chooseLanguage(page, 'Русский');
  await primary(page, 'Завершить раунды').click();
  await expect(choice(page, '4')).toContainText('Четвертьфиналы');
  await choice(page, '4').click();
  const fits = () =>
    dialog(page).evaluate((el) =>
      [el, ...el.querySelectorAll<HTMLElement>('[class*="-body"]')].every(
        (n) => n.scrollWidth <= n.clientWidth + 1,
      ),
    );
  expect(await fits()).toBeTruthy();
  expect(await noSideScroll(page)).toBeTruthy();
  await shot(page, 'end-dialog-320-ru');
  await dialog(page).getByRole('button', { name: 'Далее: посев' }).click();
  await expect(dialog(page).getByTestId('seed-row')).toHaveCount(8);
  expect(await fits()).toBeTruthy();
  await dialog(page).getByRole('button', { name: 'Начать плей-офф' }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect(page.getByTestId('match-row').first()).toBeVisible();
  expect(await noSideScroll(page)).toBeTruthy();
  let pending = (await playoffs(request, id)).pending;
  while (pending.length) {
    for (const match of pending) await recordPlayoff(request, id, match);
    pending = (await playoffs(request, id)).pending;
  }
  await expect(page.getByTestId('final-places')).toBeVisible();
  expect(await noSideScroll(page)).toBeTruthy();
  await shot(page, 'finished-320-ru', true);
});
