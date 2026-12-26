import { test, expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { adminHeaders, patchTvSettings } from './helpers';

// Set-scored tables on a 360px phone show set and game difference beside long team names.

const TEAMS = [
  'Maximiliano Fernández & Alejandra Rodríguez',
  'Константин Воскресенский & Анастасия Белова',
  'Bartholomew Winterbottom & Guadalupe Villanueva',
  'Jo Li & Al Wu',
];

interface Match {
  id: string;
  team1_ids: string[];
}

const SETS = [
  [6, 0],
  [6, 0],
];

async function create(request: APIRequestContext, url: string, data: Record<string, unknown>) {
  const headers = await adminHeaders(request);
  const res = await request.post(url, {
    headers,
    data: { player_names: TEAMS, team_mode: true, ...data },
  });
  expect(res.ok()).toBeTruthy();
  return { id: (await res.json()).id as string, headers };
}

async function openIn(page: Page, language: 'es' | 'ru') {
  await page.addInitScript((lang) => localStorage.setItem('amistoso-lang', lang), language);
  await page.setViewportSize({ width: 360, height: 800 });
}

/** Headers as shown, no page overflow, and a name column wide enough to read. */
async function expectReadable(page: Page, table: Locator, headers: string[]) {
  await expect(table.locator('thead th')).toHaveText(headers);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
  ).toBeTruthy();
  const box = await table.evaluate((el) => ({
    table: el.scrollWidth,
    frame: el.parentElement!.clientWidth,
    name: el.querySelector('tbody td:nth-child(2)')!.getBoundingClientRect().width,
  }));
  test.info().annotations.push({ type: 'widths', description: JSON.stringify(box) });
  console.log(JSON.stringify(box));
  expect(box.table).toBeLessThanOrEqual(box.frame);
  expect(box.name).toBeGreaterThanOrEqual(100);
}

const HEADERS = {
  es: {
    league: ['#', 'Jugador', /Pts/, /DS/, /DJ/],
    group: ['#', 'Jugador', 'G–P', /DS/, /DJ/],
  },
  ru: {
    league: ['#', 'Игрок', /./, /РС/, /РГ/],
    group: ['#', 'Игрок', /./, /РС/, /РГ/],
  },
};

for (const language of ['es', 'ru'] as const) {
  test(`a Hub league table fits 360px in ${language}`, async ({ page, request }) => {
    const { id, headers } = await create(request, '/api/tournaments/mexicano', {
      name: `League phone ${language} ${Date.now()}`,
      league: true,
      num_rounds: 0,
    });
    const draft = await request.post(`/api/tournaments/${id}/mex/rounds/draft`, {
      headers,
      data: {},
    });
    expect(draft.ok()).toBeTruthy();
    const published = await request.post(`/api/tournaments/${id}/mex/rounds/1/publish`, {
      headers,
      data: {},
    });
    expect(published.ok()).toBeTruthy();
    const matches = (
      await (await request.get(`/api/tournaments/${id}/mex/matches`, { headers })).json()
    ).pending as Match[];
    for (const m of matches) {
      const saved = await request.post(`/api/tournaments/${id}/mex/record-tennis`, {
        headers,
        data: { match_id: m.id, sets: SETS },
      });
      expect(saved.ok()).toBeTruthy();
    }
    const secrets = (
      await (await request.get(`/api/tournaments/${id}/player-secrets`, { headers })).json()
    ).players as Record<string, { name: string; passphrase: string }>;
    const secret = Object.values(secrets).find((s) => s.name === TEAMS[0])!;
    const profile = await request.post('/api/player-profile', {
      data: {
        participant_passphrase: secret.passphrase,
        name: 'Max',
        email: `league-phone-${language}-${Date.now()}@example.com`,
      },
    });
    expect(profile.ok()).toBeTruthy();

    await openIn(page, language);
    const loaded = page.waitForResponse(
      (r) => /\/api\/player-profile\/space\?/.test(r.url()) && r.ok(),
    );
    await page.goto(`/player#token=${encodeURIComponent((await profile.json()).access_token)}`);
    await loaded;
    await page.goto(`/player/matches/tournament/${id}`);
    const table = page.getByTestId('event-standings').getByRole('table');
    await expect(table).toBeVisible();
    await expectReadable(page, table, HEADERS[language].league as string[]);
    await page
      .getByRole('button', { name: /(Desempates|Распределение мест)$/ })
      .first()
      .click();
    await expect(page.getByRole('dialog')).toBeVisible();
  });

  test(`a TV group table fits 360px in ${language}`, async ({ page, request }) => {
    const { id, headers } = await create(request, '/api/tournaments/group-playoff', {
      name: `Group phone ${language} ${Date.now()}`,
      num_groups: 1,
      top_per_group: 2,
    });
    await patchTvSettings(request, id, { score_mode: { 'gp-group': 'sets' } });
    const groups = await (await request.get(`/api/tournaments/${id}/gp/groups`)).json();
    const matches = Object.values(groups.matches as Record<string, Match[]>).flat();
    const saved = await request.post(`/api/tournaments/${id}/gp/record-group-tennis`, {
      headers,
      data: { match_id: matches[0]!.id, sets: SETS },
    });
    expect(saved.ok()).toBeTruthy();

    await openIn(page, language);
    await page.goto(`/tv/${id}`);
    const table = page.getByRole('table').filter({ hasText: 'Jo Li' }).first();
    await expect(table).toBeVisible();
    await expectReadable(page, table, HEADERS[language].group as string[]);
  });
}
