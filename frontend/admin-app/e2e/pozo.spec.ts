import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { adminHeaders, chooseLanguage, expectFooter, openTournament } from './helpers';

// The organizer's ladder: a Pozo run from a phone, courtside.

const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 900 };
const NAMES = ['Ana', 'Beto', 'Carla', 'Diego', 'Elena', 'Fabio', 'Gala', 'Hugo', 'Ines'];
const stamp = () => `${Date.now()}-${Math.floor(Math.random() * 1000)}`;

interface Match {
  id: string;
  position: number;
  round_number: number;
  team1: string[];
  team2: string[];
  team1_ids: string[];
  team2_ids: string[];
  score: [number, number] | null;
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
      num_rounds: 3,
      ...extra,
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  return { id: (await created.json()).id as string, name, headers };
}

const status = async (request: APIRequestContext, id: string) =>
  (await request.get(`/api/tournaments/${id}/pozo/status`)).json();
const currentMatches = async (request: APIRequestContext, id: string) =>
  (await (await request.get(`/api/tournaments/${id}/pozo/matches`)).json())
    .current_matches as Match[];
const post = async (request: APIRequestContext, id: string, path: string, data: object = {}) => {
  const r = await request.post(`/api/tournaments/${id}/pozo/${path}`, {
    headers: await adminHeaders(request),
    data,
  });
  expect(r.ok(), `${path}: ${await r.text()}`).toBeTruthy();
};
const draw = (request: APIRequestContext, id: string, current: number) =>
  post(request, id, 'next-round', { expected_round: current });
async function scoreAll(request: APIRequestContext, id: string, score: [number, number] = [4, 2]) {
  for (const m of await currentMatches(request, id))
    await post(request, id, 'record', { match_id: m.id, score1: score[0], score2: score[1] });
}

const court = (page: Page, position: number) =>
  page.locator(`[data-testid="match-row"][data-position="${position}"]`);
const actionBar = (page: Page) => page.getByTestId('action-bar');
const next = (page: Page, name: string) =>
  actionBar(page).getByRole('button', { name, exact: true });
const toast = (page: Page, text: string | RegExp) =>
  page.getByRole('alert').filter({ hasText: text }).last();
const dialog = (page: Page) => page.getByRole('dialog');
const noSideScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);

async function score(page: Page, position: number, a: number, b: number) {
  await court(page, position)
    .getByRole('button', { name: /^(Record|Edit) score/ })
    .click();
  await dialog(page).getByTestId('score-1').fill(String(a));
  await dialog(page).getByTestId('score-2').fill(String(b));
  await dialog(page).getByRole('button', { name: 'Save score', exact: true }).click();
  await expect(dialog(page)).toHaveCount(0);
}

async function quickScore(page: Page, position: number, a: number, b: number) {
  await court(page, position).getByTestId('quick-score-1').fill(String(a));
  await court(page, position).getByTestId('quick-score-2').fill(String(b));
  await court(page, position).getByTestId('quick-score-save').click();
}

async function menu(page: Page, item: string | RegExp) {
  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await page.getByRole('menuitem', { name: item }).click();
}

const showRound = (page: Page, round: number) =>
  page.getByRole('radiogroup', { name: 'Round' }).getByText(`R${round}`, { exact: true }).click();

