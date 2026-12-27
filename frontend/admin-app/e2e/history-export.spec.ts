import { readFileSync } from 'node:fs';
import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { adminHeaders, createTournament, loginAdmin, patchTvSettings } from './helpers';

// Group stage and Mexicano rounds stay readable after the play-offs start (Player Hub, TV,
// workspace), and the export covers every phase and both stages.

interface M {
  id: string;
  status: string;
}

async function finishGroups(request: APIRequestContext, id: string) {
  const headers = await adminHeaders(request);
  for (let round = 0; round < 8; round++) {
    const groups = await (await request.get(`/api/tournaments/${id}/gp/groups`)).json();
    for (const list of Object.values(groups.matches as Record<string, M[]>))
      for (const m of list.filter((x) => x.status !== 'completed'))
        expect(
          (
            await request.post(`/api/tournaments/${id}/gp/record-group`, {
              headers,
              data: { match_id: m.id, score1: 21, score2: 10 },
            })
          ).ok(),
        ).toBeTruthy();
    if (!groups.has_more_rounds) break;
    expect(
      (
        await request.post(`/api/tournaments/${id}/gp/next-group-round`, { headers, data: {} })
      ).ok(),
    ).toBeTruthy();
  }
  return headers;
}

async function gpInPlayoffs(
  request: APIRequestContext,
  name: string,
  extra: Record<string, unknown> = {},
) {
  const { id } = await createTournament(request, 'gp', name, extra);
  const headers = await finishGroups(request, id);
  expect(
    (await request.post(`/api/tournaments/${id}/gp/start-playoffs`, { headers, data: {} })).ok(),
  ).toBeTruthy();
  return id;
}

async function mexInPlayoffs(request: APIRequestContext, name: string) {
  const { id, headers } = await createTournament(request, 'mex', name);
  const round = await (await request.get(`/api/tournaments/${id}/mex/matches`)).json();
  for (const m of round.current_matches)
    await request.post(`/api/tournaments/${id}/mex/record`, {
      headers,
      data: { match_id: m.id, score1: 14, score2: 10 },
    });
  expect((await request.post(`/api/tournaments/${id}/mex/end`, { headers })).ok()).toBeTruthy();
  expect(
    (
      await request.post(`/api/tournaments/${id}/mex/start-playoffs`, {
        headers,
        data: { n_teams: 4 },
      })
    ).ok(),
  ).toBeTruthy();
  return id;
}

/** Opens the workspace, exports an HTML report and returns its text. */
async function exportedReport(page: Page, id: string, crossTable = false) {
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await page.getByRole('menuitem', { name: 'Export results' }).click();
  const cross = page
    .getByRole('dialog', { name: 'Export results' })
    .getByRole('switch', { name: 'Show groups as cross tables' });
  if (crossTable && !(await cross.isChecked())) await cross.click({ force: true });
  const download = page.waitForEvent('download');
  await page
    .getByRole('dialog', { name: 'Export results' })
    .getByRole('button', { name: 'Export HTML' })
    .click();
  const file = await download;
  return { text: readFileSync((await file.path())!, 'utf8'), filename: file.suggestedFilename() };
}

const at = (text: string, needle: string) => {
  const index = text.indexOf(needle);
  expect(index, `"${needle}" is in the report`).toBeGreaterThanOrEqual(0);
  return index;
};

test('export in the group stage is a snapshot with upcoming matches and group tables', async ({
  page,
  request,
}) => {
  const { id } = await createTournament(request, 'gp', `Export groups ${Date.now()}`);
  const { text, filename } = await exportedReport(page, id);
  expect(filename).toMatch(/-standings-\d{8}-\d{4}\.html$/);
  expect(text).toContain('Standings snapshot');
  expect(text).toContain('Group stage');
  expect(text).toMatch(/\d+ of \d+ matches played/);
  expect(text).toContain('Upcoming matches');
  expect(text).toContain('Group A');
  expect(text).not.toContain('Play-offs');
});

test('export in the play-offs keeps the group stage after the bracket stage', async ({
  page,
  request,
}) => {
  const id = await gpInPlayoffs(request, `Export playoffs ${Date.now()}`);
  const { text } = await exportedReport(page, id);
  // Order: upcoming, play-offs, then the group stage with its own table and matches.
  const upcoming = at(text, 'Upcoming matches');
  const playoffs = at(text, '<h2>Play-offs</h2>');
  const groupStage = at(text, '<h2>Group stage</h2>');
  expect(upcoming).toBeLessThan(playoffs);
  expect(playoffs).toBeLessThan(groupStage);
  const groupPart = text.slice(groupStage);
  expect(groupPart).toContain('Group A');
  expect(groupPart).toContain('Group B');
  expect(groupPart).toContain('class="standings"');
  expect(groupPart).toContain('Match history');
  // Each stage counts its own matches.
  expect(text.match(/\d+ of \d+ matches played/g)!.length).toBeGreaterThanOrEqual(2);
});

