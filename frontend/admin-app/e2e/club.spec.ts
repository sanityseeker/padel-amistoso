import { test, expect, type APIRequestContext } from '@playwright/test';
import { ADMIN, adminHeaders, chooseLanguage, createTournament, expectFooter } from './helpers';

const stamp = () => `${Date.now()}${Math.floor(Math.random() * 1000)}`;

async function club(request: APIRequestContext) {
  const headers = await adminHeaders(request);
  const s = stamp();
  const community = await (
    await request.post('/api/communities', { headers, data: { name: `Landing community ${s}` } })
  ).json();
  const created = await (
    await request.post('/api/clubs', {
      headers,
      data: { name: `Landing Club ${s}`, community_id: community.id },
    })
  ).json();
  const slug = `lc${s}`.slice(0, 24).toLowerCase();
  expect(
    (await request.patch(`/api/clubs/${created.id}/slug`, { headers, data: { slug } })).ok(),
  ).toBeTruthy();
  const scope = { community_id: community.id, club_id: created.id };
  const make = async (name: string, extra: Record<string, unknown> = {}) =>
    (
      await (
        await request.post('/api/tournaments/mexicano', {
          headers,
          data: {
            ...scope,
            name,
            player_names: ['Ana', 'Beto', 'Carla', 'Diego'],
            num_rounds: 3,
            ...extra,
          },
        })
      ).json()
    ).id as string;
  const first = await make(`Landing first ${s}`);
  const pinned = await make(`Landing pinned ${s}`);
  await make(`Landing private ${s}`, { public: false });
  await request.post('/api/registrations', {
    headers,
    data: { ...scope, name: `Landing sign-up ${s}`, listed: true, auto_send_email: false },
  });
  const tagline = `The home of tests ${s}`;
  expect(
    (
      await request.patch(`/api/clubs/${created.id}/landing`, {
        headers,
        data: { description: tagline, pinned_tournament_ids: [`tn:${pinned}`] },
      })
    ).ok(),
  ).toBeTruthy();
  return {
    id: created.id as string,
    communityId: community.id as string,
    slug,
    s,
    first,
    pinned,
    tagline,
    name: `Landing Club ${s}`,
    headers,
  };
}

const PORT = process.env.AMISTOSO_E2E_PORT ?? '8011';

