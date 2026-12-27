import { test, expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { adminHeaders, patchTvSettings } from '../e2e/helpers';
import {
  COURTS,
  LANGS,
  NAMES,
  api,
  context,
  saveSpots,
  shoot,
  type Match,
  type Secret,
} from './capture';

/** One language's sample data: a lobby, a group event, a Mexicano and a league. */
async function seed(request: APIRequestContext, lang: string) {
  const lobby = await api(request, 'post', '/api/registrations', {
    name: 'Friday Padel',
    description: 'Friday, 19:00. Two courts.',
    auto_send_email: false,
    questions: [
      {
        key: 'level',
        label: 'Level',
        required: true,
        type: 'choice',
        choices: ['Beginner', 'Advanced'],
      },
    ],
  });
  const alias = `friday-padel-${lang}`;
  await api(request, 'put', `/api/registrations/${lobby.id}/alias`, { alias });
  for (const player_name of NAMES.slice(1))
    await api(request, 'post', `/api/registrations/${lobby.id}/register`, {
      player_name,
      answers: { level: 'Advanced' },
    });

  const gp = await api(request, 'post', '/api/tournaments/group-playoff', {
    name: 'Autumn Cup',
    player_names: NAMES,
    num_groups: 2,
    top_per_group: 2,
    court_names: COURTS,
  });
  await patchTvSettings(request, gp.id, { score_confirmation: 'required' });
  const league = await api(request, 'post', '/api/tournaments/mexicano', {
    name: 'Winter League',
    player_names: NAMES,
    league: true,
    num_rounds: 0,
    player_contacts: Object.fromEntries(NAMES.map((n) => [n, '+34 600 000 000'])),
  });
  const deadline = Math.floor(Date.now() / 1000) + 14 * 24 * 3600;
  await api(request, 'post', `/api/tournaments/${league.id}/mex/rounds/draft`, { deadline });
  await api(request, 'post', `/api/tournaments/${league.id}/mex/rounds/1/publish`);
  const mex = await api(request, 'post', '/api/tournaments/mexicano', {
    name: 'Sunday Mexicano',
    player_names: NAMES,
    court_names: COURTS,
    num_rounds: 5,
    total_points_per_match: 24,
  });
  await api(request, 'post', `/api/tournaments/${mex.id}/mex/next-round`, {});

  // A Hub profile for one side of the first group match, with the league linked to it too.
  const groups = (await api(request, 'get', `/api/tournaments/${gp.id}/gp/groups`))
    .matches as Record<string, Match[]>;
  const match = Object.values(groups).flat()[0]!;
  const secretsOf = async (id: string) =>
    (await api(request, 'get', `/api/tournaments/${id}/player-secrets`)).players as Record<
      string,
      Secret
    >;
  const gpSecrets = await secretsOf(gp.id);
  const me = gpSecrets[match.team1_ids[0]!]!;
  const profile = await api(request, 'post', '/api/player-profile', {
    participant_passphrase: me.passphrase,
    name: me.name,
    email: `guide-${lang}@example.com`,
  });
  const leagueSecret = Object.values(await secretsOf(league.id)).find((s) => s.name === me.name)!;
  await api(
    request,
    'post',
    '/api/player-profile/link',
    { entity_type: 'tournament', entity_id: league.id, passphrase: leagueSecret.passphrase },
    { Authorization: `Bearer ${profile.access_token}` },
  );
  const fresh = await api(request, 'post', '/api/tournaments/mexicano', {
    name: 'Monday Mexicano',
    player_names: NAMES,
    court_names: COURTS,
    num_rounds: 5,
    total_points_per_match: 24,
  });
  const newLeague = await api(request, 'post', '/api/tournaments/mexicano', {
    name: 'Spring League',
    player_names: NAMES,
    league: true,
    num_rounds: 0,
  });
  const cup = await api(request, 'post', '/api/tournaments/group-playoff', {
    name: 'Club Cup',
    player_names: NAMES,
    team_mode: true,
    num_groups: 2,
    top_per_group: 2,
    court_names: COURTS,
  });
  const cupMatches = (await api(request, 'get', `/api/tournaments/${cup.id}/gp/groups`))
    .matches as Record<string, Match[]>;
  for (const m of Object.values(cupMatches).flat())
    await api(request, 'post', `/api/tournaments/${cup.id}/gp/record-group`, {
      match_id: m.id,
      score1: 6,
      score2: 3,
    });
  const scored = await api(request, 'post', '/api/tournaments/mexicano', {
    name: 'Tuesday Mexicano',
    player_names: NAMES,
    court_names: COURTS,
    num_rounds: 5,
    total_points_per_match: 24,
  });
  await api(request, 'post', `/api/tournaments/${scored.id}/mex/next-round`, {});
  const round = await api(request, 'get', `/api/tournaments/${scored.id}/mex/matches`);
  for (const m of round.current_matches as Match[])
    await api(request, 'post', `/api/tournaments/${scored.id}/mex/record`, {
      match_id: m.id,
      score1: 14,
      score2: 10,
    });
  // Someone this player has met, to search for, and a league player to flag.
  const rival = gpSecrets[match.team2_ids[0]!]!.name;
  const flagged = Object.entries(await secretsOf(league.id)).find(
    ([, s]) => s.name !== me.name,
  )![0];
  return {
    me,
    rival,
    flagged,
    scored,
    lobby,
    alias,
    gp,
    league,
    mex,
    match,
    gpSecrets,
    profile,
    fresh,
    newLeague,
    cup,
  };
}

for (const lang of LANGS) {
  test(`guide screenshots: ${lang}`, async ({ browser, request }) => {
    const data = await seed(request, lang);
    // Texts of the app in this language, to find buttons by their English name.
    const words: Record<string, string> =
      lang === 'en'
        ? {}
        : (await import(`../src/locales/${lang}.json`, { with: { type: 'json' } })).default;
    const tx = (key: string, vars: Record<string, string | number> = {}) =>
      (words[key] ?? key).replace(/\{(\w+)\}/g, (_, v) => String(vars[v] ?? `{${v}}`));
    const button = (page: Page | Locator, key: string, vars = {}) =>
      page.getByRole('button', { name: tx(key, vars), exact: true }).first();
    const tab = (page: Page, key: string) => page.getByRole('tab', { name: tx(key) }).first();
    const failed: string[] = [];
    const step = async (name: string, run: () => Promise<void>) => {
      try {
        await run();
      } catch (e) {
        failed.push(`${name}: ${(e as Error).message.split('\n').slice(0, 3).join(' | ')}`);
      }
    };

    // ---- Players, on a phone ----------------------------------------------------------------
    const playerToken = data.profile.access_token;
    const phone = await context(browser, lang, true);
    const p = await phone.newPage();
    const snap = (name: string, target?: Locator) => shoot(browser, p, lang, name, target);
    const openHub = async () => {
      await p.goto('about:blank');
      const loaded = p.waitForResponse((r) => /player-profile\/space\?/.test(r.url()) && r.ok());
      await p.goto(`/player#token=${encodeURIComponent(playerToken)}`);
      await loaded;
    };

    await step('p-signup', async () => {
      await p.goto(`/register/${data.alias}`);
      const name = p.getByRole('textbox', { name: tx('Your name') }).first();
      await name.fill(NAMES[0]!);
      await snap('p-signup', name);
      const level = p.getByRole('combobox', { name: /Level/ });
      await level.click();
      await p.getByRole('option', { name: 'Advanced' }).click();
      await snap('p-question', button(p, 'Register'));
      await button(p, 'Register').click();
      await expect(p.getByTestId('entry-passphrase')).toBeVisible();
      await snap('p-passphrase', p.getByTestId('entry-passphrase'));
      await button(p, 'Save your player profile').click();
      await snap(
        'p-save-profile',
        p.getByRole('button', { name: tx('Save your player profile') }).last(),
      );
      await p
        .getByRole('textbox', { name: tx('Enter your email to create a player profile') })
        .fill(`new-${lang}@example.com`);
      await p
        .getByRole('button', { name: tx('Save your player profile') })
        .last()
        .click();
      const past = button(p, 'Played here before? Find your past participations');
      await past.click();
      await p
        .getByRole('textbox', { name: tx('Your name') })
        .last()
        .fill(data.rival);
      const mine = button(p, 'This is me');
      await expect(mine).toBeVisible();
      await snap('p-past', mine);
      await mine.click();
      const done = p.getByText(
        tx(
          "Requested — the organizer will confirm it's you. It will then appear in your Player Hub.",
        ),
      );
      await expect(done).toBeVisible();
      await snap('p-past-requested', done);
    });
    await step('p-returning', async () => {
      await p.evaluate(() => localStorage.removeItem('padel-player-profile'));
      const clean = await context(browser, lang, true);
      const c = await clean.newPage();
      await c.goto(`/register/${data.alias}`);
      const returning = button(c, 'Returning? Log in to autofill or edit');
      await shoot(browser, c, lang, 'p-returning', returning);
      await returning.click();
      await shoot(
        browser,
        c,
        lang,
        'p-returning-login',
        c.getByText(tx('I have my passphrase'), { exact: true }).first(),
      );
      // A registered player logs in on the sign-up page and can change or cancel the entry.
      const entry = await api(request, 'post', `/api/registrations/${data.lobby.id}/register`, {
        player_name: 'Ines',
        answers: { level: 'Beginner' },
      });
      await c.getByRole('textbox', { name: tx('Your passphrase') }).fill(entry.passphrase);
      await button(c, 'Log in').click();
      await shoot(browser, c, lang, 'p-withdraw', button(c, 'Withdraw'));
      await clean.close();
    });
    await step('p-login', async () => {
      const clean = await context(browser, lang, true);
      const c = await clean.newPage();
      await c.goto('/player');
      await shoot(browser, c, lang, 'p-login', button(c, 'Continue'));
      // An event passphrase of a player without a profile: the app lists the events it found.
      const newcomer = Object.values(data.gpSecrets).find((s) => s.name !== data.me.name)!;
      await c.locator('input[type="password"]').fill(newcomer.passphrase);
      await button(c, 'Continue').click();
      const email = c.getByRole('textbox', { name: tx('Email address') });
      await expect(email).toBeVisible();
      await shoot(browser, c, lang, 'p-first-login', email);
      await clean.close();
    });
    await step('p-hub', async () => {
      await openHub();
      await expect(p.getByText('Autumn Cup').first()).toBeVisible();
      await snap('p-hub', p.getByText('Autumn Cup').first());
      await p.goto('/player/matches');
      await snap('p-link', button(p, 'Link event'));
      await p.goto('/player/ratings');
      await expect(p.getByRole('heading').first()).toBeVisible();
      await p.waitForTimeout(800);
      // The player's own row in the leaderboard.
      await snap('p-ratings', p.locator('[data-self]').first());
      await p.goto('/player/me');
      const notifications = p.getByText(tx('Notifications')).first();
      await expect(notifications).toBeVisible();
      await snap('p-profile', notifications);
      await snap('p-delete', button(p, 'Delete my profile'));
    });
    await step('p-score', async () => {
      await p.goto(`/player/matches/tournament/${data.gp.id}`);
      await expect(button(p, 'Enter score')).toBeVisible();
      await snap('p-event', button(p, 'Enter score'));
      await button(p, 'Enter score').click();
      await expect(p.getByRole('dialog')).toBeVisible();
      await snap('p-score', button(p.getByRole('dialog'), 'Submit score'));
      await p.keyboard.press('Escape');
    });
    const playerAuth = async (id: string) => {
      const secret = data.gpSecrets[id]!;
      const auth = await api(request, 'post', `/api/tournaments/${data.gp.id}/player-auth`, {
        passphrase: secret.passphrase,
      });
      return { Authorization: `Bearer ${auth.access_token}` };
    };
    const url = `/api/tournaments/${data.gp.id}`;
    const score = { match_id: data.match.id, score1: 4, score2: 6 };
    /** This player sends a score and the other side proposes a different one. */
    const dispute = async () => {
      const mine = await playerAuth(data.match.team1_ids[0]!);
      const theirs = await playerAuth(data.match.team2_ids[0]!);
      // Refused when there is nothing to clear, which is fine here.
      await request.post(`${url}/matches/${data.match.id}/clear`, {
        headers: await adminHeaders(request),
      });
      await api(
        request,
        'post',
        `${url}/gp/record-group`,
        { ...score, score1: 6, score2: 4 },
        mine,
      );
      await api(request, 'post', `${url}/matches/${data.match.id}/correct`, score, theirs);
    };
    await step('p-confirm', async () => {
      const theirs = await playerAuth(data.match.team2_ids[0]!);
      // The other side sends a score, so this player has one to confirm or correct.
      await api(request, 'post', `${url}/gp/record-group`, score, theirs);
      await p.goto(`/player/matches/tournament/${data.gp.id}`);
      await p.reload();
      await expect(button(p, 'Confirm score')).toBeVisible();
      await snap('p-confirm', button(p, 'Confirm score'));
      await snap('p-correct', button(p, 'Correct score'));
      // The other way round: this player sends, the other side disagrees.
      await dispute();
      await p.reload();
      await expect(button(p, 'Escalate to the organizer')).toBeVisible();
      await snap('p-escalate', button(p, 'Escalate to the organizer'));
    });
    await step('p-announcement', async () => {
      await api(request, 'post', `/api/tournaments/${data.gp.id}/announcements`, {
        text: 'Court 2 is free. Come now.',
        notify: false,
      });
      await p.goto(`/player/matches/tournament/${data.gp.id}`);
      await p.reload();
      const post = p.getByText('Court 2 is free. Come now.').first();
      await expect(post).toBeVisible();
      await snap('p-announcement', post);
      await p.goto(`/tv/${data.gp.id}`);
      await expect(p.getByRole('heading', { name: 'Autumn Cup' })).toBeVisible();
      await snap('p-tv');
    });
    await step('p-league', async () => {
      await p.goto(`/player/matches/tournament/${data.league.id}`);
      const cant = button(p, "I can't play round {n}", { n: 1 });
      await expect(cant).toBeVisible();
      await snap('p-league', cant);
      await snap('p-league-deadline', p.getByTestId('league-round-window'));
      const contacts = p
        .locator('.tabler-icon-address-book')
        .first()
        .locator('xpath=ancestor::button[1]');
      await contacts.click();
      await snap('p-league-contacts', contacts);
      await p.reload();
      await expect(button(p, 'Enter score')).toBeVisible();
      await button(p, 'Enter score').click();
      await expect(p.getByRole('dialog')).toBeVisible();
      await snap('p-league-score', button(p.getByRole('dialog'), 'Submit score'));
      await p.keyboard.press('Escape');
      await expect(p.getByRole('dialog')).toHaveCount(0);
      await snap('p-league-standings', p.getByRole('table').first());
    });
    await step('dispute', dispute);
    await phone.close();

    // ---- Organizers, on a computer ----------------------------------------------------------
    const desk = await context(browser, lang, false);
    const o = await desk.newPage();
    await desk.route('**/api/tournaments/email-status', (route) =>
      route.fulfill({ json: { configured: true } }),
    );
    const shot = (name: string, target?: Locator) => shoot(browser, o, lang, name, target);

    await step('o-login', async () => {
      await o.goto('/admin');
      await o.locator('input[type="password"]').first().waitFor();
      await shot('o-login', button(o, 'Log in'));
    });
    // Log in through the API, so the step works in every language.
    const login = await api(request, 'post', '/api/auth/login', {
      username: 'admin',
      password: 'test-admin-2026',
    });
    await o.evaluate(
      ([token, user]) => {
        localStorage.setItem('padel-auth-token', token!);
        localStorage.setItem('padel-auth-username', user!);
      },
      [login.access_token, 'admin'],
    );
    const open = async (id: string, name: string) => {
      await o.goto(`/admin/t/${id}`);
      await expect(o.getByRole('heading', { name })).toBeVisible();
    };
    await step('o-lobby-new', async () => {
      await o.goto('/admin/new?type=lobby');
      await o.waitForTimeout(800);
      await shot('o-new-types', o.getByText(tx('Lobby'), { exact: true }).first());
      await shot('o-lobby-new', button(o, 'Create lobby'));
    });
    await step('o-lobby', async () => {
      await o.goto(`/admin/lobby/${data.lobby.id}`);
      await expect(o.getByText(NAMES[1]!).first()).toBeVisible();
      await shot('o-lobby-share', button(o, 'QR code'));
      await shot(
        'o-lobby',
        button(o, 'Convert to tournament')
          .or(o.getByRole('link', { name: tx('Convert to tournament') }))
          .first(),
      );
    });
    await step('o-create', async () => {
      await o.goto('/admin/new?type=mexicano');
      await o.waitForTimeout(800);
      await shot('o-format', o.getByText(tx('Mexicano + Play-offs'), { exact: true }).first());
      await o
        .locator('label', { hasText: new RegExp(`^${tx('Text')}$`) })
        .first()
        .click();
      const names = o.locator('textarea').first();
      await names.fill(NAMES.join('\n'));
      await shot('o-names', names);
      await shot('o-create', button(o, 'Create tournament'));
    });
    await step('o-league-create', async () => {
      await o.goto('/admin/new?type=league');
      await o.waitForTimeout(800);
      await shot('o-league-create', o.getByRole('radio', { name: tx('Dynamic League') }));
    });
    await step('o-players', async () => {
      await open(data.mex.id, 'Sunday Mexicano');
      await shot('o-matches', o.locator('button', { hasText: tx('Save') }).first());
      await shot('o-players-tab', tab(o, 'Players'));
      await tab(o, 'Players').click();
      await shot('o-players', button(o, 'Print all codes'));
      await shot(
        'o-code',
        o.locator('.tabler-icon-qrcode').first().locator('xpath=ancestor::button[1]'),
      );
    });
    await step('o-announce', async () => {
      await tab(o, 'Announcements').click();
      await o.locator('textarea').first().fill('Court 2 is free. Come now.');
      await shot('o-announce', button(o, 'Post'));
    });
    await step('o-alerts', async () => {
      await o.goto('/admin');
      await button(o, 'Account menu').click();
      await o.getByRole('menuitem', { name: tx('Alerts'), exact: true }).click();
      const device = o.getByRole('dialog').getByText(tx('Send alerts to this device'));
      await expect(device).toBeVisible();
      await shot('o-alerts', device);
      await o.keyboard.press('Escape');
    });
    await step('o-scoring', async () => {
      await open(data.mex.id, 'Sunday Mexicano');
      await shot('o-settings', button(o, 'Settings'));
      await button(o, 'Settings').click();
      const drawer = o.getByRole('dialog');
      await expect(drawer).toBeVisible();
      await drawer.getByRole('tab', { name: tx('Scoring') }).click();
      await shot(
        'o-scoring-on',
        drawer.getByText(tx('Players can submit scores'), { exact: true }),
      );
      await shot('o-scoring', drawer.getByRole('radiogroup', { name: tx('Confirmation') }));
      await o.keyboard.press('Escape');
    });
    await step('o-menu', async () => {
      await open(data.mex.id, 'Sunday Mexicano');
      await button(o, 'Workspace menu').click();
      await shot('o-menu', o.getByRole('menuitem', { name: tx('TV view') }));
      await shot('o-repeat', o.getByRole('menuitem', { name: tx('Repeat event') }));
      await shot('o-export', o.getByRole('menuitem', { name: tx('Export results') }));
      await o.keyboard.press('Escape');
    });
    await step('o-review', async () => {
      await open(data.gp.id, 'Autumn Cup');
      await o.getByRole('tab', { name: tx('Review') }).click();
      await shot('o-review', o.getByRole('tabpanel').getByRole('button').first());
    });
    await step('o-pairings', async () => {
      await open(data.fresh.id, 'Monday Mexicano');
      await shot('o-first-round', button(o, 'Start first round'));
      await button(o, 'Start first round').click();
      await expect(o.getByRole('dialog')).toBeVisible();
      await o.waitForTimeout(1500);
      await shot('o-pairings', button(o.getByRole('dialog'), 'Continue'));
      await o.keyboard.press('Escape');
    });
    await step('o-next-round', async () => {
      await open(data.scored.id, 'Tuesday Mexicano');
      await shot('o-next-round', button(o, 'Next round'));
    });
    await step('o-playoffs', async () => {
      await open(data.cup.id, 'Club Cup');
      await shot('o-playoffs', button(o, 'Start play-offs'));
      await button(o, 'Start play-offs').click();
      // Two steps: who plays, then the seeding order.
      await button(o.getByRole('dialog'), 'Next: seeding').click();
      await shot('o-seeding', button(o.getByRole('dialog'), 'Start play-offs'));
      await button(o.getByRole('dialog'), 'Start play-offs').click();
      await expect(o.getByRole('dialog')).toHaveCount(0);
      await expect(o.locator('button', { hasText: tx('Save') }).first()).toBeVisible();
      await shot('o-bracket', o.locator('button', { hasText: tx('Save') }).first());
    });
    await step('o-league-draft', async () => {
      await open(data.newLeague.id, 'Spring League');
      await shot('o-draft', button(o, 'Draft round {round}', { round: 1 }));
      await button(o, 'Draft round {round}', { round: 1 }).click();
      const sheet = o.getByRole('dialog');
      await expect(sheet.getByTestId('proposal').first()).toBeVisible();
      await sheet.getByLabel(tx('Deadline')).fill('2027-01-15T20:00');
      await shot('o-league-draft', button(sheet, 'Create draft round'));
      await button(sheet, 'Create draft round').click();
      await expect(sheet).toHaveCount(0);
      await shot('o-league-publish', button(o, 'Publish round {round}', { round: 1 }));
    });
    await step('o-league', async () => {
      await open(data.league.id, 'Winter League');
      await expect(o.getByTestId('league-round-panel')).toBeVisible();
      await shot('o-league-round', button(o, 'Close round {round}', { round: 1 }));
      await o
        .locator('button', { hasText: tx('Set score') })
        .first()
        .click();
      await expect(o.getByTestId('score-sheet')).toBeVisible();
      await shot('o-league-score', o.getByTestId('score-sheet').getByTestId('set-1-1'));
      await o.keyboard.press('Escape');
      await button(o, 'Close round {round}', { round: 1 }).click();
      const dialog = o.getByTestId('league-close-dialog');
      await expect(dialog).toBeVisible();
      await shot('o-league-close', button(dialog, 'Close round'));
      await o.keyboard.press('Escape');
      // A player who cannot play marks their match, and offers to pair it again.
      await api(request, 'post', `/api/tournaments/${data.league.id}/mex/rounds/1/flags`, {
        player_id: data.flagged,
        available: false,
      });
      await o.reload();
      const affected = o.getByTestId('league-affected');
      await expect(affected).toBeVisible();
      await shot('o-regenerate', button(affected, 'Regenerate'));
    });
    const tabIn = (name: string) =>
      o.getByRole('dialog').getByRole('tab', { name: tx(name), exact: true });
    const inDialog = (name: string) => button(o.getByRole('dialog'), name);
    await step('o-lobby-desc', async () => {
      await o.goto('/admin/new?type=lobby');
      await o.waitForTimeout(800);
      await o.getByRole('textbox', { name: tx('Event name') }).fill('Friday Padel');
      const description = o.getByRole('textbox', { name: tx('Description') });
      await description.fill('Friday, 19:00. Two courts. 8 EUR per player.');
      await shot('o-lobby-desc', description);
    });
    await step('o-lobby-settings', async () => {
      const openLobby = async () => {
        await o.goto(`/admin/lobby/${data.lobby.id}`);
        await expect(o.getByText(NAMES[1]!).first()).toBeVisible();
      };
      await openLobby();
      await shot('o-add-player', button(o, 'Add player'));
      await shot('o-lobby-settings', button(o, 'Settings'));
      await button(o, 'Settings').click();
      const drawer = o.getByRole('dialog');
      const message = drawer.getByRole('textbox', { name: tx('Message to registrants') });
      await message.fill('Bring water. We start on time.');
      await shot('o-lobby-message', message);
      const code = drawer.getByRole('textbox', { name: tx('Join code') });
      await code.fill('friday');
      await shot('o-lobby-joincode', code);
      await shot(
        'o-lobby-limit',
        drawer.getByRole('textbox', { name: new RegExp(`^${tx('Player limit')}`) }),
      );
      await shot(
        'o-lobby-partner',
        drawer.getByText(tx('Partner sign-up'), { exact: true }).first(),
      );
      await shot(
        'o-lobby-email-rule',
        // In the tab panel: a tab can have the same name.
        drawer
          .getByRole('tabpanel')
          .getByText(tx('Email address'), { exact: true })
          .first()
          .locator('..'),
      );
      await shot('o-lobby-listed', inDialog('Save settings'));
      await tabIn('Questions').click();
      await shot('o-question-add', inDialog('Add question'));
      await inDialog('Add question').click();
      const question = drawer.getByRole('textbox', { name: tx('Question') }).last();
      await question.fill('Shirt size');
      await shot('o-question-edit', question);
      await shot('o-question-save', inDialog('Save questions'));
      await openLobby();
      await button(o, 'Settings').click();
      await tabIn('Email').click();
      await shot(
        'o-lobby-mail',
        o.getByRole('dialog').getByRole('tabpanel').getByRole('button').last(),
      );
      await openLobby();
      await tab(o, 'Answers').click();
      await shot('o-answers', tab(o, 'Answers'));
      await o.getByRole('tab', { name: new RegExp(`^${tx('Claims')}`) }).click();
      await shot('o-claims', button(o, 'Approve'));
      await tab(o, 'Payments').click();
      await shot('o-payment-settings', button(o, 'Payment settings'));
      await button(o, 'Payment settings').click();
      await o
        .getByRole('textbox', { name: new RegExp(tx('Fee per player ({value1})').split(' (')[0]!) })
        .fill('8');
      await button(o, 'Save settings').click();
      await expect(button(o, 'Mark paid')).toBeVisible();
      await shot('o-mark-paid', button(o, 'Mark paid'));
      await button(o, 'More actions').click();
      await shot(
        'o-close-registration',
        o.getByRole('menuitem', { name: tx('Close registration') }),
      );
      const repeat = o.getByRole('menuitem', { name: tx('Repeat event') });
      await shot('o-lobby-repeat', repeat);
      await repeat.click();
      await shot('o-lobby-repeat-sheet', inDialog('Create lobby'));
      await o.keyboard.press('Escape');
    });
    await step('o-tournament-settings', async () => {
      await open(data.mex.id, 'Sunday Mexicano');
      await tab(o, 'Overview').click();
      await shot('o-comment', button(o, 'Add comment'));
      await button(o, 'Settings').click();
      await tabIn('General').click();
      await shot(
        'o-address',
        o.getByRole('dialog').getByRole('textbox', { name: tx('Public address') }),
      );
      await shot('o-coeditors', o.getByRole('dialog').getByPlaceholder(tx('Username')));
      await tabIn('TV screen').click();
      await shot('o-tv-settings', tabIn('TV screen'));
      await tabIn('Courts and pairing').click();
      await shot('o-courts', tabIn('Courts and pairing'));
      await tabIn('Notifications').click();
      const send = inDialog('Send message');
      await o.getByRole('dialog').locator('textarea').first().fill('Court 2 is free. Come now.');
      await shot('o-message', send);
    });
    await step('o-withdraw', async () => {
      await open(data.gp.id, 'Autumn Cup');
      await tab(o, 'Players').click();
      await o
        .getByRole('button', { name: new RegExp(`^${tx('Player options')}:`) })
        .first()
        .click();
      await shot('o-withdraw', o.getByRole('menuitem', { name: tx('Withdraw') }));
      await o.keyboard.press('Escape');
    });
    await step('o-add-late', async () => {
      await open(data.mex.id, 'Sunday Mexicano');
      await tab(o, 'Players').click();
      await shot('o-add-late', button(o, 'Add player'));
    });
    await desk.close();
    saveSpots(lang);

    expect(failed, failed.join('\n')).toEqual([]);
  });
}
