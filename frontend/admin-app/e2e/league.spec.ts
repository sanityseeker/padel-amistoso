import { test, expect } from '@playwright/test';
import { adminHeaders, fillNames, loginAdmin } from './helpers';

// Dynamic League end to end on the React pages: create a league from /admin/new, draft round 1 with a
// time window, publish it, record a set score in the workspace, and read 3/1/0 league points in the
// standings. The TV page then shows the round and the league table, never a draft.

const EIGHT = ['Ana', 'Beto', 'Carla', 'Diego', 'Elena', 'Fabio', 'Gala', 'Hugo'];

interface LeagueRow {
  player: string;
  league_points: number;
  wins: number;
}

test('league: create, draft a round, publish it, score in sets and read league points', async ({
  page,
  request,
}) => {
  const name = `League ${Date.now()}`;
  await loginAdmin(page);
  await page.goto('/admin/new');
  // A league is a format of its own, next to the Mexicano.
  await page.getByRole('radio', { name: 'Dynamic League' }).click();
  await expect(page).toHaveURL(/type=league/);
  // Each format has its own form: fill it only after the league form replaced the first one.
  await expect(page.getByTestId('league-options')).toBeVisible();
  await page.getByLabel('Tournament name').fill(name);
  await fillNames(page, 'players', EIGHT.join('\n'));
  // A league has no courts and no points target; its own match format shows instead.
  await expect(page.getByLabel('Points per match')).toHaveCount(0);
  await expect(page.getByText('Assign courts')).toHaveCount(0);
  // Partners change every round here: the opponent balance is for singles and fixed pairs.
  await expect(page.getByTestId('pairing-balance')).toHaveCount(0);
  const sent = page.waitForRequest(
    (r) => r.url().endsWith('/api/tournaments/mexicano') && r.method() === 'POST',
  );
  await page.getByRole('button', { name: 'Create tournament', exact: true }).click();
  const body = (await sent).postDataJSON();
  expect(body).toMatchObject({
    league: true,
    assign_courts: false,
    court_names: [],
    league_config: { win_points: 3, third_set_loss_points: 1, loss_points: 0, best_of: 3 },
  });
  await expect(page).toHaveURL(/\/admin\/t\/[^/]+$/, { timeout: 15_000 });
  const id = page.url().split('/').pop()!;
  await expect(page.getByRole('heading', { name })).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTitle(/^Dynamic League · Padel/)).toBeVisible();

  // Draft round 1 with a deadline.
  await page.getByRole('button', { name: 'Draft round 1' }).click();
  const draftSheet = page.getByRole('dialog', { name: 'Draft round 1' });
  await draftSheet.getByLabel('Deadline').fill('2030-01-15T20:00');
  await expect(draftSheet.getByTestId('proposal').first()).toBeVisible({ timeout: 15_000 });
  await draftSheet.getByRole('button', { name: 'Create draft round' }).click();
  await expect(draftSheet).not.toBeVisible();
  const panel = page.getByTestId('league-round-panel');
  await expect(panel.getByTestId('league-round-status')).toHaveText('Draft');
  await expect(panel.getByTestId('league-round-window')).toContainText('2030');

  // A draft is hidden from everyone but the organizer.
  const anonymous = await (await request.get(`/api/tournaments/${id}/mex/matches`)).json();
  expect(anonymous.current_matches).toHaveLength(0);
  // Draft matches cannot be scored yet: the button is disabled and says why.
  const locked = page.getByRole('button', { name: /^Record score/ }).first();
  await expect(locked).toBeDisabled();
  await page.locator('[data-score-locked]').first().hover();
  await expect(page.getByText('Publish the round before scoring its matches')).toBeVisible();

  // Publish.
  await page.getByRole('button', { name: 'Publish round 1' }).click();
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(panel.getByTestId('league-round-status')).toHaveText('Published');
  await expect(page.getByRole('button', { name: 'Close round 1' })).toBeVisible();

  // Record a set score: league matches open straight in sets (no points entry).
  await page
    .getByRole('button', { name: /^Record score/ })
    .first()
    .click();
  const sheet = page.getByTestId('score-sheet');
  await expect(sheet.getByTestId('score-1')).toHaveCount(0);
  await sheet.getByTestId('set-1-1').fill('6');
  await sheet.getByTestId('set-1-2').fill('2');
  await sheet.getByTestId('set-2-1').fill('6');
  await sheet.getByTestId('set-2-2').fill('3');
  await sheet.getByRole('button', { name: 'Save score' }).click();
  await expect(sheet).not.toBeVisible();

  // Standings: the two winners have 3 league points.
  const status = await (
    await request.get(`/api/tournaments/${id}/mex/status`, {
      headers: await adminHeaders(request),
    })
  ).json();
  const winners = (status.leaderboard as LeagueRow[]).filter((r) => r.wins === 1);
  expect(winners).toHaveLength(2);
  expect(winners.every((r) => r.league_points === 3)).toBeTruthy();
  const standings = page.getByTestId('standings-pane');
  await expect(
    standings.getByRole('columnheader', { name: 'League points', exact: true }),
  ).toBeVisible();
  const winnerRow = standings.locator('tbody tr').filter({ hasText: winners[0]!.player });
  // Match counts differ after one scored match, so points per match decide the rank.
  await expect(winnerRow.locator('td[data-deciding]')).toHaveText('3.00');
  await expect(winnerRow.locator('td').filter({ hasText: /^3$/ }).first()).toBeVisible();

  // The TV page shows the published round and its window, and the league table.
  await page.goto(`/tv/${id}`);
  await expect(page.getByTestId('tv-league-window')).toContainText('2030');
  await expect(
    page.getByRole('columnheader', { name: 'League points', exact: true }),
  ).toBeVisible();
});