test('a club subdomain serves the landing page: identity, tagline, pinned first, no private events', async ({
  page,
  request,
}) => {
  const c = await club(request);
  await page.goto(`http://${c.slug}.localhost:${PORT}/`);
  await expect(page.getByTestId('club-page')).toBeVisible();
  await expect(page.getByRole('heading', { level: 1, name: c.name })).toBeVisible();
  await expect(page.getByText(c.tagline)).toBeVisible();
  const rows = page.getByTestId('club-event');
  await expect(rows.filter({ hasText: `Landing first ${c.s}` })).toHaveCount(1);
  await expect(rows.filter({ hasText: `Landing sign-up ${c.s}` })).toHaveCount(1);
  await expect(page.getByText(`Landing private ${c.s}`)).toHaveCount(0);
  // The pinned event leads its group.
  await expect(rows.first()).toContainText(`Landing pinned ${c.s}`);
  await expectFooter(page);
  // Anonymous visitors see no leaderboard.
  await expect(page.getByTestId('club-leaderboard')).toHaveCount(0);
  // Sport filter and the lookup box.
  await page
    .getByRole('radiogroup', { name: 'Sport' })
    .locator('label')
    .filter({ hasText: 'Tennis' })
    .click();
  await expect(rows).toHaveCount(0);
  await page
    .getByRole('radiogroup', { name: 'Sport' })
    .locator('label')
    .filter({ hasText: 'All' })
    .click();
  await page.getByLabel(/^Event ID or alias/).fill(c.first);
  await page.getByRole('button', { name: 'Find event', exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/tv/${c.first}`));
});

test('the same page is served by path, and a signed-in player sees the leaderboard', async ({
  page,
  request,
}) => {
  const c = await club(request);
  const headers = await adminHeaders(request);
  void headers;
  await page.goto(`/club/${c.slug}`);
  await expect(page.getByRole('heading', { level: 1, name: c.name })).toBeVisible();
  // A member's Player Hub session (Ana played here) reads the members-only leaderboard.
  const secrets = (
    await (
      await request.get(`/api/tournaments/${c.first}/player-secrets`, { headers: c.headers })
    ).json()
  ).players as Record<string, { name: string; passphrase: string }>;
  const ana = Object.values(secrets).find((p) => p.name === 'Ana')!;
  const profile = await (
    await request.post('/api/player-profile', {
      data: {
        participant_passphrase: ana.passphrase,
        name: 'Ana Landing',
        email: `landing-${stamp()}@example.com`,
      },
    })
  ).json();
  await page.evaluate(
    ({ token, data }) => {
      localStorage.setItem('padel-player-profile', token);
      localStorage.setItem('padel-player-profile-data', JSON.stringify(data));
    },
    { token: profile.access_token, data: profile.profile },
  );
  await page.reload();
  await expect(page.getByTestId('club-leaderboard')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Leaderboard' })).toBeVisible();
  await chooseLanguage(page, 'Español');
  await expect(page.getByRole('heading', { name: 'Eventos' })).toBeVisible();
});

test('a signed-in player who is not a club member sees the page without the leaderboard', async ({
  page,
  request,
}) => {
  const c = await club(request);
  // A Hub profile from an event outside this club.
  const { id, headers } = await createTournament(request, 'mex', `Elsewhere board ${c.s}`);
  const secrets = (
    await (await request.get(`/api/tournaments/${id}/player-secrets`, { headers })).json()
  ).players as Record<string, { name: string; passphrase: string }>;
  const ana = Object.values(secrets).find((p) => p.name === 'Ana')!;
  const profile = await (
    await request.post('/api/player-profile', {
      data: {
        participant_passphrase: ana.passphrase,
        name: 'Ana Outside',
        email: `outside-${stamp()}@example.com`,
      },
    })
  ).json();
  const board = page.waitForResponse((r) => r.url().includes('/public-leaderboard'));
  await page.goto(`/club/${c.slug}`);
  await page.evaluate(
    (token) => localStorage.setItem('padel-player-profile', token),
    profile.access_token,
  );
  await page.reload();
  expect((await board).status()).toBe(403);
  await expect(page.getByRole('heading', { level: 1, name: c.name })).toBeVisible();
  await expect(page.getByTestId('club-leaderboard')).toHaveCount(0);
  await expect(page.getByText('Could not load', { exact: false })).toHaveCount(0);
});

test('an unknown club leads to the not-found page', async ({ page }) => {
  await page.goto('/club/no-such-club-here');
  await expect(page).toHaveURL(/\/404\?/);
  await expect(page.getByTestId('not-found-reason')).toContainText('Club not found');
});

test('an unknown subdomain gets the not-found page with a 404 status', async ({ page }) => {
  const response = await page.goto(`http://nosuchclub.localhost:${PORT}/`);
  expect(response?.status()).toBe(404);
  await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible();
});

test('the club page fits a phone', async ({ page, request }) => {
  const c = await club(request);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`http://${c.slug}.localhost:${PORT}/`);
  await expect(page.getByTestId('club-page')).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
});

test('the admin on a club subdomain lists only that club and links to the platform admin', async ({
  page,
  request,
}) => {
  const c = await club(request);
  const elsewhere = `Elsewhere ${c.s}`;
  await createTournament(request, 'mex', elsewhere);
  await page.goto(`http://${c.slug}.localhost:${PORT}/admin`);
  await page.getByLabel(/^Username/).fill(ADMIN.username);
  await page.getByLabel(/^Password/).fill(ADMIN.password);
  await page.getByRole('button', { name: 'Log in', exact: true }).click();
  await page.getByPlaceholder('Search tournaments').fill(c.s);
  await expect(page.getByText(`Landing first ${c.s}`).first()).toBeVisible();
  await expect(page.getByText(`Landing sign-up ${c.s}`).first()).toBeVisible();
  await expect(page.getByText(elsewhere)).toHaveCount(0);
  // No banner: the way out is the account menu, and it changes the domain.
  await expect(page.getByText(/You are managing/)).toHaveCount(0);
  await page.getByRole('button', { name: 'Account menu' }).first().click();
  await expect(page.getByRole('menuitem', { name: 'Open platform admin' })).toHaveAttribute(
    'href',
    `http://localhost:${PORT}/admin`,
  );
});

test('a leaderboard row opens a card for that board sport only', async ({ page, request }) => {
  const c = await club(request);
  const row = (rank: number, name: string, profile_id: string) => ({
    rank,
    name,
    elo: 1100 - rank,
    tier_name: null,
    matches: 3,
    profile_id,
  });
  let cardUrl = '';
  await page.route('**/api/clubs/*/public-leaderboard*', (route) =>
    route.fulfill({
      json: { padel: [row(1, 'Pala Pro', 'pp_pala')], tennis: [row(1, 'Net Ace', 'pp_net')] },
    }),
  );
  await page.route('**/api/player-cards/*', (route) => {
    cardUrl = route.request().url();
    return route.fulfill({
      json: {
        profile_id: 'pp_pala',
        name: 'Pala Pro',
        scope: { kind: 'club', id: 'cl', label: 'Landing Club' },
        sport: 'padel',
        is_team: false,
        members: [],
        stats: [
          {
            sport: 'padel',
            elo: 1099,
            matches: 3,
            wins: 2,
            losses: 1,
            draws: 0,
            elo_history: [],
            rank: 1,
            tier_name: null,
          },
        ],
        top_partners: [],
        top_opponents: [{ name: 'Net Ace', profile_id: 'pp_net', matches: 2, wins: 1 }],
        recent_matches: [],
        unlisted_matches: 0,
      },
    });
  });
  await page.goto(`/club/${c.slug}`);
  await page.evaluate(() => localStorage.setItem('padel-player-profile', 'any-session-is-mocked'));
  await page.reload();
  await page.getByRole('button', { name: 'Open profile for Pala Pro' }).first().click();
  // The shared player card, locked to this club and to the board's sport.
  const card = page.getByTestId('profile-player-card');
  await expect(card).toBeVisible();
  expect(cardUrl).toContain(`club_id=${c.id}`);
  expect(cardUrl).toContain('sport=padel');
  await expect(card.getByTestId('card-scope-label')).toHaveText('Landing Club');
  await expect(card.getByTestId('card-sport')).toHaveCount(1);
  await expect(card.getByTestId('card-opponents')).toContainText('Net Ace');
  await expect(page.getByRole('dialog').getByTestId('card-scope')).toHaveCount(0);
});

test('a signed-in visitor who is not a club member gets no player data on the card', async ({
  page,
  request,
}) => {
  const c = await club(request);
  await page.route('**/api/clubs/*/public-leaderboard*', (route) =>
    route.fulfill({
      json: {
        padel: [
          {
            rank: 1,
            name: 'Pala Pro',
            elo: 1099,
            tier_name: null,
            matches: 3,
            profile_id: 'pp_pala',
          },
        ],
        tennis: [],
      },
    }),
  );
  await page.route('**/api/player-cards/*', (route) =>
    route.fulfill({
      status: 403,
      json: { detail: "Only club members and the club's organizers can open this card" },
    }),
  );
  await page.goto(`/club/${c.slug}`);
  await page.evaluate(() => localStorage.setItem('padel-player-profile', 'any-session-is-mocked'));
  await page.reload();
  await page.getByRole('button', { name: 'Open profile for Pala Pro' }).first().click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByTestId('card-members-only')).toBeVisible();
  await expect(dialog.getByTestId('profile-player-card')).toHaveCount(0);
});