test('a whole Pozo from a phone: draw, scores, undo, redraw, walkover, late player, finish', async ({
  page,
  request,
}) => {
  test.slow();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Phone ladder', {
    player_names: NAMES,
    round_timer_minutes: 10,
  });
  await openTournament(page, id, name);

  await expect(page.getByText('The first round draws the players at random.')).toBeVisible();
  await next(page, 'Start first round').click();
  await expect(court(page, 1)).toContainText('Top court');
  await expect(court(page, 2)).toContainText('Court 2');
  await expect(page.getByTestId('resting')).toContainText('(next: Court 2)');
  await expect(court(page, 1)).toBeInViewport();

  // The timer starts from here and leaves the courts on the first screen.
  const timer = page.getByTestId('round-timer');
  await expect(timer).toHaveAttribute('data-state', 'ready');
  await timer.getByRole('button', { name: 'Start', exact: true }).click();
  await expect(timer).toHaveAttribute('data-state', 'running');
  await expect(court(page, 1)).toBeInViewport({ ratio: 1 });

  await expect(next(page, 'Next round')).toBeDisabled();
  await expect(page.getByTestId('next-step-reason')).toHaveText('2 matches still to play');
  // A level score is refused at the field.
  await court(page, 1)
    .getByRole('button', { name: /^Record score/ })
    .click();
  await dialog(page).getByTestId('score-1').fill('3');
  await expect(dialog(page).getByTestId('score-2')).toHaveValue('');
  await dialog(page).getByTestId('score-2').fill('3');
  await dialog(page).getByRole('button', { name: 'Save score', exact: true }).click();
  await expect(dialog(page).getByRole('alert')).toHaveText(
    'A match cannot end level. Play a golden point.',
  );
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();

  await score(page, 1, 4, 2);
  await expect(page.getByTestId('next-step-reason')).toHaveText('1 match still to play');
  await score(page, 2, 5, 1);

  await next(page, 'Next round').click();
  await expect.poll(async () => (await status(request, id)).current_round).toBe(2);
  await toast(page, 'Round 2 drawn').getByRole('button', { name: 'Undo' }).click();
  await expect.poll(async () => (await status(request, id)).current_round).toBe(1);
  await next(page, 'Next round').click();
  await expect.poll(async () => (await status(request, id)).current_round).toBe(2);
  await expect(page.getByText('New partners this round')).toBeVisible();
  await expect(
    court(page, 1)
      .getByText(/moved up|stayed/)
      .first(),
  ).toBeAttached();

  // The other side won court 1 of round 1: round 2 can be drawn again from that result.
  await showRound(page, 1);
  await expect(page.getByTestId('round-timer')).toHaveCount(0);
  const losers = (await court(page, 1).getByTestId('court-team-2').innerText()).split(/\n/)[0]!;
  await score(page, 1, 2, 4);
  await page.getByRole('button', { name: 'Draw round 2 again' }).click();
  await expect(page.getByTestId('redraw-offer')).toHaveCount(0);
  await showRound(page, 2);
  await expect(court(page, 1)).toContainText(losers.trim());

  // One side did not finish.
  await court(page, 2)
    .getByRole('button', { name: /^Match options/ })
    .click();
  await page
    .getByRole('menuitem', { name: /^Win for/ })
    .first()
    .click();
  await expect(court(page, 2)).toContainText('W/O');

  // A late player waits with the resting ones.
  await page.getByRole('tab', { name: 'Players' }).click();
  await page.getByRole('button', { name: 'Add player' }).click();
  await dialog(page).getByLabel('Player name').fill('Zoe Late');
  await dialog(page).getByRole('button', { name: 'Add player' }).click();
  await dialog(page).getByRole('button', { name: 'Done' }).click();
  await page.getByRole('tab', { name: 'Courts' }).click();
  await expect(page.getByTestId('resting')).toContainText('Zoe Late');

  await score(page, 1, 6, 3);
  await next(page, 'Next round').click();
  await expect.poll(async () => (await status(request, id)).current_round).toBe(3);
  await expect(court(page, 1)).not.toContainText('W/O');
  await score(page, 1, 4, 1);
  await score(page, 2, 4, 3);

  // The last round: the main button ends the rounds, one more round waits in the menu.
  await next(page, 'End rounds').click();
  await expect(dialog(page)).toContainText('Finish without play-offs');
  // Closing the dialog ends nothing.
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();
  expect((await status(request, id)).rounds_ended).toBe(false);
  await menu(page, 'One more round');
  await expect.poll(async () => (await status(request, id)).current_round).toBe(4);
  expect((await status(request, id)).num_rounds).toBe(4);
  // Undo of that draw takes the extra round back too.
  await toast(page, 'Round 4 drawn').getByRole('button', { name: 'Undo' }).click();
  await expect
    .poll(async () => {
      const s = await status(request, id);
      return [s.current_round, s.num_rounds];
    })
    .toEqual([3, 3]);

  await page.getByRole('tab', { name: 'Standings' }).click();
  const rows = page.getByTestId('ladder-row');
  await expect(rows).toHaveCount(10);
  // Partners share a place.
  await expect(rows.nth(0).locator('td').first()).toHaveText('1');
  await expect(rows.nth(1).locator('td').first()).toHaveText('1');
  await expect(rows.nth(0).getByTestId('court-path')).toContainText('›');
  expect(await noSideScroll(page)).toBe(true);
  await page.getByRole('tab', { name: 'Courts' }).click();

  await next(page, 'End rounds').click();
  await dialog(page).getByTestId('end-choice-finish').click();
  await dialog(page).getByRole('button', { name: 'Finish tournament' }).click();
  await expect.poll(async () => (await status(request, id)).phase).toBe('finished');
  await expect(page.getByTestId('phase-note')).toContainText('finished from the standings');
  await expectFooter(page);
  expect(errors).toEqual([]);
});