test('export can show each group as a cross table with scores from the row side', async ({
  page,
  request,
}) => {
  // Team entries: each name is a fixed pair, so every match is one entry against another.
  const id = await gpInPlayoffs(request, `Export cross ${Date.now()}`, { team_mode: true });
  const { text } = await exportedReport(page, id, true);
  const groupPart = text.slice(at(text, '<h2>Group stage</h2>'));
  expect(groupPart).toContain('class="cross"');
  expect(groupPart).not.toContain('class="standings"');
  // Every group match ended 21-10: the winner's row reads 21-10, the mirrored cell 10-21.
  expect(groupPart).toContain('<td class="cell win">21-10</td>');
  expect(groupPart).toContain('<td class="cell loss">10-21</td>');
  expect(groupPart).toContain('<td class="cell self"></td>');
});

test('an individual group stage with rotating partners offers no cross table', async ({
  page,
  request,
}) => {
  const { id } = await createTournament(request, 'gp', `Export no cross ${Date.now()}`);
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await page.getByRole('menuitem', { name: 'Export results' }).click();
  const dialog = page.getByRole('dialog', { name: 'Export results' });
  await expect(dialog.getByRole('switch', { name: 'Include match history' })).toBeVisible();
  await expect(dialog.getByRole('switch', { name: 'Show groups as cross tables' })).toHaveCount(0);
});

test('export of a Mexicano in its rounds has the leaderboard and the current round', async ({
  page,
  request,
}) => {
  const { id } = await createTournament(request, 'mex', `Export mex ${Date.now()}`);
  const { text } = await exportedReport(page, id);
  expect(text).toContain('Standings snapshot');
  expect(text).toContain('Leaderboard');
  expect(text).toContain('Upcoming matches');
  expect(text).toContain('Mexicano rounds');
});

test('export of a Mexicano in the play-offs keeps the leaderboard and the round history', async ({
  page,
  request,
}) => {
  const id = await mexInPlayoffs(request, `Export mex playoffs ${Date.now()}`);
  const { text } = await exportedReport(page, id);
  const playoffs = at(text, '<h2>Play-offs</h2>');
  const rounds = at(text, '<h2>Mexicano rounds</h2>');
  expect(playoffs).toBeLessThan(rounds);
  const roundsPart = text.slice(rounds);
  expect(roundsPart).toContain('Leaderboard');
  expect(roundsPart).toContain('Match history');
  expect(roundsPart).toContain('14-10');
});

test('the workspace lists the earlier stage behind a switch, read-only', async ({
  page,
  request,
}) => {
  const id = await gpInPlayoffs(request, `Stage switch ${Date.now()}`);
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  const stage = page.getByTestId('stage-switch');
  await expect(stage).toBeVisible();
  await stage.getByText('Group stage', { exact: true }).click();
  const earlier = page.getByTestId('earlier-stage-matches');
  await expect(earlier.getByTestId('match-row').first()).toBeVisible();
  await expect(earlier.getByRole('button', { name: /^(Enter score|Edit score)/ })).toHaveCount(0);
  await stage.getByText('Play-offs', { exact: true }).click();
  await expect(page.getByTestId('earlier-stage-matches')).toHaveCount(0);
});

test('the Mexicano workspace keeps the rounds behind the stage switch', async ({
  page,
  request,
}) => {
  const id = await mexInPlayoffs(request, `Mex stage ${Date.now()}`);
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByTestId('stage-switch').getByText('Mexicano rounds', { exact: true }).click();
  await expect(
    page.getByTestId('earlier-stage-matches').getByTestId('match-row').first(),
  ).toBeVisible();
});

test('the TV keeps the group tables after the bracket once the play-offs run', async ({
  page,
  request,
}) => {
  const id = await gpInPlayoffs(request, `TV groups later ${Date.now()}`);
  await patchTvSettings(request, id, { refresh_interval: 0, show_standings: true });
  await page.goto(`/tv/${id}`);
  const standings = page.locator('[data-section="standings"]');
  await expect(standings).toBeVisible();
  await expect(standings.getByText('Group stage', { exact: true })).toBeVisible();
  await expect(standings.getByRole('table').first()).toBeVisible();
  const bracket = page.locator('[data-section="bracket"]');
  if (await bracket.count())
    expect((await bracket.boundingBox())!.y).toBeLessThan((await standings.boundingBox())!.y);
});