test('the Player Hub on a club subdomain keeps to that club, profile page included', async ({
  page,
  request,
}) => {
  const c = await club(request);
  const secrets = (
    await (
      await request.get(`/api/tournaments/${c.first}/player-secrets`, { headers: c.headers })
    ).json()
  ).players as Record<string, { name: string; passphrase: string }>;
  const [anaId, ana] = Object.entries(secrets).find(([, p]) => p.name === 'Ana')!;
  const profile = await (
    await request.post('/api/player-profile', {
      data: {
        participant_passphrase: ana.passphrase,
        name: 'Ana Club',
        email: `club-hub-${stamp()}@example.com`,
      },
    })
  ).json();
  // One fee in this club and one elsewhere: only the club's own shows here.
  const payment = (entity_id: string, entity_name: string) => ({
    key: `t:${entity_id}:${entity_id === c.first ? anaId : 'p'}`,
    entity_type: 'tournament',
    entity_id,
    entity_name,
    player_id: entity_id === c.first ? anaId : 'p',
    status: 'unpaid',
    amount_cents: 1000,
    currency: 'EUR',
    due_at: null,
    instructions: null,
    methods: [],
    concept: entity_name,
    reference: null,
  });
  await page.route('**/api/player-profile/payments', (route) =>
    route.fulfill({
      json: [payment(c.first, `Club fee ${c.s}`), payment('elsewhere', `Other fee ${c.s}`)],
    }),
  );
  // A community picked on the main site must not carry over to the club's Hub.
  await page.addInitScript(() =>
    localStorage.setItem('padel-player-community', 'community:somewhere-else'),
  );
  const spaceUrls: string[] = [];
  page.on('request', (r) => {
    // The data loads (the bare call is the one-time exchange of the e-mail link for a session).
    if (r.url().includes('/api/player-profile/space?')) spaceUrls.push(r.url());
  });
  await page.goto(
    `http://${c.slug}.localhost:${PORT}/player#token=${encodeURIComponent(profile.access_token)}`,
  );
  await expect(page.getByRole('heading', { name: 'Your active tournaments' })).toBeVisible();
  // The fee shows as a badge on the club's tournament card; the fee elsewhere has no card here.
  await expect(
    page.getByRole('button', { name: new RegExp(`^Pay .*: Club fee ${c.s}$`) }),
  ).toBeVisible();
  await expect(page.getByRole('button', { name: /Other fee/ })).toHaveCount(0);
  await page.goto(`http://${c.slug}.localhost:${PORT}/player/me`);
  await expect(page.getByRole('heading', { name: 'Pending payments' })).toHaveCount(0);
  // The club is the scope: no picker to move it, and every request asked for the club.
  await expect(page.getByRole('radiogroup', { name: 'Community or club' })).toHaveCount(0);
  expect(spaceUrls.length).toBeGreaterThan(0);
  for (const url of spaceUrls) expect(url).toContain(`club_id=${c.id}`);
});