test('scores entered quickly leave one message with Undo, next to the drawn round', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Quick phone', {
    player_names: Array.from({ length: 16 }, (_, i) => `Q${i + 1}`),
    court_names: ['Court 1', 'Court 2', 'Court 3', 'Court 4'],
  });
  await openTournament(page, id, name);
  await next(page, 'Start first round').click();
  await expect(toast(page, 'Round 1 drawn')).toBeVisible();
  for (const [position, a] of [4, 5, 6, 7].entries()) {
    await score(page, position + 1, a, 1);
    await expect(toast(page, `Saved ${a}-1`)).toBeVisible();
  }
  const saved = page.getByRole('alert').filter({ hasText: 'Saved' });
  await expect(saved).toHaveCount(1);
  await expect(saved).toContainText('Saved 7-1');
  await expect(toast(page, 'Round 1 drawn').getByRole('button', { name: 'Undo' })).toBeVisible();
  // An older score is changed on its card.
  await expect(court(page, 1).getByRole('button', { name: /^Edit score/ })).toBeVisible();
  // Undo takes back the newest one only.
  await saved.getByRole('button', { name: 'Undo' }).click();
  await expect
    .poll(async () => (await currentMatches(request, id)).filter((m) => m.score).length)
    .toBe(3);
});

test('the interval of two rounds is announced one round ahead', async ({ page, request }) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Interval', { shuffle_every: 2, num_rounds: 5 });
  await openTournament(page, id, name);
  await next(page, 'Start first round').click();
  const announced = page.getByText('New partners in the next round');
  const now = page.getByText('New partners this round');
  await expect(page.getByTestId('next-shuffle')).toHaveText('Partners change again in round 3');
  await scoreAll(request, id);
  await next(page, 'Next round').click();
  await expect(announced).toBeVisible();
  await expect(now).toHaveCount(0);
  await scoreAll(request, id);
  await next(page, 'Next round').click();
  await expect(now).toBeVisible();
  await expect(page.getByTestId('next-shuffle')).toHaveText('Partners change again in round 5');
  // The menu takes back a round that has no result.
  await menu(page, 'Undo round 3');
  await expect(announced).toBeVisible();
});

test('when the total time is up the main button ends the rounds', async ({ page, request }) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Time up', {
    num_rounds: 0,
    time_limit_minutes: 15,
  });
  await draw(request, id, 0);
  await scoreAll(request, id);
  await page.clock.install();
  await openTournament(page, id, name);
  await expect(page.getByTestId('time-left')).toHaveText('Time left: 15 min');
  await expect(next(page, 'Next round')).toBeEnabled();
  await page.clock.fastForward('16:00');
  await expect(page.getByTestId('time-left')).toHaveText('The total time is up');
  await expect(next(page, 'End rounds')).toBeVisible();
  await menu(page, 'One more round');
  await expect.poll(async () => (await status(request, id)).current_round).toBe(2);
});

