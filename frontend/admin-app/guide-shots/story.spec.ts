import { test, expect, type Locator } from '@playwright/test';
import { LANGS, NAMES, api, context, saveSpots, shoot, type Match } from './capture';

// The pictures of "Your first event" (stories.json): one real evening from sign-up to the final
// table, seen by the organizer on a computer and by Alex on a phone. Nothing is staged through other
// events, so the names, the pairs and the scores agree from the first picture to the last.
for (const lang of LANGS) {
  test(`first event story: ${lang}`, async ({ browser, request }) => {
    const words: Record<string, string> =
      lang === 'en'
        ? {}
        : (await import(`../src/locales/${lang}.json`, { with: { type: 'json' } })).default;
    const tx = (key: string, vars: Record<string, string | number> = {}) =>
      (words[key] ?? key).replace(/\{(\w+)\}/g, (_, v) => String(vars[v] ?? `{${v}}`));

    const desk = await context(browser, lang, false);
    const o = await desk.newPage();
    // The pop-up messages of the app would cover the buttons that a picture shows.
    await desk.addInitScript(() =>
      document.addEventListener('DOMContentLoaded', () => {
        const style = document.createElement('style');
        style.textContent = '.mantine-Notifications-root { display: none }';
        document.head.append(style);
      }),
    );
    const phone = await context(browser, lang, true);
    const p = await phone.newPage();
    const shotO = (name: string, target?: Locator) => shoot(browser, o, lang, name, target);
    const shotP = (name: string, target?: Locator) => shoot(browser, p, lang, name, target);
    const button = (scope: typeof o | Locator, key: string) =>
      scope.getByRole('button', { name: tx(key), exact: true }).first();

    // ---- Before the evening: a lobby, and Alex signs up ---------------------------------------
    const lobby = await api(request, 'post', '/api/registrations', {
      name: 'Friday Padel',
      description: 'Friday, 19:00 to 21:00. Two courts. 8 EUR per player.',
      auto_send_email: false,
    });
    const alias = `friday-story-${lang}`;
    await api(request, 'put', `/api/registrations/${lobby.id}/alias`, { alias });
    for (const player_name of NAMES.slice(1))
      await api(request, 'post', `/api/registrations/${lobby.id}/register`, { player_name });

    await p.goto(`/register/${alias}`);
    const name = p.getByRole('textbox', { name: tx('Your name') }).first();
    await name.fill(NAMES[0]!);
    await shotP('s-p-signup', button(p, 'Register'));
    await button(p, 'Register').click();
    const passphrase = p.getByTestId('entry-passphrase');
    await expect(passphrase).toBeVisible();
    await shotP('s-p-passphrase', passphrase);
    await button(p, 'Save your player profile').click();
    await p
      .getByRole('textbox', { name: tx('Enter your email to create a player profile') })
      .fill(`alex-${lang}@example.com`);
    const save = p.getByRole('button', { name: tx('Save your player profile') }).last();
    await shotP('s-p-profile', save);
    const saved = p.waitForResponse((r) => /\/api\/player-profile/.test(r.url()) && r.ok());
    await save.click();
    await saved;

    // ---- The organizer turns the lobby into a tournament --------------------------------------
    const login = await api(request, 'post', '/api/auth/login', {
      username: 'admin',
      password: 'test-admin-2026',
    });
    await desk.addInitScript(
      ([token, user]) => {
        localStorage.setItem('padel-auth-token', token!);
        localStorage.setItem('padel-auth-username', user!);
      },
      [login.access_token, 'admin'],
    );
    await o.goto(`/admin/lobby/${lobby.id}`);
    await expect(o.getByText(NAMES[7]!).first()).toBeVisible();
    await shotO('s-o-share', button(o, 'QR code'));
    await shotO(
      's-o-ready',
      button(o, 'Convert to tournament')
        .or(o.getByRole('link', { name: tx('Convert to tournament') }))
        .first(),
    );
    await o.goto(`/admin/new?from=${lobby.id}&type=mexicano`);
    const roster = o.getByTestId('convert-registrants');
    await expect(roster).toBeVisible();
    await shotO('s-o-roster', roster);
    const points = o.getByRole('textbox', { name: tx('Points per match') });
    await o.getByRole('textbox', { name: tx('Rounds'), exact: true }).fill('5');
    await points.fill('24');
    await shotO('s-o-rounds', points);
    const convert = o.getByRole('button', { name: tx('Convert to tournament') }).last();
    await convert.click();
    await expect(o).toHaveURL(/\/admin\/t\//);
    const tid = o.url().match(/\/admin\/t\/([^/?#]+)/)![1]!;

    await button(o, 'Settings').click();
    const drawer = o.getByRole('dialog');
    await drawer.getByRole('tab', { name: tx('Scoring') }).click();
    const confirmation = drawer.getByRole('radiogroup', { name: tx('Confirmation') });
    await confirmation.getByText(tx('Opponent confirms'), { exact: true }).click();
    await o.waitForTimeout(800);
    await shotO('s-o-confirm', confirmation);
    await o.keyboard.press('Escape');
    await o
      .getByRole('tab', { name: tx('Players') })
      .first()
      .click();
    await shotO('s-o-codes', button(o, 'Print all codes'));
    await o
      .getByRole('tab', { name: tx('Overview') })
      .first()
      .click();

    // ---- Alex waits: the event is in the Hub, with no match yet --------------------------------
    await p.goto('/player');
    await expect(p.getByText('Friday Padel').first()).toBeVisible();
    await shotP('s-p-hub', p.getByText('Friday Padel').first());

    // ---- Round 1 ------------------------------------------------------------------------------
    const mex = `/api/tournaments/${tid}/mex`;
    await shotO('s-o-first', button(o, 'Start first round'));
    await button(o, 'Start first round').click();
    const sheet = o.getByRole('dialog');
    await expect(sheet.getByTestId('proposal').first()).toBeVisible();
    await shotO('s-o-pairs', sheet.getByTestId('proposal').first());
    await button(sheet, 'Continue').click();
    await expect(sheet).toHaveCount(0);
    await expect(o.locator('button', { hasText: tx('Save') }).first()).toBeVisible();
    await shotO('s-o-round', button(o, 'Next round'));

    const secrets = (await api(request, 'get', `/api/tournaments/${tid}/player-secrets`))
      .players as Record<string, { name: string; passphrase: string }>;
    const alex = Object.keys(secrets).find((id) => secrets[id]!.name === NAMES[0])!;
    const matches = async () =>
      (await api(request, 'get', `${mex}/matches`)).current_matches as Match[];
    const mine = (list: Match[]) =>
      list.find((m) => [...m.team1_ids, ...m.team2_ids].includes(alex))!;
    /** Scores so that Alex's side gets `points` of 24. */
    const record = async (m: Match, points: number, headers?: Record<string, string>) => {
      const first = m.team1_ids.includes(alex) || !m.team2_ids.includes(alex);
      await api(
        request,
        'post',
        `${mex}/record`,
        {
          match_id: m.id,
          score1: first ? points : 24 - points,
          score2: first ? 24 - points : points,
        },
        headers,
      );
    };
    const as = async (id: string) => {
      const auth = await api(request, 'post', `/api/tournaments/${tid}/player-auth`, {
        passphrase: secrets[id]!.passphrase,
      });
      return { Authorization: `Bearer ${auth.access_token}` };
    };

    const alexRow = () =>
      p.getByRole('table').first().getByRole('row').filter({ hasText: NAMES[0]! });
    const event = `/player/matches/tournament/${tid}`;
    await p.goto(event);
    await expect(button(p, 'Enter score')).toBeVisible();
    await shotP('s-p-match', p.getByTestId('event-up-next'));
    await button(p, 'Enter score').click();
    const entry = p.getByRole('dialog');
    await expect(entry).toBeVisible();
    await entry.getByRole('textbox').first().fill('14');
    await p.waitForTimeout(500);
    await shotP('s-p-score', button(entry, 'Submit score'));
    await p.keyboard.press('Escape');

    // Alex sends 14-10; the organizer sees it wait; the other side accepts it.
    const first = mine(await matches());
    const rival = first.team1_ids.includes(alex) ? first.team2_ids[0]! : first.team1_ids[0]!;
    await record(first, 14, await as(alex));
    await p.reload();
    await expect(p.getByTestId('event-up-next')).toBeVisible();
    await shotP('s-p-waiting', p.getByTestId('event-up-next'));
    await o.reload();
    await expect(o.getByRole('tab', { name: tx('Review') })).toBeVisible();
    await shotO('s-o-waiting', o.getByRole('tab', { name: tx('Review') }));
    await api(
      request,
      'post',
      `/api/tournaments/${tid}/matches/${first.id}/accept`,
      {},
      await as(rival),
    );
    for (const m of await matches()) if (m.id !== first.id) await record(m, 16);

    // ---- Round 2: the pairs come from the table -------------------------------------------------
    await o.reload();
    await expect(button(o, 'Next round')).toBeEnabled();
    await shotO('s-o-next', button(o, 'Next round'));
    await button(o, 'Next round').click();
    await expect(sheet.getByTestId('proposal').first()).toBeVisible();
    await shotO('s-o-next-pairs', sheet.getByTestId('proposal').first());
    await button(sheet, 'Continue').click();
    await expect(sheet).toHaveCount(0);

    const second = mine(await matches());
    const other = second.team1_ids.includes(alex) ? second.team2_ids[0]! : second.team1_ids[0]!;
    await record(second, 9, await as(other));
    await p.goto(event);
    await p.reload();
    await expect(button(p, 'Confirm score')).toBeVisible();
    await shotP('s-p-confirm', button(p, 'Confirm score'));
    await api(
      request,
      'post',
      `/api/tournaments/${tid}/matches/${second.id}/accept`,
      {},
      await as(alex),
    );
    for (const m of await matches()) if (m.id !== second.id) await record(m, 11);
    await p.reload();
    await expect(p.getByRole('table').first()).toBeVisible();
    await shotP('s-p-table', alexRow());
    await o.goto(`/tv/${tid}`);
    await expect(o.getByRole('heading', { name: 'Friday Padel' })).toBeVisible();
    await shotO('s-o-tv');

    // ---- The last rounds and the finish -------------------------------------------------------
    for (const points of [15, 13, 17]) {
      await api(request, 'post', `${mex}/next-round`, {});
      for (const m of await matches()) await record(m, points);
    }
    await o.goto(`/admin/t/${tid}`);
    await expect(button(o, 'End rounds')).toBeVisible();
    await shotO('s-o-end', button(o, 'End rounds'));
    await button(o, 'End rounds').click();
    await expect(button(o, 'Start play-offs')).toBeVisible();
    await button(o, 'Workspace menu').click();
    const finish = o.getByRole('menuitem', { name: tx('Finish tournament') });
    await expect(finish).toBeVisible();
    await shotO('s-o-finish', finish);
    await o.keyboard.press('Escape');
    await api(request, 'post', `${mex}/finish`, {});
    await o.reload();
    await button(o, 'Workspace menu').click();
    await shotO('s-o-export', o.getByRole('menuitem', { name: tx('Export results') }));
    await p.goto(event);
    await p.reload();
    await expect(p.getByRole('table').first()).toBeVisible();
    await shotP('s-p-final', alexRow());
    await p.goto('/player/ratings');
    await p.waitForTimeout(1200);
    await shotP('s-p-rating');

    saveSpots(lang);
    await desk.close();
    await phone.close();
  });
}
