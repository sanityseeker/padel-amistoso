import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import {
  adminHeaders,
  createTournament,
  expectFooter,
  loginAdmin,
  openMatchTool,
  patchTvSettings,
} from './helpers';

interface Secret {
  name: string;
  passphrase: string;
  token: string;
}
interface TeamMatch {
  id: string;
  team1_ids: string[];
  team2_ids: string[];
  effective_points_target?: number;
  round_label: string;
}

// A request that a route handler still fetches when the test ends must not fail the test.
test.afterEach(({ page }) => page.unrouteAll({ behavior: 'ignoreErrors' }));

// A Mexicano tournament with `required` confirmation, a Hub profile for Ana and the id and token
// of one opponent (so the other side of a match can act through the API).
async function setup(request: APIRequestContext, label: string) {
  const { id, headers } = await createTournament(request, 'mex', `${label} ${Date.now()}`);
  await patchTvSettings(request, id, { score_confirmation: 'required' });
  const secrets = (
    await (await request.get(`/api/tournaments/${id}/player-secrets`, { headers })).json()
  ).players as Record<string, Secret>;
  const [anaId, ana] = Object.entries(secrets).find(([, p]) => p.name === 'Ana')!;
  const profile = await (
    await request.post('/api/player-profile', {
      data: {
        participant_passphrase: ana.passphrase,
        name: 'Ana',
        email: `hub-${Date.now()}-${Math.random().toString(16).slice(2)}@example.com`,
      },
    })
  ).json();
  const matches = (await (await request.get(`/api/tournaments/${id}/mex/matches`)).json())
    .current_matches as TeamMatch[];
  const match = matches.find((m) => [...m.team1_ids, ...m.team2_ids].includes(anaId))!;
  const mySide = match.team1_ids.includes(anaId) ? match.team1_ids : match.team2_ids;
  const otherSide = mySide === match.team1_ids ? match.team2_ids : match.team1_ids;
  const opponent = secrets[otherSide[0]!]!;
  const auth = await (
    await request.post(`/api/tournaments/${id}/player-auth`, { data: { token: opponent.token } })
  ).json();
  return {
    id,
    headers,
    match,
    profile,
    target: match.effective_points_target ?? 24,
    opponent: { Authorization: `Bearer ${auth.access_token}` },
  };
}

// Open the Hub from an email link and wait until the token has been exchanged and the space loaded.
async function openHub(page: Page, token: string) {
  const space = page.waitForResponse(
    (r) => r.url().includes('/api/player-profile/space') && r.ok(),
  );
  await page.goto(`/player#token=${encodeURIComponent(token)}`);
  await space;
  // A later page.goto reloads the app: wait until the session is stored, or it lands on the sign-in screen.
  await page.waitForFunction(() => !!localStorage.getItem('padel-player-profile'));
}

test('signed-out deep links return to the requested Hub page after login', async ({
  page,
  request,
}) => {
  const { profile, id } = await setup(request, 'Deep link');
  await page.goto('/player/ratings');
  await expect(page.getByRole('heading', { name: 'Player Hub' })).toBeVisible();
  await page.getByLabel(/^Player passphrase/).fill(profile.profile.passphrase);
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await expect(page).toHaveURL(/\/player\/ratings$/);
  await expect(page.getByRole('heading', { name: 'Stats', exact: true })).toBeVisible();
  // An email link keeps landing on /player and is stripped from the address bar.
  await page.goto(`/player/matches/tournament/${id}`);
  await expect(page.getByRole('heading', { name: 'Up next' })).toBeVisible();
  await page.goto('/player/does-not-exist');
  await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible();
});