test('desktop: quick entry on the court cards', async ({ page, request }) => {
  await page.setViewportSize(DESKTOP);
  const { id, name } = await createPozo(request, 'Desktop');
  await openTournament(page, id, name);
  await page.getByRole('button', { name: 'Start first round' }).click();
  await court(page, 1).getByTestId('quick-score-1').fill('4');
  // The other side is never filled in: a ladder match has no fixed total.
  await expect(court(page, 1).getByTestId('quick-score-2')).toHaveValue('');
  await court(page, 1).getByTestId('quick-score-2').fill('4');
  await expect(court(page, 1).getByRole('alert')).toHaveText(
    'A match cannot end level. Play a golden point.',
  );
  await expect(court(page, 1).getByTestId('quick-score-save')).toBeDisabled();
  await court(page, 1).getByTestId('quick-score-2').fill('2');
  await court(page, 1).getByTestId('quick-score-save').click();
  await expect(court(page, 1)).toHaveAttribute('data-status', 'completed');
  // Undo of a first score makes the match unplayed again.
  await toast(page, 'Saved 4-2').getByRole('button', { name: 'Undo' }).click();
  await expect(court(page, 1).getByTestId('quick-score')).toBeVisible();
  await quickScore(page, 1, 4, 2);
  await quickScore(page, 2, 2, 4);
  await page.getByRole('button', { name: 'Next round', exact: true }).click();
  await expect.poll(async () => (await status(request, id)).current_round).toBe(2);

  // Correcting inside the card.
  await showRound(page, 1);
  await court(page, 2)
    .getByRole('button', { name: /^Edit score/ })
    .click();
  await court(page, 2).getByTestId('score-1').fill('1');
  await court(page, 2).getByRole('button', { name: 'Save score' }).click();
  await expect(court(page, 2).getByTestId('court-team-1')).toContainText('1');
  await expect(page.getByTestId('redraw-offer')).toHaveCount(0);
});

test('two organizers: a stale round is refused and the fresh one shown', async ({
  page,
  browser,
  request,
}) => {
  const { id, name } = await createPozo(request, 'Two organizers');
  await draw(request, id, 0);
  await scoreAll(request, id);
  const other = await browser.newContext({ viewport: PHONE });
  const second = await other.newPage();
  // Without live updates the second screen stays on the old round.
  await second.route('**/api/**/events', (route) => route.abort());
  await openTournament(second, id, name);
  await expect(next(second, 'Next round')).toBeEnabled();

  await page.setViewportSize(PHONE);
  await openTournament(page, id, name);
  await next(page, 'Next round').click();
  await expect.poll(async () => (await status(request, id)).current_round).toBe(2);

  await next(second, 'Next round').click();
  await expect(toast(second, 'The round changed; look at it again')).toBeVisible();
  await expect(second.getByTestId('workspace-header')).toContainText('Round 2 of 3');
  expect((await status(request, id)).current_round).toBe(2);
  await other.close();
});

