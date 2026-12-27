import { test, expect, type Locator } from '@playwright/test';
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

// The pictures of the Pozo task and the Pozo story: one event from the create form to the final
// places. Runs after the other specs (its name sorts last), so its event is in none of their
// pictures. `playwright test -c playwright.guide.config.ts z-pozo` retakes only these.
for (const lang of LANGS) {
  test(`pozo pictures: ${lang}`, async ({ browser, request }) => {
    const words: Record<string, string> =
      lang === 'en'
        ? {}
        : (await import(`../src/locales/${lang}.json`, { with: { type: 'json' } })).default;
    const tx = (key: string) => words[key] ?? key;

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
    const login = await api(request, 'post', '/api/auth/login', {
      username: 'admin',
      password: 'test-admin-2026',
    });
    await desk.addInitScript(
      ([token, user]) => {
        localStorage.setItem('padel-auth-token', token!);
        localStorage.setItem('padel-auth-username', user!);
        // The first-steps card would push the courts off the picture, and its progress depends on
        // what the run did before: the languages would differ.
        localStorage.setItem(`amistoso-first-steps:organizer:${user}`, '1');
      },
      [login.access_token, 'admin'],
    );
    const phone = await context(browser, lang, true);
    const p = await phone.newPage();
    const shotO = (name: string, target: Locator) => shoot(browser, o, lang, name, target);
    const shotP = (name: string, target: Locator) => shoot(browser, p, lang, name, target);
    const button = (scope: typeof o | Locator, key: string) =>
      scope.getByRole('button', { name: tx(key), exact: true }).first();

    await o.goto('/admin/new?type=pozo');
    const tile = o.getByRole('radio', { name: tx('Pozo (ladder)') });
    await expect(tile).toBeVisible();
    await o.waitForTimeout(800);
    await shotO('o-pozo-create', tile);

    const { id } = await api(request, 'post', '/api/tournaments/pozo', {
      name: 'Friday Pozo',
      player_names: NAMES,
      court_names: COURTS,
      num_rounds: 3,
      round_timer_minutes: 15,
    });
    const pozo = `/api/tournaments/${id}/pozo`;
    const matches = async () =>
      (await api(request, 'get', `${pozo}/matches`)).current_matches as Match[];
    const scoreOpen = async () => {
      for (const m of (await matches()) as (Match & { status: string })[])
        if (m.status !== 'completed')
          await api(request, 'post', `${pozo}/record`, { match_id: m.id, score1: 4, score2: 2 });
    };
    const draw = (expected_round: number) =>
      api(request, 'post', `${pozo}/next-round`, { expected_round });

    await o.goto(`/admin/t/${id}`);
    await expect(button(o, 'Start first round')).toBeVisible();
    await shotO('o-pozo-first', button(o, 'Start first round'));
    await draw(0);
    await o.reload();
    const timer = o.getByTestId('round-timer');
    await expect(timer).toBeVisible();
    await shotO('o-pozo-timer', button(timer, 'Start'));
    await button(timer, 'Start').click();
    await expect(timer).toHaveAttribute('data-state', 'running');

    await o.goto(`/tv/${id}`);
    await expect(o.getByTestId('tv-round-timer')).toBeVisible();
    await shotO('o-pozo-tv', o.getByTestId('tv-round-timer'));

    // Somebody of the bottom court who wins: their card in round 2 says "up" and a new partner.
    const mover = (await matches()).at(-1)!.team1_ids[0]!;
    const secrets = (await api(request, 'get', `/api/tournaments/${id}/player-secrets`))
      .players as Record<string, Secret>;
    const me = secrets[mover]!;
    const profile = await api(request, 'post', '/api/player-profile', {
      participant_passphrase: me.passphrase,
      name: me.name,
      email: `guide-pozo-${lang}@example.com`,
    });

    await scoreOpen();
    await o.goto(`/admin/t/${id}`);
    await expect(button(o, 'Next round')).toBeEnabled();
    await shotO('o-pozo-next', button(o, 'Next round'));
    await draw(1);

    await p.goto(`/player#token=${encodeURIComponent(profile.access_token)}`);
    await expect(p.getByText('Friday Pozo').first()).toBeVisible();
    await p.goto(`/player/matches/tournament/${id}`);
    const now = p.getByTestId('pozo-now');
    await expect(button(now, 'Enter score')).toBeEnabled({ timeout: 20_000 });
    await shotP('p-pozo-card', now.getByTestId('pozo-headline'));
    await button(now, 'Enter score').click();
    const sheet = p.getByRole('dialog');
    await sheet.getByRole('textbox').first().fill('4');
    await sheet.getByRole('textbox').nth(1).fill('2');
    await p.waitForTimeout(500);
    await shotP('p-pozo-score', button(sheet, 'Submit score'));
    await p.keyboard.press('Escape');

    await scoreOpen();
    await draw(2);
    await scoreOpen();
    await o.reload();
    await expect(button(o, 'End rounds')).toBeVisible();
    await shotO('o-pozo-end', button(o, 'End rounds'));
    await button(o, 'End rounds').click();
    const end = o.getByRole('dialog');
    await expect(button(end, 'Start final')).toBeVisible();
    await shotO('o-pozo-final', button(end, 'Start final'));
    await button(end, 'Start final').click();
    await expect(end).toHaveCount(0);

    const [final] = (await api(request, 'get', `${pozo}/playoffs`)).matches as Match[];
    await api(request, 'post', `${pozo}/record-playoff-tennis`, {
      match_id: final!.id,
      sets: [
        [6, 3],
        [6, 4],
      ],
    });
    await p.goto(`/player/matches/tournament/${id}`);
    await p.reload();
    const places = p.getByTestId('final-places');
    await expect(places).toBeVisible();
    await shotP('p-pozo-final', places.getByTestId('final-place').first());

    saveSpots(lang);
    await desk.close();
    await phone.close();
  });
}