test('the Hub event page keeps the group stage under the play-offs, with its table', async ({
  page,
  request,
}) => {
  const id = await gpInPlayoffs(request, `Hub stages ${Date.now()}`);
  const secrets = (
    await (
      await request.get(`/api/tournaments/${id}/player-secrets`, {
        headers: await adminHeaders(request),
      })
    ).json()
  ).players as Record<string, { name: string; passphrase: string }>;
  const [, secret] = Object.entries(secrets)[0]!;
  const created = await request.post('/api/player-profile', {
    data: {
      participant_passphrase: secret.passphrase,
      name: secret.name,
      email: `stages-${Date.now()}@example.com`,
    },
  });
  expect(created.ok()).toBeTruthy();
  const session = await created.json();
  const hubLoaded = page.waitForResponse(
    (r) => /\/api\/player-profile\/space\?/.test(r.url()) && r.ok(),
  );
  await page.goto(`/player#token=${encodeURIComponent(session.access_token)}`);
  await hubLoaded;
  await page.goto(`/player/matches/tournament/${id}`);
  const earlier = page.getByTestId('event-earlier-stage');
  await expect(earlier).toBeVisible();
  // The stage title is the collapsible section's header, just outside the stage's content.
  await expect(page.getByRole('heading', { name: 'Group stage', level: 2 })).toBeVisible();
  await expect(earlier.getByRole('heading', { name: 'Group standings' })).toBeVisible();
  await expect(earlier.getByRole('table').first()).toBeVisible();
  await expect(earlier.getByTestId('player-match').first()).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Final standings' })).toHaveCount(0);
});

test('a Pozo exports the ladder, its rounds with rests, the final and the places', async ({
  page,
  request,
}) => {
  const headers = await adminHeaders(request);
  const created = await request.post('/api/tournaments/pozo', {
    headers,
    data: {
      name: `Export pozo ${Date.now()}`,
      player_names: ['Ana', 'Beto', 'Carla', 'Diego', 'Elena', 'Fabio', 'Gala', 'Hugo', 'Ines'],
      court_names: ['Centre', 'Side'],
      num_rounds: 2,
    },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const id = (await created.json()).id as string;
  const post = async (path: string, data: object = {}) => {
    const r = await request.post(`/api/tournaments/${id}/pozo/${path}`, { headers, data });
    expect(r.ok(), `${path}: ${await r.text()}`).toBeTruthy();
  };
  const current = async (): Promise<M[]> =>
    (await (await request.get(`/api/tournaments/${id}/pozo/matches`)).json()).current_matches;

  await post('next-round', { expected_round: 0 });
  const [first, second] = await current();
  await post('record', { match_id: first.id, score1: 4, score2: 2 });
  await post(`matches/${second.id}/walkover`, { winner: 1 });
  await post('next-round', { expected_round: 1 });

  // While the rounds run: the open matches, the round counter and no final places.
  let { text } = await exportedReport(page, id);
  expect(text).toContain('Round 2 of 2');
  expect(text).toContain('Upcoming matches');
  expect(text).not.toContain('Final places');

  for (const m of await current()) await post('record', { match_id: m.id, score1: 5, score2: 3 });
  await post('end');
  const status = await (await request.get(`/api/tournaments/${id}/pozo/status`)).json();
  const final = (status.playoff_teams as string[][]).slice(0, 2);
  await post('start-playoffs', { advancing_player_ids: final.flat() });
  const [decider] = (await (await request.get(`/api/tournaments/${id}/pozo/playoffs`)).json())
    .matches as M[];
  await post('record-playoff', { match_id: decider.id, score1: 6, score2: 1 });

  let filename: string;
  // The helper logs in again.
  await page.evaluate(() => localStorage.clear());
  ({ text, filename } = await exportedReport(page, id));
  expect(filename).toContain('-results.html');
  const order = ['Champion', 'Final places', 'Play-offs', 'Pozo rounds', 'Standings'].map((h) =>
    at(text, h),
  );
  expect(order).toEqual([...order].sort((a, b) => a - b));
  const report = await page.context().newPage();
  await report.setContent(text);
  const rows = (heading: string) =>
    report.locator(`h2:text-is("${heading}") ~ div.scroll`).first().locator('tbody tr');
  await expect(rows('Final places')).not.toHaveCount(0);
  await expect(rows('Final places').first().locator('td').first()).toHaveText('1');

  const ladder = report.locator('h3:text-is("Standings") + div table');
  await expect(ladder.locator('th')).toHaveText(['Place', 'Player', 'Court', 'W–L', 'Courts']);
  await expect(ladder.locator('tbody tr')).toHaveCount(9);
  // Somebody rested in each round, and the path says so with a dash.
  await expect(ladder.getByRole('cell', { name: /–.*›|›.*–/ }).first()).toBeVisible();
  await expect(report.locator('th:text-is("Rest") >> xpath=ancestor::table//tbody/tr')).toHaveCount(
    2,
  );
  await expect(report.locator('.wo')).toHaveText('Walkover');
  expect(text).toContain('Centre');

  // The printed page: A4 landscape, nothing cut off at its right edge.
  await report.setViewportSize({ width: 1047, height: 720 });
  await report.emulateMedia({ media: 'print' });
  expect(await report.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
    true,
  );
  await report.screenshot({ path: test.info().outputPath('pozo-print.png'), fullPage: true });
  await report.pdf({ path: test.info().outputPath('pozo.pdf'), preferCSSPageSize: true });
});