test('a score kept offline is sent later, also after the next round was drawn', async ({
  page,
  context,
  request,
}) => {
  await page.setViewportSize(DESKTOP);
  const { id, name } = await createPozo(request, 'Offline');
  await draw(request, id, 0);
  await openTournament(page, id, name);
  await context.setOffline(true);
  await quickScore(page, 1, 4, 2);
  await expect(court(page, 1).getByTestId('unsent-score')).toContainText('Not sent yet: 4-2');
  await context.setOffline(false);
  await expect.poll(async () => (await currentMatches(request, id))[0]!.score).toEqual([4, 2]);
  await quickScore(page, 2, 4, 2);
  await page.getByRole('button', { name: 'Next round', exact: true }).click();
  await expect.poll(async () => (await status(request, id)).current_round).toBe(2);

  // A correction of round 1 entered offline: it arrives after round 2 exists.
  await showRound(page, 1);
  await court(page, 1)
    .getByRole('button', { name: /^Edit score/ })
    .click();
  await context.setOffline(true);
  await court(page, 1).getByTestId('score-1').fill('1');
  await court(page, 1).getByRole('button', { name: 'Save score' }).click();
  await expect(court(page, 1).getByTestId('unsent-score')).toContainText('1-2');
  await expect(page.getByTestId('redraw-offer')).toHaveCount(0);
  await context.setOffline(false);
  await expect(page.getByTestId('redraw-offer')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Draw round 2 again' })).toBeVisible();
});

test('fixed teams join and leave as a team', async ({ page, request }) => {
  await page.setViewportSize(PHONE);
  const teams = Array.from({ length: 5 }, (_, i) => [`A${i}`, `B${i}`]);
  const { id, name } = await createPozo(request, 'Teams', {
    player_names: teams.flat(),
    teams,
    team_mode: true,
    shuffle_every: 0,
  });
  await openTournament(page, id, name);
  await page.getByRole('tab', { name: 'Players' }).click();
  await page.getByRole('button', { name: 'Add team' }).click();
  await dialog(page).getByLabel('Team name').fill('Late pair');
  await dialog(page).getByLabel('Player 1').fill('Lia');
  await dialog(page).getByLabel('Player 2').fill('Max');
  await dialog(page).getByRole('button', { name: 'Add team' }).click();
  await expect(dialog(page)).toContainText('Lia');
  await expect(dialog(page)).toContainText('Max');
  await dialog(page).getByRole('button', { name: 'Done' }).click();
  await expect(page.getByTestId('code-row')).toHaveCount(12);
  await page.getByRole('button', { name: 'Player options: Lia' }).click();
  await page.getByRole('menuitem', { name: 'Remove team from event' }).click();
  await expect(dialog(page)).toContainText('Remove Late pair?');
  await dialog(page).getByRole('button', { name: 'Remove', exact: true }).click();
  await expect(page.getByTestId('code-row')).toHaveCount(10);

  // A team in an open match cannot leave: the server's reason is shown.
  await draw(request, id, 0);
  const playing = (await currentMatches(request, id))[0]!.team1[0]!;
  const member = `A${NAMESAKE(playing)}`;
  await page.reload();
  await page.getByRole('tab', { name: 'Players' }).click();
  await page.getByRole('button', { name: `Player options: ${member}` }).click();
  await page.getByRole('menuitem', { name: 'Remove team from event' }).click();
  await dialog(page).getByRole('button', { name: 'Remove', exact: true }).click();
  await expect(dialog(page)).toContainText("Enter the result of this player's match first");
});

/** The number of a team named "A3 & B3". */
const NAMESAKE = (team: string) => /\d+/.exec(team)![0];

test('settings: courts change order, rounds and interval apply from the next round', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Settings', { round_timer_minutes: 10 });
  await draw(request, id, 0);
  await openTournament(page, id, name);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const settings = page.getByRole('dialog', { name: 'Tournament settings' });
  await settings.getByRole('tab', { name: 'Courts and rounds' }).click();
  await settings.getByRole('textbox', { name: 'Rounds', exact: true }).fill('6');
  await settings.getByLabel(/^New partners every/).fill('3');
  await settings.getByLabel('Minutes per match').fill('12');
  await settings.getByRole('button', { name: 'Save', exact: true }).click();
  await expect
    .poll(async () => {
      const s = await status(request, id);
      return [s.num_rounds, s.shuffle_every];
    })
    .toEqual([6, 3]);
  await expect
    .poll(
      async () => (await (await request.get(`/api/tournaments/${id}/round-timer`)).json()).minutes,
    )
    .toBe(12);
  await settings.getByRole('button', { name: 'Move court 2 up' }).click();
  await settings.getByRole('button', { name: 'Save courts' }).click();
  await expect
    .poll(async () => (await status(request, id)).courts.map((c: { name: string }) => c.name))
    .toEqual(['Court 2', 'Court 1']);
});

test('ten courts and long names fit a 320 px screen in Russian', async ({ page, request }) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.setViewportSize({ width: 320, height: 700 });
  const players = Array.from({ length: 42 }, (_, i) => `Maximiliano-Alejandro Fernández ${i + 1}`);
  const courts = Array.from(
    { length: 10 },
    (_, i) => `Pista central cubierta del polideportivo ${i + 1}`,
  );
  const { id, name } = await createPozo(request, 'Long names', {
    player_names: players,
    court_names: courts,
    round_timer_minutes: 15,
    time_limit_minutes: 120,
  });
  await draw(request, id, 0);
  await openTournament(page, id, name);
  await chooseLanguage(page, 'Русский');
  await expect(page.getByTestId('match-row')).toHaveCount(10);
  await expect(page.getByTestId('resting')).toContainText('Отдыхают');
  expect(await noSideScroll(page)).toBe(true);
  await scoreAll(request, id);
  await draw(request, id, 1);
  await expect(page.getByText('В этом раунде новые партнёры')).toBeVisible();
  expect(await noSideScroll(page)).toBe(true);
  for (const tab of ['Таблица', 'Игроки']) {
    await page.getByRole('tab', { name: tab }).click();
    await expect(page.getByRole('tabpanel')).toBeVisible();
    expect(await noSideScroll(page), tab).toBe(true);
  }
  expect(errors).toEqual([]);
});

