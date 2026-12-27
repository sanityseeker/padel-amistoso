import { test, expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { adminHeaders, fillNames, loginAdmin } from './helpers';

// Date, place, player limit and "Repeat event". The browser is in New York and the events are played
// in Madrid: every date must show in the event's zone, never in the reader's.
test.use({ timezoneId: 'America/New_York' });

const stamp = () => `${Date.now()}${Math.floor(Math.random() * 1000)}`;
const YEAR = new Date().getFullYear() + 1;
const MADRID = {
  starts_at: `${YEAR}-06-12T18:00`,
  ends_at: `${YEAR}-06-12T20:00`,
  timezone: 'Europe/Madrid',
  location: 'Club Norte, court street 1',
};

async function lobby(request: APIRequestContext, extra: Record<string, unknown> = {}) {
  const headers = await adminHeaders(request);
  const name = `Dated ${stamp()}`;
  const created = await request.post('/api/registrations', {
    headers,
    data: { name, auto_send_email: false, ...MADRID, ...extra },
  });
  expect(created.ok()).toBeTruthy();
  return { id: (await created.json()).id as string, name, headers };
}

async function register(request: APIRequestContext, id: string, name: string) {
  const res = await request.post(`/api/registrations/${id}/register`, {
    data: { player_name: name },
  });
  expect(res.ok()).toBeTruthy();
}

async function detail(request: APIRequestContext, id: string) {
  return (
    await request.get(`/api/registrations/${id}`, { headers: await adminHeaders(request) })
  ).json();
}

const fits = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

test('the sign-up page shows the time of the event, and a full sign-up refuses new players', async ({
  page,
  request,
  browser,
  baseURL,
}) => {
  const { id } = await lobby(request, { max_players: 2 });
  await page.goto(`/register/${id}`);
  const when = page.getByTestId('event-when');
  // 18:00 in Madrid (noon for this browser), with the zone named because the clocks differ.
  await expect(when).toContainText('18:00');
  await expect(when).toContainText('20:00');
  await expect(when).toContainText('12 June');
  await expect(when).toContainText(/CEST|GMT\+2/);
  await expect(when).toContainText(MADRID.location);
  const calendar = when.getByRole('link', { name: 'Add to calendar' });
  const ics = await request.get((await calendar.getAttribute('href'))!);
  expect(await ics.text()).toContain(`DTSTART:${YEAR}0612T160000Z`);

  await page.getByRole('textbox', { name: /^Your name/ }).fill('Ana First');
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  await expect(page.getByRole('heading', { name: "You're registered, Ana First!" })).toBeVisible();
  await register(request, id, 'Beto Second');

  // A third visitor sees no form, and can still look for their own sign-up.
  const other = await browser.newContext({ baseURL, timezoneId: 'America/New_York' });
  const visitor = await other.newPage();
  await visitor.goto(`/register/${id}`);
  await expect(visitor.getByTestId('signup-full')).toHaveText('This sign-up is full.');
  await expect(visitor.getByTestId('registrant-count')).toHaveText('2 / 2 registered');
  await expect(visitor.getByRole('button', { name: 'Register', exact: true })).toHaveCount(0);
  await expect(visitor.getByText(/Returning\?/)).toBeVisible();
  await other.close();

  // The first player's own entry still opens, without an offer to sign up someone else.
  await page.reload();
  await expect(page.getByTestId('entry-view')).toBeVisible();
  await expect(page.getByTestId('entry-view').getByTestId('event-when')).toContainText('18:00');
  await expect(page.getByRole('button', { name: 'Sign up another player' })).toHaveCount(0);
});

test('when the last place goes while the form is open, the name stays and the reason shows', async ({
  page,
  request,
}) => {
  const { id } = await lobby(request, { max_players: 2 });
  await register(request, id, 'Ana First');
  await page.goto(`/register/${id}`);
  await page.getByRole('textbox', { name: /^Your name/ }).fill('Carla Late');
  await register(request, id, 'Beto Second');
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  await expect(page.getByTestId('register-error')).toContainText('This sign-up is full.');
  await expect(page.getByTestId('registrant-count')).toHaveText('2 / 2 registered');
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toHaveValue('Carla Late');
});

test('the organizer creates a dated lobby with a limit, converts it, and the date follows', async ({
  page,
  request,
}) => {
  await loginAdmin(page);
  await page.goto('/admin/new?type=lobby');
  const name = `Created ${stamp()}`;
  await page.getByLabel('Starts').fill(`${YEAR}-09-05T10:30`);
  await page.getByLabel('Location').fill('Sports hall');
  // Who can sign up is not part of the date and place; no date field is marked as optional.
  const place = page.getByRole('group', { name: 'Date and place' });
  const rules = page.getByRole('group', { name: 'Sign-up rules' });
  await expect(place.getByLabel('Ends', { exact: true })).toBeVisible();
  await expect(place.getByLabel('Player limit')).toHaveCount(0);
  await expect(place.getByLabel('Partner sign-up')).toHaveCount(0);
  await expect(rules.getByLabel('Partner sign-up')).toBeVisible();
  await rules.getByLabel('Player limit').fill('4');
  await page.getByLabel('Event name').fill(name);
  await page.getByRole('button', { name: 'Create lobby' }).click();
  await expect(page).toHaveURL(/\/admin\/lobby\/[^/]+$/);
  const id = page.url().split('/').pop()!;
  // Wall clock in the organizer's zone: 10:30 in New York is 14:30 UTC.
  expect(await detail(request, id)).toMatchObject({
    starts_at: `${YEAR}-09-05T14:30:00Z`,
    timezone: 'America/New_York',
    location: 'Sports hall',
    max_players: 4,
  });
  await expect(page.getByTestId('event-when')).toContainText('10:30');

  for (const who of ['Ana', 'Beto', 'Carla', 'Diego']) await register(request, id, who);
  await page.reload();
  await expect(page.getByText('4 / 4 players')).toBeVisible();
  await expect(page.getByText('Full', { exact: true })).toBeVisible();

  await page.goto(`/admin/new?from=${id}&type=mexicano`);
  await expect(page.getByLabel('Starts')).toHaveValue(`${YEAR}-09-05T10:30`);
  await expect(page.getByLabel('Location')).toHaveValue('Sports hall');
  await page.getByRole('button', { name: 'Convert to tournament' }).click();
  await expect(page).toHaveURL(/\/admin\/t\/[^/]+$/);
  const tid = page.url().split('/').pop()!;
  const meta = await (await request.get(`/api/tournaments/${tid}/meta`)).json();
  expect(meta).toMatchObject({ starts_at: `${YEAR}-09-05T14:30:00Z`, location: 'Sports hall' });
});

test('repeat a lobby: the same settings a week later, without players', async ({
  page,
  request,
}) => {
  const { id, name } = await lobby(request, { max_players: 8 });
  await register(request, id, 'Ana');
  await loginAdmin(page);
  await page.goto(`/admin/lobby/${id}`);
  await page.getByRole('button', { name: 'More actions', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Repeat event' }).click();
  const sheet = page.getByRole('dialog', { name: 'Repeat event' });
  // A week later, still 18:00 in Madrid.
  await expect(sheet.getByLabel('Starts')).toHaveValue(`${YEAR}-06-19T18:00`);
  // One row before the first field: the short sentence, with the explanation behind its button.
  await expect(sheet.getByText('Players and payments are not copied.')).toBeVisible();
  await expect(sheet.getByText('What is copied', { exact: true })).toHaveCount(0);
  await sheet.getByRole('button', { name: 'More about: What is copied' }).click();
  await expect(page.getByText(/A join code is replaced by a new one\./)).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(sheet.getByText('Times are in the Europe/Madrid time zone.')).toBeVisible();
  await sheet.getByRole('button', { name: 'Create lobby' }).click();
  await expect(page).not.toHaveURL(new RegExp(`/admin/lobby/${id}$`));
  await expect(page).toHaveURL(/\/admin\/lobby\/[^/]+$/);
  const copy = await detail(request, page.url().split('/').pop()!);
  expect(copy).toMatchObject({
    name,
    starts_at: `${YEAR}-06-19T16:00:00Z`,
    location: MADRID.location,
    max_players: 8,
  });
  expect(copy.registrants).toEqual([]);
});

test('repeat a tournament: the settings are filled in and the players are empty', async ({
  page,
  request,
}) => {
  const headers = await adminHeaders(request);
  const name = `Again ${stamp()}`;
  const created = await request.post('/api/tournaments/mexicano', {
    headers,
    data: {
      name,
      player_names: ['Ana', 'Beto', 'Carla', 'Diego'],
      court_names: ['Alpha', 'Beta'],
      num_rounds: 3,
      total_points_per_match: 24,
      win_bonus: 5,
      ...MADRID,
    },
  });
  expect(created.ok()).toBeTruthy();
  const id = (await created.json()).id as string;
  await request.patch(`/api/tournaments/${id}/tv-settings`, {
    headers,
    data: { refresh_interval: 60 },
  });
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}`);
  await page.getByRole('button', { name: 'Workspace menu' }).click();
  await page.getByRole('menuitem', { name: 'Repeat event' }).click();
  await expect(page).toHaveURL(new RegExp(`/admin/new\\?repeat=${id}&type=mexicano`));
  await expect(page.getByLabel('Tournament name')).toHaveValue(name);
  await expect(page.getByLabel('Location')).toHaveValue(MADRID.location);
  await expect(
    page.getByText(`Settings come from «${name}». Players are not copied.`),
  ).toBeVisible();
  // A week later, as for a lobby.
  await expect(page.getByLabel('Starts')).toHaveValue(`${YEAR}-06-19T18:00`);
  await expect(page.getByLabel('Ends', { exact: true })).toHaveValue(`${YEAR}-06-19T20:00`);
  await expect(page.getByLabel(/^Rounds/)).toHaveValue('3');
  await expect(page.getByLabel(/^Points per match/)).toHaveValue('24');
  await expect(page.getByLabel('Court 2', { exact: true })).toHaveValue('Beta');
  await fillNames(page, 'players', 'Elena\nFabio\nGala\nHugo');
  const sent = page.waitForRequest(
    (r) => r.url().endsWith('/api/tournaments/mexicano') && r.method() === 'POST',
  );
  const copied = page.waitForResponse((r) => r.url().endsWith('/copy-settings'));
  await page.getByRole('button', { name: 'Create tournament', exact: true }).click();
  expect((await sent).postDataJSON()).toMatchObject({
    court_names: ['Alpha', 'Beta'],
    win_bonus: 5,
    timezone: 'Europe/Madrid',
    starts_at: `${YEAR}-06-19T18:00`,
    ends_at: `${YEAR}-06-19T20:00`,
  });
  expect((await copied).ok()).toBeTruthy();
  await expect(page).toHaveURL(/\/admin\/t\/[^/]+$/);
  const tid = page.url().split('/').pop()!;
  const tv = await (await request.get(`/api/tournaments/${tid}/tv-settings`)).json();
  expect(tv.refresh_interval).toBe(60);
});

async function tournament(request: APIRequestContext, data: Record<string, unknown>) {
  const res = await request.post('/api/tournaments/mexicano', {
    headers: await adminHeaders(request),
    data: { player_names: ['Ana', 'Beto', 'Carla', 'Diego'], num_rounds: 3, ...data },
  });
  expect(res.ok()).toBeTruthy();
  return (await res.json()).id as string;
}

test('repeat an old tournament: a date ahead, and the name follows it until typed', async ({
  page,
  request,
}) => {
  const mark = stamp();
  const id = await tournament(request, {
    name: `Night ${mark} · 12 Jun 2020`,
    starts_at: '2020-06-12T18:00',
    timezone: 'Europe/Madrid',
  });
  await loginAdmin(page);
  await page.goto(`/admin/new?repeat=${id}&type=mexicano`);
  const starts = page.getByLabel('Starts');
  // The same weekday and time, the first one that is ahead.
  await expect(starts).toHaveValue(/T18:00$/);
  const day = (await starts.inputValue()).slice(0, 10);
  const ahead = (Date.parse(day) - Date.now()) / 86_400_000;
  expect(ahead).toBeGreaterThan(-1);
  expect(ahead).toBeLessThanOrEqual(7);
  expect(((Date.parse(day) - Date.parse('2020-06-12')) / 86_400_000) % 7).toBe(0);
  await expect(page.getByLabel('Ends', { exact: true })).toHaveValue('');

  // As the app writes a date into a name.
  const written = (value: string) =>
    page.evaluate((iso) => {
      const [y, m, d] = iso.split('-').map(Number);
      return new Date(y!, m! - 1, d).toLocaleDateString('en-GB', {
        day: 'numeric',
        month: 'short',
        year: 'numeric',
      });
    }, value);
  const name = page.getByLabel('Tournament name');
  await expect(name).toHaveValue(`Night ${mark} · ${await written(day)}`);
  await starts.fill(`${YEAR}-03-05T18:00`);
  await expect(name).toHaveValue(`Night ${mark} · 5 Mar ${YEAR}`);
  await name.fill('My own name');
  await starts.fill(`${YEAR}-03-12T18:00`);
  await expect(name).toHaveValue('My own name');

  // The line stays for another format, and goes for a lobby, which takes nothing over.
  const line = page.getByText(/^Settings come from «/);
  await page.getByRole('radio', { name: 'Play-offs', exact: true }).click();
  await expect(line).toHaveText(
    `Settings come from «Night ${mark} · 12 Jun 2020». Players are not copied.`,
  );
  await page.getByRole('radio', { name: 'Lobby', exact: true }).click();
  await expect(page.getByLabel('Event name')).toBeVisible();
  await expect(line).toHaveCount(0);
});

test('repeat a tournament without a date: the date stays empty', async ({ page, request }) => {
  const name = `Undated ${stamp()}`;
  const id = await tournament(request, { name });
  await loginAdmin(page);
  await page.goto(`/admin/new?repeat=${id}&type=mexicano`);
  await expect(page.getByLabel('Tournament name')).toHaveValue(name);
  await expect(page.getByLabel('Starts')).toHaveValue('');
  await expect(page.getByLabel('Ends', { exact: true })).toHaveValue('');
});

// A refused submit must be in sight on a phone: the forms are much longer than the screen.
test.describe('a refused submit on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 } });

  // In the viewport and not under the header, the action bar or the tab bar.
  const uncovered = (target: Locator) =>
    expect
      .poll(() =>
        target.evaluate((el) => {
          const box = el.getBoundingClientRect();
          return [box.top + 1, box.bottom - 1].every((y) =>
            el.contains(document.elementFromPoint(box.left + box.width / 2, y)),
          );
        }),
      )
      .toBe(true);

  const posts = (page: Page, path: string) => {
    const sent: string[] = [];
    page.on('request', (r) => {
      if (r.method() === 'POST' && r.url().endsWith(path)) sent.push(r.url());
    });
    return sent;
  };

  async function refusedDates(page: Page, submit: Locator, scope: Page | Locator = page) {
    const starts = scope.getByLabel('Starts');
    const ends = scope.getByLabel('Ends', { exact: true });
    await starts.fill(`${YEAR}-09-05T10:30`);
    await ends.fill(`${YEAR}-09-05T09:30`);
    await submit.scrollIntoViewIfNeeded();
    await submit.click();
    await expect(ends).toBeFocused();
    await expect(ends).toBeInViewport({ ratio: 1 });
    await uncovered(ends);
    await expect(scope.getByText('The end must be after the start.')).toBeVisible();
    return ends;
  }

  for (const [form, url, button, endpoint, landing] of [
    ['lobby', 'lobby', 'Create lobby', '/api/registrations', /\/admin\/lobby\/[^/]+$/],
    [
      'tournament',
      'mexicano',
      'Create tournament',
      '/api/tournaments/mexicano',
      /\/admin\/t\/[^/]+$/,
    ],
  ] as const) {
    test(`${form} form: an end before the start`, async ({ page }) => {
      await loginAdmin(page);
      await page.goto(`/admin/new?type=${url}`);
      if (form === 'tournament') await fillNames(page, 'players', 'Ana\nBeto\nCarla\nDiego');
      const sent = posts(page, endpoint);
      const submit = page.getByRole('button', { name: button, exact: true });
      const ends = await refusedDates(page, submit);
      expect(sent).toEqual([]);
      // The browser holds the translated message too.
      expect(await ends.evaluate((el: HTMLInputElement) => el.validationMessage)).toBe(
        'The end must be after the start.',
      );
      // Also from under the header and under the action bar, where it counts as on screen.
      for (const top of [20, 760]) {
        await ends.evaluate((el: HTMLInputElement, top) => {
          el.blur();
          window.scrollBy(0, el.getBoundingClientRect().top - top);
          el.form!.requestSubmit();
        }, top);
        await expect(ends).toBeFocused();
        await uncovered(ends);
      }
      await ends.fill(`${YEAR}-09-05T12:00`);
      await submit.click();
      await expect(page).toHaveURL(landing);
      expect(sent).toHaveLength(1);
    });
  }

  test('repeat sheet: an end before the start', async ({ page, request }) => {
    const { id } = await lobby(request);
    await loginAdmin(page);
    await page.goto(`/admin/lobby/${id}`);
    await page.getByRole('button', { name: 'More actions', exact: true }).click();
    await page.getByRole('menuitem', { name: 'Repeat event' }).click();
    const sheet = page.getByRole('dialog', { name: 'Repeat event' });
    const sent = posts(page, `/api/registrations/${id}/repeat`);
    const submit = sheet.getByRole('button', { name: 'Create lobby' });
    const ends = await refusedDates(page, submit, sheet);
    expect(sent).toEqual([]);
    await ends.fill(`${YEAR}-09-05T12:00`);
    await submit.click();
    await expect(page).not.toHaveURL(new RegExp(`/admin/lobby/${id}$`));
    expect(sent).toHaveLength(1);
  });

  async function refusedTwice(page: Page, submit: Locator, text: string) {
    const alert = page.getByRole('alert').filter({ hasText: text });
    for (let attempt = 0; attempt < 2; attempt++) {
      await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
      // A new alert each time, so a screen reader reads the same message again.
      if (attempt) await alert.evaluate((el) => el.setAttribute('data-old', ''));
      await submit.click();
      await expect(alert).toBeInViewport({ ratio: 1 });
      await uncovered(alert);
      await expect(alert).not.toHaveAttribute('data-old');
    }
  }

  test('tournament form: too few players is shown at every attempt', async ({ page }) => {
    await loginAdmin(page);
    await page.goto('/admin/new?type=mexicano');
    await fillNames(page, 'players', 'Ana\nBeto');
    const submit = page.getByRole('button', { name: 'Create tournament', exact: true });
    await refusedTwice(page, submit, 'Add enough players');
  });

  test('lobby form: a server refusal is shown at every attempt', async ({ page }) => {
    await loginAdmin(page);
    await page.route('**/api/registrations', (route) =>
      route.request().method() === 'POST'
        ? route.fulfill({ status: 400, json: { detail: 'Refused by the server.' } })
        : route.continue(),
    );
    await page.goto('/admin/new?type=lobby');
    const submit = page.getByRole('button', { name: 'Create lobby' });
    await refusedTwice(page, submit, 'Refused by the server.');
  });
});

test('date, place and limit fit a phone', async ({ page, request }) => {
  const { id } = await lobby(request, {
    max_players: 12,
    location: 'A very long place name that has to wrap, Calle de la Constitución 1234, Madrid',
  });
  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto(`/register/${id}`);
  await expect(page.getByTestId('event-when')).toBeVisible();
  expect(await fits(page)).toBeTruthy();
  await page.setViewportSize({ width: 1280, height: 720 });
  await loginAdmin(page);
  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto(`/admin/lobby/${id}`);
  await expect(page.getByTestId('event-when')).toBeVisible();
  expect(await fits(page)).toBeTruthy();
  await page.goto('/admin/new?type=lobby');
  await expect(page.getByLabel('Starts')).toBeVisible();
  expect(await fits(page)).toBeTruthy();
});