test('a player corrects the opponent score and the organizer sees it in the history', async ({
  page,
  request,
}) => {
  const { id, match, profile, target, opponent } = await setup(request, 'Correct');
  // The opponent submits 16-8; Ana is the opposing side and sees Confirm / Correct on her Hub.
  expect(
    (
      await request.post(`/api/tournaments/${id}/mex/record`, {
        headers: opponent,
        data: { match_id: match.id, score1: target - 8, score2: 8 },
      })
    ).ok(),
  ).toBeTruthy();
  await openHub(page, profile.access_token);
  const card = page.getByTestId('active-tournament');
  await expect(card.getByRole('button', { name: 'Confirm score' })).toBeVisible();
  await card.getByRole('button', { name: 'Correct score' }).click();
  const sheet = page.getByRole('dialog', { name: 'Correct the score' });
  await sheet.getByLabel(/^First side/).fill(String(target - 10));
  await sheet.getByLabel(/^Second side/).fill('10');
  await sheet.getByRole('button', { name: 'Send correction' }).click();
  await expect(sheet).not.toBeVisible();
  await expect(card.getByText(/Correction sent/)).toBeVisible();
  const matches = await (await request.get(`/api/tournaments/${id}/mex/matches`)).json();
  const stored = matches.all_matches.find((m: { id: string }) => m.id === match.id);
  expect(stored.disputed).toBe(true);
  expect(stored.dispute_score).toEqual([target - 10, 10]);

  // Organizer side: the review queue and the score history.
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}?view=review`);
  await expect(page.getByTestId('review-queue')).toBeVisible();
  await page.goto(`/admin/t/${id}?filter=all`);
  // The Review tab keeps its own card for this match mounted (hidden), so pick the match row.
  const row = page.locator(`[data-testid="match-row"][data-match-id="${match.id}"]`);
  await expect(row).toBeVisible();
  await openMatchTool(page, row, 'Score history');
  await expect(page.getByTestId('history-list')).toContainText('Correction proposed');
});

test('the submitting player escalates a correction and the organizer sees it', async ({
  page,
  request,
}) => {
  const { id, match, profile, target, opponent, headers } = await setup(request, 'Escalate');
  await openHub(page, profile.access_token);
  const card = page.getByTestId('active-tournament');
  // The card fills in after the space, the status and the matches have loaded: three requests in a row.
  await expect(card.getByRole('button', { name: 'Enter score' })).toBeEnabled({ timeout: 20_000 });
  await card.getByRole('button', { name: 'Enter score' }).click();
  const sheet = page.getByRole('dialog', { name: 'Submit your score' });
  await sheet.getByLabel(/^First side/).fill('15');
  await sheet.getByLabel(/^Second side/).fill(String(target - 15));
  // Wait for the submit round trip, not for a timeout: the card re-renders from the refetch.
  const submitted = page.waitForResponse(
    (r) => r.url().includes('/mex/record') && r.request().method() === 'POST',
  );
  await sheet.getByRole('button', { name: 'Submit score' }).click();
  await sheet.getByRole('button', { name: 'Send this score' }).click();
  expect((await submitted).ok()).toBeTruthy();
  await expect(sheet).not.toBeVisible();
  await expect(card.getByText(/Waiting for the other side/)).toBeVisible();
  // The opponent proposes another score through the API.
  expect(
    (
      await request.post(`/api/tournaments/${id}/matches/${match.id}/correct`, {
        headers: opponent,
        data: { match_id: match.id, score1: 9, score2: target - 9 },
      })
    ).ok(),
  ).toBeTruthy();
  await page.reload();
  const refreshed = page.getByTestId('active-tournament');
  await expect(refreshed.getByRole('button', { name: 'Accept correction' })).toBeVisible();
  const escalated = page.waitForResponse(
    (r) => r.url().includes('/escalate-dispute') && r.request().method() === 'POST',
  );
  await refreshed.getByRole('button', { name: 'Escalate to the organizer' }).click();
  expect((await escalated).ok()).toBeTruthy();
  await expect(refreshed.getByText(/organizer is settling/)).toBeVisible();
  const matches = await (
    await request.get(`/api/tournaments/${id}/mex/matches`, { headers })
  ).json();
  expect(matches.all_matches.find((m: { id: string }) => m.id === match.id).dispute_escalated).toBe(
    true,
  );
  await adminHeaders(request);
  await loginAdmin(page);
  await page.goto(`/admin/t/${id}?view=review`);
  await expect(page.getByText('Escalated by a player: only you can settle it.')).toBeVisible();
});

test('unlinking an event removes it from the player list', async ({ page, request }) => {
  const { profile, id } = await setup(request, 'Unlink');
  await openHub(page, profile.access_token);
  await expect(page.getByRole('heading', { name: 'Ana', exact: true })).toBeVisible();
  await page.goto('/player/matches');
  const card = page.getByTestId('event-card').first();
  await card.getByRole('button', { name: /^Event options/ }).click();
  await page.getByRole('menuitem', { name: 'Unlink from my profile' }).click();
  await page
    .getByRole('dialog', { name: 'Unlink this event?' })
    .getByRole('button', { name: 'Unlink', exact: true })
    .click();
  await expect(page.getByText('No active events')).toBeVisible();
  void id;
});

test('the tournament path and notifications show on the event page', async ({ page, request }) => {
  const { profile, id } = await setup(request, 'Path');
  await openHub(page, profile.access_token);
  await expect(page.getByRole('heading', { name: 'Ana', exact: true })).toBeVisible();
  await page.goto(`/player/matches/tournament/${id}`);
  await expect(page.getByRole('heading', { name: 'Your tournament' })).toBeVisible();
  await expect(
    page.getByTestId('tournament-path').or(page.getByText(/Your path appears|not available/)),
  ).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Notifications' })).toBeVisible();
  // Every section but Up next folds from its heading, and stays folded after a reload.
  const toggle = page.getByRole('button', { name: 'Your tournament' });
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await page.reload();
  await expect(page.getByRole('button', { name: 'Your tournament' })).toHaveAttribute(
    'aria-expanded',
    'false',
  );
  await expect(page.getByRole('button', { name: 'Notifications' })).toHaveAttribute(
    'aria-expanded',
    'true',
  );
});

test('recover by participation is offered next to passphrase recovery', async ({ page }) => {
  await page.goto('/player');
  await page.getByRole('button', { name: 'Forgot your passphrase?' }).click();
  await page.getByLabel(/^Email address/).fill('nobody@example.com');
  const request = page.waitForRequest(
    (r) =>
      r.url().endsWith('/api/player-profile/recover-by-participation') && r.method() === 'POST',
  );
  await page.getByRole('button', { name: 'I played in an event but have no profile' }).click();
  const sent = await request;
  expect(sent.postDataJSON()).toEqual({ email: 'nobody@example.com' });
  expect(sent.headers()['authorization']).toBeUndefined();
});

test('the Hub bottom navigation on a phone has the Hub sections', async ({ page, request }) => {
  const { profile } = await setup(request, 'Phone');
  await page.setViewportSize({ width: 390, height: 844 });
  await openHub(page, profile.access_token);
  // The email-link token is exchanged first; the Hub sections only exist for a signed-in session.
  await expect(page.getByRole('heading', { name: 'Ana', exact: true })).toBeVisible();
  const nav = page.getByRole('navigation', { name: 'Pages' });
  for (const name of ['Events', 'Hub', 'My events', 'Stats', 'Profile'])
    await expect(nav.getByRole('link', { name, exact: true })).toBeVisible();
  await nav.getByRole('link', { name: 'Profile' }).click();
  await expect(page).toHaveURL(/\/player\/me$/);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
  ).toBeTruthy();
});

test('a Ratings leaderboard row and a result name open the player card', async ({
  page,
  request,
}) => {
  const { id, headers, match, profile } = await setup(request, 'Board card');
  expect(
    (
      await request.post(`/api/tournaments/${id}/mex/record`, {
        headers,
        data: { match_id: match.id, score1: 14, score2: 10 },
      })
    ).ok(),
  ).toBeTruthy();
  await openHub(page, profile.access_token);
  await page.goto('/player/ratings');
  // Ana's own row has a profile; unlinked participants' rows open nothing.
  // The shared test database has many players called Ana: take the signed-in player's own row.
  await page
    .locator('tr[data-self]')
    .getByRole('button', { name: 'Open profile for Ana', exact: true })
    .click();
  const card = page.getByRole('dialog');
  await expect(card.getByTestId('profile-player-card')).toBeVisible();
  // The Hub always has a community picked (here the open one), and the card follows it.
  await expect(card.getByTestId('card-scope-label')).toHaveText('Open');
  await expect(card.getByTestId('tv-card-match')).toHaveCount(1);
  await page.keyboard.press('Escape');
  await expect(card).toBeHidden();
  // A name in the recent results opens that player's card from the event.
  await page.getByTestId('elo-row').getByTestId('player-name').first().click();
  await expect(page.getByRole('dialog').getByTestId('tv-player-card')).toBeVisible();
  await expect(page.getByRole('dialog').getByTestId('card-no-profile')).toBeVisible();
});

test('a player card lists 10 matches and offers 25 or all when there are more', async ({
  page,
  request,
}) => {
  const { id, headers, match, profile } = await setup(request, 'Card length');
  expect(
    (
      await request.post(`/api/tournaments/${id}/mex/record`, {
        headers,
        data: { match_id: match.id, score1: 14, score2: 10 },
      })
    ).ok(),
  ).toBeTruthy();
  const requested: string[] = [];
  await page.route('**/api/player-cards/**', async (route) => {
    const url = new URL(route.request().url());
    const limit = Number(url.searchParams.get('limit') ?? '10');
    requested.push(url.searchParams.get('limit') ?? '');
    const all = Array.from({ length: 30 }, (_, i) => ({
      tournament_name: `Event ${i}`,
      sport: 'padel',
      score: [6, 2],
      sets: [],
      team1: ['Ana'],
      team2: ['Zoe'],
      side: 1,
      outcome: 'W',
      elo_delta: 1,
      partners: [],
      opponents: ['Zoe'],
      partner_profiles: [],
      opponent_profiles: [null],
    }));
    await route.fulfill({
      json: {
        profile_id: 'p1',
        name: 'Ana',
        scope: { kind: 'all', id: null, label: '' },
        sport: null,
        is_team: false,
        members: [],
        stats: [],
        top_partners: [],
        top_opponents: [],
        recent_matches: all.slice(0, limit),
        recent_total: all.length,
        unlisted_matches: 0,
      },
    });
  });
  await openHub(page, profile.access_token);
  await page.goto('/player/ratings');
  await page
    .locator('tr[data-self]')
    .getByRole('button', { name: 'Open profile for Ana', exact: true })
    .click();
  const card = page.getByRole('dialog');
  await expect(card.getByTestId('tv-card-match')).toHaveCount(10);
  const limit = card.getByTestId('history-limit');
  await limit.getByText('25', { exact: true }).click();
  await expect(card.getByTestId('tv-card-match')).toHaveCount(25);
  await limit.getByText('All', { exact: true }).click();
  await expect(card.getByTestId('tv-card-match')).toHaveCount(30);
  expect(requested).toEqual(expect.arrayContaining(['10', '25', '500']));
});

test('a club board the player may not see shows a members-only line, not an error', async ({
  page,
  request,
}) => {
  const { profile } = await setup(request, 'Board gate');
  await page.route('**/api/player-profile/leaderboard*', (route) =>
    route.fulfill({
      status: 403,
      json: { detail: "Only club members and the club's organizers can see this" },
    }),
  );
  await openHub(page, profile.access_token);
  await page.goto('/player/ratings');
  await expect(page.getByTestId('board-members-only')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0);
});

test('the community picker heads every Hub page and the sport choice carries across them', async ({
  page,
  request,
}) => {
  const { profile } = await setup(request, 'Filters');
  // A player rated in both sports, with one community to choose from.
  await page.route('**/api/player-profile/space?**', async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    json.profile.elo_padel_matches = 3;
    json.profile.elo_tennis_matches = 2;
    json.player_communities = [
      { id: 'north', name: 'North League' },
      { id: 'open', name: 'Open' },
    ];
    json.elo_change = { padel: 0, tennis: 0 };
    await route.fulfill({ response, json });
  });
  await openHub(page, profile.access_token);
  const filters = page.getByTestId('hub-filters');
  const list = filters.getByRole('radiogroup', { name: 'Community or club' });
  await expect(list).toBeVisible();
  await filters.getByText('Tennis', { exact: true }).click();
  // There is no all-communities view: the Hub opens where a tournament is in progress, one card, tennis only.
  await expect(list.getByRole('radio', { name: /Open community/ })).toBeChecked();
  await expect(page.getByTestId('player-card')).toHaveCount(1);
  await expect(page.getByTestId('player-card').first()).toContainText('Tennis rating');

  await page.goto('/player/ratings');
  await expect(filters.getByRole('radio', { name: 'Tennis' })).toBeChecked();
  await page.goto('/player/me');
  await expect(list).toBeVisible();
  // Profile does not split by sport, so only the community picker shows there.
  await expect(filters.getByRole('radio', { name: 'Tennis' })).toHaveCount(0);
  await page.goto('/player');
  await expect(page.getByTestId('player-card').first()).toContainText('Tennis rating');
});

test('the list of communities and clubs counts what waits in each, and Stats compares the clubs', async ({
  page,
  request,
}) => {
  const { profile } = await setup(request, 'Elsewhere');
  // The live tournament belongs to the open community and Club One; North League has nothing.
  await page.route('**/api/player-profile/space?**', async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    json.player_communities = [
      { id: 'north', name: 'North League' },
      { id: 'open', name: 'Open' },
    ];
    json.player_clubs = [
      { id: 'one', name: 'Club One', community_id: 'north' },
      { id: 'two', name: 'Club Two', community_id: 'north' },
    ];
    json.profile.elo_padel_matches = 3;
    for (const e of json.entries) Object.assign(e, { club_id: 'one', wins: 2, losses: 1 });
    if (/community_id=north|club_id=/.test(route.request().url())) json.entries = [];
    await route.fulfill({ response, json });
  });
  await openHub(page, profile.access_token);
  const list = page.getByRole('radiogroup', { name: 'Community or club' });
  // The Hub opens on the first place with a tournament in progress.
  await expect(list.getByRole('radio', { name: /Club One/ })).toBeChecked();
  await expect(list.getByRole('radio', { name: /North League/ })).not.toContainText('Active');
  await expect(list.getByRole('radio', { name: /Open community/ })).toContainText('Active: 1');
  await expect(list.getByRole('radio', { name: /Club One/ })).toContainText('Active: 1');
  await list.getByRole('radio', { name: /North League/ }).click();
  await expect(page.getByTestId('active-tournament')).toHaveCount(0);
  await list.getByRole('radio', { name: /Open community/ }).click();
  await expect(page.getByTestId('active-tournament')).toHaveCount(1);

  await page.goto('/player/ratings');
  const clubs = page.getByTestId('club-stats');
  await expect(clubs.getByRole('row').filter({ hasText: 'Club One' })).toContainText('2–1');
  await expect(clubs.getByRole('row').filter({ hasText: 'Club Two' })).toContainText('0–0');
  await clubs.getByRole('button', { name: 'Club Two' }).click();
  await expect(list.getByRole('radio', { name: /Club Two/ })).toBeChecked();
});

test('on a phone the communities and clubs take one row, and a button lists them all', async ({
  page,
  request,
}) => {
  const { profile } = await setup(request, 'Pills');
  await page.route('**/api/player-profile/space?**', async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    json.player_communities = [
      { id: 'north', name: 'Northern Padel League' },
      { id: 'open', name: 'Open' },
    ];
    json.player_clubs = [
      { id: 'one', name: 'First Racket Club', community_id: 'north' },
      { id: 'two', name: 'Second Racket Club', community_id: 'north' },
    ];
    await route.fulfill({ response, json });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await openHub(page, profile.access_token);
  const pills = page.getByRole('radiogroup', { name: 'Community or club' });
  // The pill with a tournament in progress leads the row.
  await expect(pills.getByRole('radio').first()).toContainText('Open community');
  expect((await page.getByTestId('hub-filters').boundingBox())!.height).toBeLessThan(50);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
  ).toBeTruthy();
  await page.getByRole('button', { name: 'Show all (4)' }).click();
  const sheet = page.getByRole('dialog', { name: 'Community or club' });
  await expect(sheet.getByRole('button', { name: /Open community/ })).toContainText('Active: 1');
  await sheet.getByRole('button', { name: 'Second Racket Club' }).click();
  await expect(sheet).toHaveCount(0);
  const picked = pills.getByRole('radio', { name: 'Second Racket Club' });
  await expect(picked).toBeChecked();
  await expect(picked).toBeInViewport({ ratio: 0.9 });
  // Where they all fit there is nothing more to list.
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByRole('button', { name: 'Show all (4)' })).toHaveCount(0);
});

// ---- Sport filter (Padel / Tennis / All) -----------------------------------------------------

const SPORT_KEY = 'padel-player-sport';

// Ana with an active padel and an active tennis tournament linked to one Hub profile.
async function mixedSports(request: APIRequestContext, label: string) {
  const base = await setup(request, label);
  const tennisName = `${label} tennis ${Date.now()}`;
  const tennis = await createTournament(request, 'mex', tennisName, { sport: 'tennis' });
  const secrets = (
    await (
      await request.get(`/api/tournaments/${tennis.id}/player-secrets`, { headers: tennis.headers })
    ).json()
  ).players as Record<string, Secret>;
  const ana = Object.values(secrets).find((p) => p.name === 'Ana')!;
  const linked = await request.post('/api/player-profile/link', {
    headers: { Authorization: `Bearer ${base.profile.access_token}` },
    data: { entity_type: 'tournament', entity_id: tennis.id, passphrase: ana.passphrase },
  });
  expect(linked.ok()).toBeTruthy();
  return { ...base, tennisId: tennis.id, tennisName };
}

// One handler for the space request: route.fetch() skips other handlers, so a second route would drop the first.
const rated =
  (
    padel: number,
    tennis: number,
    mutate?: (space: { entries: Record<string, unknown>[] }) => void,
  ) =>
  async (page: Page) =>
    page.route('**/api/player-profile/space?**', async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      json.profile.elo_padel_matches = padel;
      json.profile.elo_tennis_matches = tennis;
      mutate?.(json);
      await route.fulfill({ response, json });
    });

test('the sport filter defaults to All, filters the Hub, survives a reload and is absent on Ratings', async ({
  page,
  request,
}) => {
  const { profile, tennisName } = await mixedSports(request, 'Sport filter');
  await rated(3, 2)(page);
  await openHub(page, profile.access_token);
  const filters = page.getByTestId('hub-filters');
  await expect(filters.getByRole('radio')).toHaveCount(3);
  await expect(filters.getByRole('radio', { name: 'All' })).toBeChecked();
  await expect(page.getByTestId('active-tournament')).toHaveCount(2);
  await expect(page.getByTestId('player-card')).toHaveCount(2);

  await filters.getByText('Tennis', { exact: true }).click();
  await expect(page.getByTestId('active-tournament')).toHaveCount(1);
  await expect(page.getByTestId('active-tournament')).toContainText(tennisName);
  await expect(page.getByTestId('player-card')).toHaveCount(1);
  await filters.getByText('Padel', { exact: true }).click();
  await expect(page.getByTestId('active-tournament')).toHaveCount(1);
  await expect(page.getByTestId('active-tournament')).not.toContainText(tennisName);

  await filters.getByText('Tennis', { exact: true }).click();
  await page.reload();
  await expect(filters.getByRole('radio', { name: 'Tennis' })).toBeChecked();
  await expect(page.getByTestId('active-tournament')).toHaveCount(1);

  // Ratings shows one sport at a time: no All there.
  await page.goto('/player/ratings');
  await expect(filters.getByRole('radio')).toHaveCount(2);
  await expect(filters.getByRole('radio', { name: 'All' })).toHaveCount(0);
  await expect(filters.getByRole('radio', { name: 'Tennis' })).toBeChecked();
  // With All saved, Ratings highlights the first sport and leaves the stored choice alone.
  await page.goto('/player');
  await filters.getByText('All', { exact: true }).click();
  await page.goto('/player/ratings');
  await expect(filters.getByRole('radio', { name: 'Padel' })).toBeChecked();
  expect(await page.evaluate((key) => localStorage.getItem(key), SPORT_KEY)).toBe('all');
});

test('My events follows the sport filter, with All included', async ({ page, request }) => {
  const { profile } = await mixedSports(request, 'My events sport');
  await rated(3, 2)(page);
  await openHub(page, profile.access_token);
  await page.goto('/player/matches');
  const filters = page.getByTestId('hub-filters');
  await expect(filters.getByRole('radio')).toHaveCount(3);
  await expect(filters.getByRole('radio', { name: 'All' })).toBeChecked();
  await expect(page.getByTestId('event-card')).toHaveCount(2);
  await expect(page.getByText('Active (2)', { exact: true })).toBeVisible();
  await filters.getByText('Tennis', { exact: true }).click();
  await expect(page.getByTestId('event-card')).toHaveCount(1);
  await expect(page.getByText('Active (1)', { exact: true })).toBeVisible();
});

test('a filter that hides every active tournament offers to show all sports', async ({
  page,
  request,
}) => {
  const { profile } = await mixedSports(request, 'Sport empty');
  // The padel tournament counts as finished here, so padel has nothing active.
  await rated(3, 2, (space) => {
    for (const entry of space.entries)
      if (entry.sport === 'padel') {
        entry.status = 'finished';
        entry.finished_at = new Date().toISOString();
      }
  })(page);
  await page.addInitScript((key) => localStorage.setItem(key, 'padel'), SPORT_KEY);
  await openHub(page, profile.access_token);
  await expect(page.getByText('No active tournaments in this sport.')).toBeVisible();
  await expect(page.getByTestId('active-tournament')).toHaveCount(0);
  await page.getByRole('button', { name: 'Show all sports' }).click();
  await expect(page.getByTestId('hub-filters').getByRole('radio', { name: 'All' })).toBeChecked();
  await expect(page.getByTestId('active-tournament')).toHaveCount(1);
});

test('a player rated only in padel still sees an active tennis tournament', async ({
  page,
  request,
}) => {
  const { profile, tennisName } = await mixedSports(request, 'Sport unrated');
  await rated(3, 0)(page);
  await page.addInitScript((key) => localStorage.setItem(key, 'padel'), SPORT_KEY);
  await openHub(page, profile.access_token);
  // One rated sport: no switcher, and the saved padel choice does not hide the tennis event.
  await expect(page.getByTestId('hub-filters')).toHaveCount(0);
  await expect(page.getByTestId('active-tournament')).toHaveCount(2);
  await expect(page.getByText(tennisName)).toBeVisible();
});

test('an empty stored sport reads as All', async ({ page, request }) => {
  const { profile } = await mixedSports(request, 'Sport blank');
  await rated(3, 2)(page);
  await page.addInitScript((key) => localStorage.setItem(key, ''), SPORT_KEY);
  await openHub(page, profile.access_token);
  await expect(page.getByTestId('hub-filters').getByRole('radio', { name: 'All' })).toBeChecked();
  await expect(page.getByTestId('active-tournament')).toHaveCount(2);
});

// The red dot on one item of the Hub navigation.
const navDot = (page: Page, item: string) =>
  page
    .getByRole('navigation', { name: 'Player Hub' })
    .getByRole('link', { name: item, exact: true })
    .getByTestId('nav-dot');

// ---- Entry fee badge --------------------------------------------------------------------------

test('a payment badge on the active tournament card opens the payment sheet', async ({
  page,
  request,
}) => {
  const { id, profile, headers } = await setup(request, 'Hub fee');
  expect(
    (
      await request.patch(`/api/tournaments/${id}/payment-settings`, {
        headers,
        data: { fee_cents: 1500, currency: 'EUR', instructions: 'Pay the organizer.' },
      })
    ).ok(),
  ).toBeTruthy();
  await openHub(page, profile.access_token);
  const card = page.getByTestId('active-tournament');
  const badge = card.getByTestId('payment-badge');
  await expect(badge).toHaveText('Pay €15.00');
  // A tournament badge is on the Hub, so the Hub item lights; My events shows no badge of its own here.
  await expect(navDot(page, 'Hub')).toHaveCount(1);
  await expect(navDot(page, 'My events')).toHaveCount(0);
  await badge.click();
  const sheet = page.getByRole('dialog', { name: 'Entry fee' });
  await expect(sheet).toContainText('Pay the organizer.');
  // The payment method is required before "I've paid".
  await expect(sheet.getByRole('button', { name: "I've paid" })).toBeDisabled();
  await sheet.getByRole('combobox', { name: 'Payment method' }).click();
  await page.getByRole('option', { name: 'Bizum (phone)', exact: true }).click();
  await sheet.getByLabel('Reference or note').fill('Bizum done');
  await sheet.getByRole('button', { name: "I've paid" }).click();
  await expect(sheet.getByRole('status')).toContainText('Reported');
  await page.keyboard.press('Escape');
  await expect(badge).toHaveText('Payment reported');
  // A reported payment waits for the organizer: no dot.
  await expect(navDot(page, 'Hub')).toHaveCount(0);
  // The organizer's confirmation removes the badge and the event page says so in one line.
  const secrets = (
    await (await request.get(`/api/tournaments/${id}/player-secrets`, { headers })).json()
  ).players as Record<string, Secret>;
  const anaId = Object.entries(secrets).find(([, p]) => p.name === 'Ana')![0];
  expect(
    (
      await request.patch(`/api/tournaments/${id}/payments/${anaId}`, {
        headers,
        data: { status: 'paid' },
      })
    ).ok(),
  ).toBeTruthy();
  await page.goto(`/player/matches/tournament/${id}`);
  await expect(page.getByTestId('payment-settled')).toHaveText('Entry fee: paid');
  await expect(page.getByTestId('payment-badge')).toHaveCount(0);
  await page.goto('/player');
  await expect(page.getByTestId('payment-badge')).toHaveCount(0);
});

test('the event page puts the open payment in its own block above the matches', async ({
  page,
  request,
}) => {
  const { id, profile, headers } = await setup(request, 'Event fee');
  expect(
    (
      await request.patch(`/api/tournaments/${id}/payment-settings`, {
        headers,
        data: { fee_cents: 1500, currency: 'EUR', instructions: 'Pay the organizer.' },
      })
    ).ok(),
  ).toBeTruthy();
  await openHub(page, profile.access_token);
  await page.getByTestId('active-tournament').getByRole('link').first().click();
  await page.waitForURL(/\/player\/matches\/tournament\//);
  const block = page.getByTestId('event-payment');
  await expect(block).toBeVisible();
  // The header keeps a plain status; the one button lives in the block.
  await expect(page.getByTestId('payment-status')).toHaveText('Payment due');
  await expect(page.getByTestId('payment-badge')).toHaveCount(1);
  await expect(block.getByTestId('payment-badge')).toHaveText('Pay €15.00');
  // Above the match sections.
  const upNext = page.getByTestId('event-up-next');
  if (await upNext.count()) {
    const b = (await block.boundingBox())!;
    const u = (await upNext.boundingBox())!;
    expect(b.y).toBeLessThan(u.y);
  }
  // Keyboard: focus the button, Enter opens the dialog.
  await block.getByTestId('payment-badge').focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog', { name: 'Entry fee' })).toContainText('Pay the organizer.');
});

test('a sign-up and its fee show on the Hub and light its dot', async ({ page, request }) => {
  const { profile, headers } = await setup(request, 'Lobby dot');
  const lobby = await (
    await request.post('/api/registrations', {
      headers,
      data: { name: `Dot lobby ${Date.now()}`, auto_send_email: false },
    })
  ).json();
  expect(
    (
      await request.post(`/api/registrations/${lobby.id}/registrant`, {
        headers,
        data: { player_name: 'Ana', profile_id: profile.profile.id },
      })
    ).ok(),
  ).toBeTruthy();
  expect(
    (
      await request.patch(`/api/registrations/${lobby.id}/payment-settings`, {
        headers,
        data: { fee_cents: 1500, currency: 'EUR' },
      })
    ).ok(),
  ).toBeTruthy();
  await openHub(page, profile.access_token);
  await expect(navDot(page, 'Hub')).toHaveCount(1);
  await expect(navDot(page, 'My events')).toHaveCount(0);
  const signUp = page.getByTestId('sign-up').filter({ hasText: 'Dot lobby' });
  await expect(signUp.getByTestId('payment-badge')).toHaveText('Pay €15.00');
  // It opens inside the Hub, with the sign-up page one button away.
  await signUp.getByRole('link').click();
  await expect(page).toHaveURL(/\/player\/matches\/registration\//);
  await expect(page.getByRole('link', { name: 'See or change my sign-up' })).toHaveAttribute(
    'href',
    /^\/register\//,
  );
  // The phone tab bar has the same dot.
  await page.setViewportSize({ width: 390, height: 844 });
  const tab = page
    .getByRole('navigation', { name: 'Pages' })
    .getByRole('link', { name: 'Hub', exact: true });
  await expect(tab.getByTestId('nav-dot')).toHaveCount(1);
  await page.goto('/player/matches');
  await expect(
    page.getByTestId('event-card').filter({ hasText: 'Dot lobby' }).getByTestId('payment-badge'),
  ).toHaveText('Pay €15.00');
});

test('a closed sign-up stays on the Hub and its page says it is closed', async ({
  page,
  request,
}) => {
  const { profile, headers } = await setup(request, 'Closed lobby');
  const name = `Closed lobby ${Date.now()}`;
  const lobby = await (
    await request.post('/api/registrations', {
      headers,
      data: { name, auto_send_email: false },
    })
  ).json();
  expect(
    (
      await request.post(`/api/registrations/${lobby.id}/registrant`, {
        headers,
        data: { player_name: 'Ana', profile_id: profile.profile.id },
      })
    ).ok(),
  ).toBeTruthy();
  expect(
    (
      await request.patch(`/api/registrations/${lobby.id}`, { headers, data: { open: false } })
    ).ok(),
  ).toBeTruthy();
  await openHub(page, profile.access_token);
  const signUp = page.getByTestId('sign-up').filter({ hasText: name });
  await expect(signUp.getByText('Sign-ups closed')).toBeVisible();
  await signUp.getByRole('link').click();
  await expect(page.getByRole('heading', { name })).toBeVisible();
  await expect(
    page.getByText(
      'Sign-ups are closed and you are signed up. Your matches appear here when the organizer adds you to a tournament.',
    ),
  ).toBeVisible();
  await expect(page.getByRole('link', { name: 'See my sign-up' })).toHaveAttribute(
    'href',
    /^\/register\//,
  );
  await page.goto('/player/matches');
  await expect(
    page.getByTestId('event-card').filter({ hasText: name }).getByText('Sign-ups closed'),
  ).toBeVisible();
});

test('a finished event with a lost final shows Finalist, not the rank before the play-offs', async ({
  page,
  request,
}) => {
  const { profile } = await setup(request, 'Lost final');
  await page.route('**/api/player-profile/space**', async (route) => {
    const response = await route.fetch();
    const space = await response.json();
    space.entries.push({
      ...space.entries[0],
      entity_id: 'lost-final',
      entity_name: 'Lost final night',
      status: 'finished',
      auto_login_token: null,
      finished_at: '2026-05-01T18:00:00+00:00',
      rank: 1,
      total_players: 8,
      playoff_stage: 'Final',
      playoff_stage_rank: 2,
    });
    space.entries.push({
      ...space.entries.at(-1),
      entity_id: 'lost-grand-final',
      entity_name: 'Double elimination night',
      playoff_stage: 'Grand Final',
    });
    await route.fulfill({ response, json: space });
  });
  await openHub(page, profile.access_token);
  const past = page.getByTestId('past-tournament').filter({ hasText: 'Lost final night' });
  await expect(past.getByText('Finalist', { exact: true })).toBeVisible();
  await expect(past).not.toContainText('#1');
  await expect(
    page
      .getByTestId('past-tournament')
      .filter({ hasText: 'Double elimination night' })
      .getByText('Finalist', { exact: true }),
  ).toBeVisible();
  await page.goto('/player/matches?tab=finished');
  const stats = page
    .getByTestId('event-card')
    .filter({ hasText: 'Lost final night' })
    .getByTestId('entry-stats');
  await expect(stats).toContainText('Finalist');
  await expect(stats).not.toContainText('#1');
  await expect(stats).not.toContainText('of 8');
});

test('an open payment stays on the Hub when the sport filter hides its sport', async ({
  page,
  request,
}) => {
  const { profile, headers, tennisId, tennisName } = await mixedSports(request, 'Filter fee');
  expect(
    (
      await request.patch(`/api/tournaments/${tennisId}/payment-settings`, {
        headers,
        data: { fee_cents: 1000, currency: 'EUR' },
      })
    ).ok(),
  ).toBeTruthy();
  await rated(3, 2)(page);
  await page.addInitScript((key) => localStorage.setItem(key, 'padel'), SPORT_KEY);
  await openHub(page, profile.access_token);
  const filters = page.getByTestId('hub-filters');
  await expect(filters.getByRole('radio', { name: 'Padel' })).toBeChecked();
  // The tennis tournament is outside the Padel filter but owes a fee: it stays, with its badge.
  const owing = page.getByTestId('active-tournament').filter({ hasText: tennisName });
  await expect(owing.getByTestId('payment-badge')).toHaveText('Pay €10.00');
  await expect(page.getByTestId('active-tournament')).toHaveCount(2);
  await expect(navDot(page, 'Hub')).toHaveCount(1);
  // Once it is paid the filter applies again.
  const secrets = (
    await (await request.get(`/api/tournaments/${tennisId}/player-secrets`, { headers })).json()
  ).players as Record<string, Secret>;
  const anaId = Object.entries(secrets).find(([, p]) => p.name === 'Ana')![0];
  expect(
    (
      await request.patch(`/api/tournaments/${tennisId}/payments/${anaId}`, {
        headers,
        data: { status: 'paid' },
      })
    ).ok(),
  ).toBeTruthy();
  await page.reload();
  await expect(page.getByTestId('active-tournament')).toHaveCount(1);
});

// Without SMTP the server verifies every address at once, so an unverified one is faked here.
const unverified = (page: Page) =>
  page.route('**/api/player-profile/space**', async (route) => {
    const response = await route.fetch();
    const space = await response.json();
    space.profile.email_verified = false;
    await route.fulfill({ response, json: space });
  });

test('a new player sees the first steps and can hide them for good', async ({ page, request }) => {
  const { profile } = await setup(request, 'First steps');
  await page.setViewportSize({ width: 390, height: 844 });
  await unverified(page);
  await openHub(page, profile.access_token);
  const steps = page.getByRole('region', { name: 'First steps' });
  await expect(steps.getByRole('listitem').first()).toHaveText(/Done.*Join an event/);
  await expect(steps.getByRole('button', { name: 'Resend verification' })).toBeVisible();
  // The to-do card asks for the same thing, so it waits.
  await expect(page.getByTestId('todo-card')).toHaveCount(0);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  await expectFooter(page);
  await steps.getByRole('button', { name: 'Hide first steps' }).click();
  await expect(steps).toHaveCount(0);
  await expect(page.getByTestId('todo-card')).toBeVisible();
  await page.reload();
  await expect(page.getByTestId('todo-card')).toBeVisible();
  await expect(steps).toHaveCount(0);
});

test('a player with a result never sees the first steps', async ({ page, request }) => {
  const { id, match, profile, target, headers } = await setup(request, 'Played');
  expect(
    (
      await request.post(`/api/tournaments/${id}/mex/record`, {
        headers,
        data: { match_id: match.id, score1: target - 8, score2: 8 },
      })
    ).ok(),
  ).toBeTruthy();
  await unverified(page);
  await openHub(page, profile.access_token);
  await expect(page.getByTestId('todo-card')).toBeVisible();
  await expect(page.getByRole('region', { name: 'First steps' })).toHaveCount(0);
});

/** Sign up on the public page, so this browser remembers the entry. */
async function signUpOnPage(page: Page, request: APIRequestContext, who: string) {
  const headers = await adminHeaders(request);
  const event = `Continue lobby ${Date.now()}`;
  const created = await request.post('/api/registrations', {
    headers,
    data: { name: event, auto_send_email: false },
  });
  const id = (await created.json()).id as string;
  await page.goto(`/register/${id}`);
  await page.getByRole('textbox', { name: /^Your name/ }).fill(who);
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  await expect(page.getByRole('heading', { name: `You're registered, ${who}!` })).toBeVisible();
  const passphrase = (await page.getByTestId('entry-passphrase').textContent())!.trim();
  return { id, event, passphrase };
}