test('desktop: each score box ends the row of its team', async ({ page, request }) => {
  await page.setViewportSize(DESKTOP);
  const { id, name } = await createPozo(request, 'Score rows');
  await draw(request, id, 0);
  await openTournament(page, id, name);
  const card = court(page, 1);
  for (const side of [1, 2]) {
    const row = card.getByTestId(`court-team-${side}`);
    const box = row.getByTestId(`quick-score-${side}`);
    const team = (await currentMatches(request, id))[0]![side === 1 ? 'team1' : 'team2'];
    await expect(box).toHaveAccessibleName(`Score: ${team.join(' & ')}`);
    const [rowBox, boxBox] = [(await row.boundingBox())!, (await box.boundingBox())!];
    expect(boxBox.x + boxBox.width).toBeGreaterThan(rowBox.x + rowBox.width - 8);
  }
  // Keyboard order: team 1, team 2, Save.
  await card.getByTestId('quick-score-1').fill('4');
  await page.keyboard.press('Tab');
  await expect(card.getByTestId('quick-score-2')).toBeFocused();
  await page.keyboard.type('2');
  await page.keyboard.press('Tab');
  await expect(card.getByTestId('quick-score-save')).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(card).toHaveAttribute('data-status', 'completed');
});

test('a long name wraps and the score box keeps its width', async ({ page, request }) => {
  await page.setViewportSize({ width: 768, height: 900 });
  const { id, name } = await createPozo(request, 'Long box', {
    player_names: Array.from({ length: 40 }, (_, i) => `Александра Константинопольская ${i + 1}`),
    court_names: Array.from({ length: 10 }, (_, i) => `Court ${i + 1}`),
  });
  await draw(request, id, 0);
  await openTournament(page, id, name);
  const boxes = page.getByTestId(/^quick-score-[12]$/);
  await expect(boxes).toHaveCount(20);
  // A box as wide as its style says, on every card, with room for its digits.
  const narrow = () =>
    boxes.evaluateAll((inputs) =>
      inputs
        .filter((el) => el.getBoundingClientRect().width < 59 || el.scrollWidth > el.clientWidth)
        .map((el) => el.getBoundingClientRect().width),
    );
  for (const width of [768, 1024, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await narrow(), `${width}`).toEqual([]);
    expect(await noSideScroll(page), `${width}`).toBe(true);
  }
});

test('the TV aligns every line of a long name with its team', async ({ page, request }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  const { id } = await createPozo(request, 'Long TV', {
    player_names: Array.from(
      { length: 40 },
      (_, i) => `Maximiliano-Alejandro Fernández de la Santísima Trinidad ${i + 1}`,
    ),
    court_names: Array.from({ length: 10 }, (_, i) => `Court ${i + 1}`),
  });
  await draw(request, id, 0);
  /** Per name that wraps on a side: how far apart its lines end (right) or start (left). */
  const spread = (side: 1 | 2, edge: 'left' | 'right') =>
    page
      .getByTestId(`tv-team-${side}`)
      .locator('button')
      .evaluateAll(
        (names, edge) =>
          names.flatMap((name) => {
            const range = document.createRange();
            range.selectNodeContents(name);
            const lines = [...range.getClientRects()].map((r) => r[edge]);
            return lines.length > 1 ? [Math.max(...lines) - Math.min(...lines)] : [];
          }),
        edge,
      );
  await page.goto(`/tv/${id}`);
  await expect(page.getByTestId('tv-ladder-court')).toHaveCount(10);
  for (const [width, edge] of [
    [1920, 'right'],
    [390, 'left'],
  ] as const) {
    await page.setViewportSize({ width, height: 1080 });
    const gaps = await spread(2, edge);
    expect(gaps.length, `${width}: a name wraps`).toBeGreaterThan(0);
    // A space at a line break takes part in the box of its line.
    expect(Math.max(...gaps), `${width}`).toBeLessThan(12);
  }
});

test('before a round is complete the table shows courts, and rest only for who rests', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'First table', {
    player_names: NAMES,
    court_names: ['Centre', 'Garden'],
  });
  await openTournament(page, id, name);
  await page.getByRole('tab', { name: 'Standings' }).click();
  const cells = page.getByTestId('ladder-court');
  // No round yet: nobody rests and nobody has a court.
  await expect(cells).toHaveText(Array(9).fill('—'));
  await draw(request, id, 0);
  await page.reload();
  await page.getByRole('tab', { name: 'Standings' }).click();
  await expect(cells.filter({ hasText: /^(Centre|Garden)$/ })).toHaveCount(8);
  await expect(cells.filter({ hasText: /^Rest$/ })).toHaveCount(1);
  // One result: still no places.
  const [top] = await currentMatches(request, id);
  await post(request, id, 'record', { match_id: top!.id, score1: 4, score2: 1 });
  await page.reload();
  await page.getByRole('tab', { name: 'Standings' }).click();
  await expect(page.getByTestId('ladder-row').locator('td:first-child')).toHaveText(
    Array(9).fill('—'),
  );
  await page.getByRole('tab', { name: 'Courts' }).click();
  // Who rests reads the name of the court, not its number on the ladder.
  await expect(page.getByTestId('resting')).toContainText('(next: Garden)');
});