test('league: a "can\'t play" flag marks its match, regenerate re-pairs it, close resolves the rest', async ({
  page,
  request,
}) => {
  const headers = await adminHeaders(request);
  const name = `League flags ${Date.now()}`;
  const created = await request.post('/api/tournaments/mexicano', {
    headers,
    data: { name, player_names: EIGHT, league: true, num_rounds: 0 },
  });
  expect(created.ok()).toBeTruthy();
  const id = (await created.json()).id as string;
  const draft = await (
    await request.post(`/api/tournaments/${id}/mex/rounds/draft`, { headers, data: {} })
  ).json();
  expect(
    (await request.post(`/api/tournaments/${id}/mex/rounds/1/publish`, { headers })).ok(),
  ).toBeTruthy();
  // A player flags themselves for round 1 with their tournament token (never an admin JWT).
  const flaggedId = draft.matches[0].team1_ids[0] as string;
  const secrets = (
    await (await request.get(`/api/tournaments/${id}/player-secrets`, { headers })).json()
  ).players as Record<string, { passphrase: string; name: string }>;
  const auth = await (
    await request.post(`/api/tournaments/${id}/player-auth`, {
      data: { passphrase: secrets[flaggedId]!.passphrase },
    })
  ).json();
  const flag = await request.post(`/api/tournaments/${id}/mex/rounds/1/unavailable`, {
    headers: { Authorization: `Bearer ${auth.access_token}` },
    data: { available: false, note: 'Away' },
  });
  expect(flag.ok()).toBeTruthy();

  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await expect(page.getByRole('heading', { name })).toBeVisible();
  const panel = page.getByTestId('league-round-panel');
  await expect(panel.getByTestId('league-flags')).toContainText(secrets[flaggedId]!.name);
  await expect(panel.getByTestId('league-flags')).toContainText('Away');
  await expect(page.getByText("A player can't play")).toHaveCount(1);

  // Regenerate only the affected match: with 8 players and one away, its other three are left out.
  await panel.getByTestId('league-affected').getByRole('button', { name: 'Regenerate' }).click();
  const regen = page.getByTestId('league-regenerate-dialog');
  await expect(regen.getByRole('radio', { name: /Only matches with a player/ })).toBeChecked();
  await regen.getByRole('button', { name: 'Regenerate' }).click();
  await expect(regen).not.toBeVisible();
  await expect(page.getByText("A player can't play")).toHaveCount(0);
  await expect(panel.getByTestId('league-left-out')).toBeVisible();

  // Postpone the remaining match from its row, then close the round.
  await page.getByTestId('league-postpone').first().click();
  await expect(page.getByText('Postponed', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Close round 1' }).click();
  const close = page.getByTestId('league-close-dialog');
  await expect(close.getByText('Every match of this round is played or postponed.')).toBeVisible();
  await close.getByRole('button', { name: 'Close round' }).click();
  await expect(close).not.toBeVisible();
  await expect(panel.getByTestId('league-round-status')).toHaveText('Closed');
  await expect(page.getByRole('button', { name: 'Draft round 2' })).toBeVisible();
});

test('league: tennis singles (1v1) league is created, drafted with a left-out player and scored in sets', async ({
  page,
  request,
}) => {
  const name = `Tennis league ${Date.now()}`;
  await loginAdmin(page);
  await page.goto('/admin/new?type=league');
  await page.getByLabel('Tournament name').fill(name);
  await page
    .getByRole('radiogroup', { name: 'Sport' })
    .getByText('Tennis', { exact: true })
    .click();
  // Tennis Individual is 1 v 1 (team_mode); five players leave one out each round.
  await fillNames(page, 'players', EIGHT.slice(0, 5).join('\n'));
  await page.getByRole('radiogroup', { name: 'Deciding set' }).getByText('Match tie-break').click();
  // Singles never repeat an opponent while it can be avoided, so the repeat knobs do not apply.
  await page.getByRole('button', { name: 'Advanced settings' }).click();
  await expect(page.getByLabel('Skill gap limit')).toBeVisible();
  await expect(page.getByLabel('Opponent repeat weight')).toHaveCount(0);
  // One balance replaces them: new opponents (the default) against opponents of a similar level.
  const balance = page.getByTestId('pairing-balance');
  await expect(balance).toContainText('Always a new opponent.');
  await balance.getByRole('slider').press('ArrowRight');
  await balance.getByRole('slider').press('ArrowRight');
  await expect(balance).toContainText('Both count.');
  const sent = page.waitForRequest(
    (r) => r.url().endsWith('/api/tournaments/mexicano') && r.method() === 'POST',
  );
  await page.getByRole('button', { name: 'Create tournament', exact: true }).click();
  const body = (await sent).postDataJSON();
  expect(body).toMatchObject({
    sport: 'tennis',
    team_mode: true,
    league: true,
    assign_courts: false,
    league_config: { decider: 'match_tiebreak', pairing_closeness: 50 },
  });
  await expect(page).toHaveURL(/\/admin\/t\/[^/]+$/, { timeout: 15_000 });
  const id = page.url().split('/').pop()!;
  await expect(page.getByRole('heading', { name })).toBeVisible({ timeout: 15_000 });

  await page.getByRole('button', { name: 'Draft round 1' }).click();
  const draftSheet = page.getByRole('dialog', { name: 'Draft round 1' });
  await expect(draftSheet.getByTestId('proposal').first()).toBeVisible({ timeout: 15_000 });
  await expect(draftSheet.getByTestId('proposal-left-out').first()).toContainText('Left out:');
  await draftSheet.getByRole('button', { name: 'Create draft round' }).click();
  await expect(draftSheet).not.toBeVisible();
  await expect(page.getByTestId('league-left-out')).toBeVisible();
  await page.getByRole('button', { name: 'Publish round 1' }).click();
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(page.getByTestId('league-round-status')).toHaveText('Published');

  // A 1v1 match: one name per side; the third set is the match tie-break.
  const rows = page.getByTestId('match-row');
  await expect(rows).toHaveCount(2);
  await page
    .getByRole('button', { name: /^Record score/ })
    .first()
    .click();
  const sheet = page.getByTestId('score-sheet');
  await sheet.getByTestId('set-1-1').fill('6');
  await sheet.getByTestId('set-1-2').fill('4');
  await sheet.getByTestId('set-2-1').fill('3');
  await sheet.getByTestId('set-2-2').fill('6');
  await expect(sheet.getByText('Tie-break', { exact: true })).toBeVisible();
  await sheet.getByTestId('set-3-1').fill('10');
  await sheet.getByTestId('set-3-2').fill('7');
  await sheet.getByRole('button', { name: 'Save score' }).click();
  await expect(sheet).not.toBeVisible();

  const status = await (
    await request.get(`/api/tournaments/${id}/mex/status`, { headers: await adminHeaders(request) })
  ).json();
  const points = (status.leaderboard as { league_points: number }[])
    .map((r) => r.league_points)
    .sort();
  // Winner 3, deciding-set loser 1, everyone else 0.
  expect(points).toEqual([0, 0, 0, 1, 3]);
  // Singles standings name the column "Player", not "Team".
  await expect(
    page.getByTestId('standings-pane').getByRole('columnheader', { name: 'Player' }),
  ).toBeVisible();
});

test('league: the draft dialog counts rematches in singles', async ({ page, request }) => {
  const headers = await adminHeaders(request);
  const post = async (path: string, data: object) => {
    const r = await request.post(`/api/tournaments/${path}`, { headers, data });
    expect(r.ok(), await r.text()).toBeTruthy();
    return r.json();
  };
  // Two players can only meet each other, so round 2 has to repeat round 1.
  const { id } = await post('mexicano', {
    name: `Rematch league ${Date.now()}`,
    sport: 'tennis',
    team_mode: true,
    league: true,
    player_names: ['Ana', 'Beto'],
    num_rounds: 3,
  });
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Draft round 1' }).click();
  await expect(page.getByTestId('proposal').first()).toContainText('No rematches');

  const draft = await post(`${id}/mex/rounds/draft`, {});
  await post(`${id}/mex/rounds/1/publish`, {});
  await post(`${id}/mex/record-tennis`, {
    match_id: draft.matches[0].id,
    sets: [
      [6, 4],
      [6, 3],
    ],
  });
  await post(`${id}/mex/rounds/1/close`, { resolutions: {} });
  await page.reload();
  await page.getByRole('button', { name: 'Draft round 2' }).click();
  const proposal = page.getByTestId('proposal').first();
  await expect(proposal.getByText('1 rematch', { exact: true })).toBeVisible({ timeout: 15_000 });
  await expect(proposal).not.toContainText('repeats');
});

test('league: the organizer chooses whether walkover wins count in the standings', async ({
  page,
  request,
}) => {
  const headers = await adminHeaders(request);
  const post = async (path: string, data: object) => {
    const r = await request.post(`/api/tournaments/${path}`, { headers, data });
    expect(r.ok(), await r.text()).toBeTruthy();
    return r.json();
  };
  const { id } = await post('mexicano', {
    name: `Walkover league ${Date.now()}`,
    sport: 'tennis',
    team_mode: true,
    league: true,
    player_names: ['Ana', 'Beto'],
    num_rounds: 3,
  });
  const draft = await post(`${id}/mex/rounds/draft`, {});
  await post(`${id}/mex/rounds/1/publish`, {});
  const match = draft.matches[0];
  await post(`${id}/mex/rounds/1/close`, {
    resolutions: { [match.id]: { action: 'walkover', winner_team: 1 } },
  });
  const winnerPoints = async () => {
    const status = await (await request.get(`/api/tournaments/${id}/mex/status`)).json();
    return status.leaderboard.find((r: LeagueRow) => r.player === match.team1[0]).league_points;
  };
  expect(await winnerPoints()).toBe(0);

  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('tab', { name: 'Scoring' }).click();
  const toggle = page.getByLabel('Count walkover wins in the standings');
  await expect(toggle).not.toBeChecked();
  await toggle.click();
  await expect(toggle).toBeChecked();
  await expect.poll(winnerPoints).toBe(3);
});

test('league: the organizer changes the opponent balance while a singles league runs', async ({
  page,
  request,
}) => {
  const headers = await adminHeaders(request);
  const created = await request.post('/api/tournaments/mexicano', {
    headers,
    data: {
      name: `Balance league ${Date.now()}`,
      sport: 'tennis',
      team_mode: true,
      league: true,
      player_names: EIGHT,
      num_rounds: 0,
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const { id } = await created.json();
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: 'Tournament settings' });
  await drawer.getByRole('tab', { name: 'Pairing' }).click();
  const balance = drawer.getByTestId('pairing-balance');
  await expect(balance).toContainText('Always a new opponent.');
  const saved = page.waitForResponse((r) => r.url().endsWith('/mex/league-settings'));
  await balance.getByRole('slider').press('End');
  expect((await saved).ok()).toBeTruthy();
  await expect(balance).toContainText('Always the nearest level.');
  const status = await (await request.get(`/api/tournaments/${id}/mex/status`)).json();
  expect(status.league_config.pairing_closeness).toBe(100);
});