test('the Hub login continues as the player who just signed up', async ({ page, request }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { id, event, passphrase } = await signUpOnPage(page, request, 'Cora Continue');
  await page.goto('/player');
  const resume = page.getByRole('button', { name: 'Continue as Cora Continue' });
  await expect(resume).toBeVisible();
  await expect(page.getByText(event)).toBeVisible();
  await expect(page.getByLabel(/^Player passphrase/)).toHaveValue('');
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  await expectFooter(page);
  // Only the token is stored, never the passphrase.
  expect(await page.evaluate((key) => localStorage.getItem(key), `reg_token_${id}`)).not.toContain(
    passphrase,
  );
  // No profile yet: the creation step, with the name filled in.
  await resume.click();
  await expect(page.getByRole('heading', { name: 'Create player profile' })).toBeVisible();
  await expect(page.getByLabel(/^Your name/)).toHaveValue('Cora Continue');
  await page.getByLabel(/^Email address/).fill(`cora-${Date.now()}@example.com`);
  await page.getByRole('button', { name: 'Create player profile' }).click();
  await expect(page.getByRole('heading', { name: 'Cora Continue' })).toBeVisible();
  // Now linked: after a logout the same button goes straight to the Hub.
  await page.goto('/player/me');
  await page.getByRole('main').getByRole('button', { name: 'Log out of Player Hub' }).click();
  await resume.click();
  await expect(page.getByRole('heading', { name: 'Cora Continue' })).toBeVisible();
});