test('the offer to draw again survives a reload', async ({ page, request }) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Redraw reload');
  await draw(request, id, 0);
  await scoreAll(request, id);
  const [top] = await currentMatches(request, id);
  await draw(request, id, 1);
  await openTournament(page, id, name);
  await expect(page.getByTestId('redraw-offer')).toHaveCount(0);
  // Another device corrects the winner of round 1.
  await post(request, id, 'record', { match_id: top!.id, score1: 2, score2: 4 });
  await expect(page.getByTestId('redraw-offer')).toBeVisible();
  await page.reload();
  await page.getByRole('button', { name: 'Draw round 2 again' }).click();
  await expect(page.getByTestId('redraw-offer')).toHaveCount(0);
  await page.reload();
  await expect(court(page, 1)).toBeVisible();
  await expect(page.getByTestId('redraw-offer')).toHaveCount(0);
});

test('the timer is one row on a phone in every state and language', async ({ page, request }) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Narrow timer', { round_timer_minutes: 180 });
  await draw(request, id, 0);
  await openTournament(page, id, name);

  const headers = await adminHeaders(request);
  const panel = page.getByTestId('round-timer');
  let over = false;
  await page.route('**/round-timer', async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({
      response,
      json: over ? { ...body, state: 'finished', remaining_seconds: 0 } : body,
    });
  });

  for (const language of ['en', 'es', 'ru']) {
    await page.evaluate((l) => localStorage.setItem('amistoso-lang', l), language);
    for (const state of ['ready', 'running', 'paused', 'finished']) {
      over = state === 'finished';
      const action = state === 'running' ? 'start' : state === 'paused' ? 'pause' : 'reset';
      await request.post(`/api/tournaments/${id}/round-timer`, { headers, data: { action } });
      await page.reload();
      await expect(panel).toHaveAttribute('data-state', state);
      const reset = panel.getByRole('button', { name: /^(Reset|Reiniciar|Сбросить)$/ });
      const where = `${language} ${state}`;
      expect((await panel.boundingBox())!.height, where).toBeLessThan(80);
      expect((await reset.boundingBox())!.height, where).toBeGreaterThanOrEqual(44);
      expect((await reset.boundingBox())!.width, where).toBeGreaterThanOrEqual(44);
      if (state === 'ready')
        expect(
          await panel.locator('input').evaluate((el) => el.scrollWidth <= el.clientWidth),
          where,
        ).toBe(true);
    }
  }
});