test('on a club subdomain the Hub shows only the sports the player has in that club', async ({
  page,
  request,
}) => {
  const c = await club(request);
  // Ana plays tennis in this club and padel elsewhere, one scored round in each.
  const scored = async (id: string, headers: Record<string, string>) => {
    const matches = await (await request.get(`/api/tournaments/${id}/mex/matches`)).json();
    for (const m of matches.current_matches as { id: string }[])
      await request.post(`/api/tournaments/${id}/mex/record`, {
        headers,
        data: { match_id: m.id, score1: 14, score2: 10 },
      });
  };
  const passphraseOf = async (id: string, headers: Record<string, string>) =>
    Object.values(
      (await (await request.get(`/api/tournaments/${id}/player-secrets`, { headers })).json())
        .players as Record<string, { name: string; passphrase: string }>,
    ).find((p) => p.name === 'Ana')!.passphrase;
  const tennis = await createTournament(request, 'mex', `Club tennis ${c.s}`, {
    sport: 'tennis',
    community_id: c.communityId,
    club_id: c.id,
  });
  await scored(tennis.id, tennis.headers);
  const padel = await createTournament(request, 'mex', `Elsewhere padel ${c.s}`);
  await scored(padel.id, padel.headers);
  const profile = await (
    await request.post('/api/player-profile', {
      data: {
        participant_passphrase: await passphraseOf(tennis.id, tennis.headers),
        name: 'Ana Tennis',
        email: `club-sport-${stamp()}@example.com`,
      },
    })
  ).json();
  const linked = await request.post('/api/player-profile/link', {
    headers: { Authorization: `Bearer ${profile.access_token}` },
    data: {
      entity_type: 'tournament',
      entity_id: padel.id,
      passphrase: await passphraseOf(padel.id, padel.headers),
    },
  });
  expect(linked.ok()).toBeTruthy();
  const hub = `#token=${encodeURIComponent(profile.access_token)}`;

  // The tennis event is in the club, so the list has the club and not its community. The padel event is
  // under the open community.
  await page.goto(`/player${hub}`);
  const list = page.getByRole('radiogroup', { name: 'Community or club' });
  await expect(list.getByRole('radio')).toHaveCount(2);
  await list.getByRole('radio', { name: new RegExp(c.name) }).click();
  await expect(page.getByTestId('player-card')).toHaveCount(1);
  await expect(page.getByTestId('player-card')).toContainText('Tennis rating');
  await list.getByRole('radio', { name: /Open community/ }).click();
  await expect(page.getByTestId('player-card')).toContainText('Padel rating');

  // The club has tennis only: no toggle, tennis everywhere, even with padel saved.
  await page.evaluate(() => localStorage.setItem('padel-player-sport', 'padel'));
  const clubHost = `http://${c.slug}.localhost:${PORT}`;
  await page.goto(`${clubHost}/player${hub}`);
  await expect(page.getByTestId('player-card')).toContainText('Tennis rating');
  await expect(page.getByRole('radio', { name: 'Padel' })).toHaveCount(0);
  await expect(page.getByText(`Elsewhere padel ${c.s}`)).toHaveCount(0);
  await page.goto(`${clubHost}/player/ratings`);
  await expect(
    page
      .getByRole('heading', { name: 'Recent rating trend' })
      .or(page.getByRole('heading', { name: 'Community leaderboard' }))
      .first(),
  ).toBeVisible();
  await expect(page.getByRole('radio', { name: 'Padel' })).toHaveCount(0);
});