test('the Hub login keeps a saved entry on a server error and forgets a dead one', async ({
  page,
  request,
}) => {
  const { id } = await signUpOnPage(page, request, 'Dana Dead');
  const key = `reg_token_${id}`;
  await page.goto('/player');
  const resume = page.getByRole('button', { name: 'Continue as Dana Dead' });
  await page.route('**/player-login', (route) =>
    route.fulfill({ status: 503, json: { detail: 'Try later' } }),
  );
  await resume.click();
  await expect(page.getByText('Try later')).toBeVisible();
  await expect(resume).toBeVisible();
  await page.unroute('**/player-login');
  await page.evaluate((k) => {
    const saved = JSON.parse(localStorage.getItem(k)!);
    localStorage.setItem(k, JSON.stringify({ ...saved, token: 'no-such-token' }));
  }, key);
  await page.reload();
  await resume.click();
  await expect(
    page.getByText('That saved sign-up no longer works. Enter your passphrase.'),
  ).toBeVisible();
  await expect(resume).toHaveCount(0);
  await expect(page.getByLabel(/^Player passphrase/)).toBeVisible();
  expect(await page.evaluate((k) => localStorage.getItem(k), key)).toBeNull();
});

test('a dead latest sign-up gives way to the one before it', async ({ page, request }) => {
  const { id } = await signUpOnPage(page, request, 'Earl Earlier');
  await page.getByRole('button', { name: 'Sign up another player' }).click();
  await page.getByRole('textbox', { name: /^Your name/ }).fill('Lara Later');
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  await expect(page.getByRole('heading', { name: "You're registered, Lara Later!" })).toBeVisible();
  await page.evaluate((key) => {
    const saved = JSON.parse(localStorage.getItem(key)!);
    localStorage.setItem(key, JSON.stringify({ ...saved, token: 'no-such-token' }));
  }, `reg_token_${id}`);
  await page.goto('/player');
  await page.getByRole('button', { name: 'Continue as Lara Later' }).click();
  await expect(
    page.getByText('That saved sign-up no longer works. Enter your passphrase.'),
  ).toBeVisible();
  await page.getByRole('button', { name: 'Continue as Earl Earlier' }).click();
  await expect(page.getByRole('heading', { name: 'Create player profile' })).toBeVisible();
  await expect(page.getByLabel(/^Your name/)).toHaveValue('Earl Earlier');
});

// The demo instance has no Hub at all (/player leads to Events), so there is nothing to continue into.
test('the demo instance does not offer to continue as a saved player', async ({ page }) => {
  const port = Number(process.env.AMISTOSO_E2E_PORT ?? 8011) + 1;
  await page.addInitScript(() =>
    localStorage.setItem('reg_token_r1', JSON.stringify({ token: 't', name: 'Demo Dan', at: 1 })),
  );
  await page.goto(`http://127.0.0.1:${port}/player`);
  await expect(page.getByRole('heading', { level: 1, name: 'Events' })).toBeVisible();
  await expect(page.getByRole('button', { name: /^Continue as/ })).toHaveCount(0);
});