test('the timer controls never cover each other, on a narrow panel or with large text', async ({
  page,
  request,
}) => {
  test.slow();
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Crowded timer', { round_timer_minutes: 180 });
  await draw(request, id, 0);
  await openTournament(page, id, name);

  const headers = await adminHeaders(request);
  const panel = page.getByTestId('round-timer');
  let over = false;
  await page.route('**/round-timer', async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({
      response,
      json: over ? { ...body, state: 'finished', remaining_seconds: 0 } : body,
    });
  });
  /** What covers what, what leaves the panel and what is cut off. */
  const faults = () =>
    panel.evaluate((el) => {
      const parts = [
        ...el.querySelectorAll<HTMLElement>('[role="timer"], [role="status"], input, button'),
      ].filter((n) => !n.closest('.mantine-NumberInput-section'));
      const name = (n: HTMLElement) =>
        n.getAttribute('aria-label') || n.textContent || n.getAttribute('role') || n.tagName;
      const frame = el.getBoundingClientRect();
      const found: string[] = [];
      parts.forEach((a, i) => {
        const one = a.getBoundingClientRect();
        if (one.left < frame.left - 1 || one.right > frame.right + 1)
          found.push(`${name(a)} leaves the panel`);
        const label = a.querySelector<HTMLElement>('.mantine-Button-label') ?? a;
        if (label.scrollWidth > label.clientWidth + 1) found.push(`${name(a)} is cut off`);
        for (const b of parts.slice(i + 1)) {
          const two = b.getBoundingClientRect();
          const x = Math.min(one.right, two.right) - Math.max(one.left, two.left);
          const y = Math.min(one.bottom, two.bottom) - Math.max(one.top, two.top);
          if (x > 1 && y > 1) found.push(`${name(a)} covers ${name(b)}`);
        }
      });
      return found;
    });

  // Window widths, then the narrowest panel on a phone and on a desktop.
  const sizes: [number, number?][] = [[320], [390], [768], [1280], [320, 280], [1280, 280]];
  for (const language of ['en', 'es', 'ru']) {
    await page.evaluate((l) => localStorage.setItem('amistoso-lang', l), language);
    for (const state of ['ready', 'running', 'paused', 'finished']) {
      over = state === 'finished';
      const action = state === 'running' ? 'start' : state === 'paused' ? 'pause' : 'reset';
      await request.post(`/api/tournaments/${id}/round-timer`, { headers, data: { action } });
      await page.reload();
      await expect(panel).toHaveAttribute('data-state', state);
      for (const [width, frame] of sizes) {
        await page.setViewportSize({ width, height: 844 });
        for (const text of ['100%', '150%']) {
          await page.evaluate((size) => (document.documentElement.style.fontSize = size), text);
          await panel.evaluate((el, w) => (el.style.width = w ? `${w}px` : ''), frame);
          const where = `${language} ${state} ${width}/${frame ?? 'own'} ${text}`;
          expect.soft(await faults(), where).toEqual([]);
        }
      }
    }
  }
});

test('the +/- buttons of the desktop score editor work and leave the score readable', async ({
  page,
  request,
}) => {
  test.slow();
  await page.setViewportSize(DESKTOP);
  const { id, name } = await createPozo(request, 'Stepper ladder', {
    player_names: Array.from({ length: 16 }, (_, i) => `Player ${i + 1}`),
    court_names: ['Court 1', 'Court 2', 'Court 3', 'Court 4'],
  });
  await draw(request, id, 0);
  await openTournament(page, id, name);
  await court(page, 1)
    .getByRole('button', { name: /^More scoring options/ })
    .click();
  const form = court(page, 1).getByTestId('score-sheet');
  const fields = [form.getByTestId('score-1'), form.getByTestId('score-2')];
  const plus = form.getByRole('button', { name: /^Increase/ });
  const minus = form.getByRole('button', { name: /^Decrease/ });
  // Two digits fit between the buttons, also in the narrow cards of a full row.
  for (const width of [768, 900, 1024, 1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    for (const field of fields)
      await expect
        .poll(() =>
          field.evaluate((el) => {
            const css = getComputedStyle(el);
            return el.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
          }),
        )
        .toBeGreaterThan(40);
  }

  for (let i = 0; i < 4; i++) await plus.nth(0).click();
  await expect(fields[0]).toHaveValue('4');
  await minus.nth(0).click();
  await expect(fields[0]).toHaveValue('3');
  await plus.nth(1).click();
  await expect(fields[1]).toHaveValue('1');
  await expect(fields[0]).toHaveValue('3');
  await form.getByRole('button', { name: 'Save score', exact: true }).click();
  await expect(court(page, 1).getByTestId('court-team-1')).toContainText('3');
});

test('the scoring tab changes what the rounds count, also after a score', async ({
  page,
  request,
}) => {
  await page.setViewportSize(DESKTOP);
  const { id, name } = await createPozo(request, 'Unit');
  await draw(request, id, 0);
  await scoreAll(request, id);
  await openTournament(page, id, name);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const settings = page.getByRole('dialog', { name: 'Tournament settings' });
  await settings.getByRole('tab', { name: 'Scoring' }).click();
  const rounds = settings.getByRole('radiogroup', { name: 'Rounds', exact: true });
  await expect(rounds.getByRole('radio', { name: 'Games' })).toBeChecked();
  await rounds.getByText('Points', { exact: true }).click();
  await expect.poll(async () => (await status(request, id)).unit).toBe('points');
  await expect(rounds.getByRole('radio', { name: 'Points' })).toBeChecked();
});
