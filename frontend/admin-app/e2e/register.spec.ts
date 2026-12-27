import { test, expect, type APIRequestContext } from '@playwright/test';
import { adminHeaders, chooseLanguage, expectFooter } from './helpers';

const stamp = () => `${Date.now()}${Math.floor(Math.random() * 1000)}`;

async function lobby(request: APIRequestContext, extra: Record<string, unknown> = {}) {
  const headers = await adminHeaders(request);
  const name = `Sign-up ${stamp()}`;
  const created = await request.post('/api/registrations', {
    headers,
    data: {
      name,
      auto_send_email: false,
      description: '**Welcome** to the cup.',
      questions: [
        {
          key: 'level',
          label: 'Level',
          required: true,
          type: 'choice',
          choices: ['Beginner', 'Advanced'],
        },
        {
          key: 'notes',
          label: 'Anything we should know',
          required: false,
          type: 'text',
          choices: [],
        },
      ],
      ...extra,
    },
  });
  expect(created.ok()).toBeTruthy();
  const id = (await created.json()).id as string;
  const alias = `join-${stamp()}`;
  expect(
    (await request.put(`/api/registrations/${id}/alias`, { headers, data: { alias } })).ok(),
  ).toBeTruthy();
  return { id, alias, name, headers };
}

async function signUp(page: import('@playwright/test').Page, who: string, level = 'Advanced') {
  await page.getByRole('textbox', { name: /^Your name/ }).fill(who);
  await page.getByRole('combobox', { name: /^Level/ }).click();
  await page.getByRole('option', { name: level }).click();
  await page.getByRole('button', { name: 'Register', exact: true }).click();
}

test('a full sign-up: form, passphrase, edit the answers, withdraw, and come back with the passphrase', async ({
  page,
  request,
}) => {
  const { alias, name, id, headers } = await lobby(request, { join_code: 'open-sesame' });
  await page.goto(`/register/${alias}`);
  await expect(page.getByRole('heading', { level: 1, name })).toBeVisible();
  await expect(page.getByText('Welcome', { exact: true })).toHaveJSProperty('tagName', 'STRONG');
  await expectFooter(page);
  // The join code and the required question are enforced before anything is sent.
  await page.getByRole('textbox', { name: /^Your name/ }).fill('Lola Test');
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  await expect(page.getByTestId('register-error')).toContainText('Join code is required');
  await page.getByLabel(/^Join code/).fill('wrong-code');
  await signUp(page, 'Lola Test');
  await expect(page.getByTestId('register-error')).toBeVisible();
  await page.getByLabel(/^Join code/).fill('open-sesame');
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  await expect(page.getByRole('heading', { name: "You're registered, Lola Test!" })).toBeVisible();
  const passphrase = (await page.getByTestId('entry-passphrase').textContent())!.trim();
  expect(passphrase.split('-').length).toBeGreaterThanOrEqual(3);
  const stored = await (await request.get(`/api/registrations/${id}`, { headers })).json();
  expect(stored.registrants[0]).toMatchObject({
    player_name: 'Lola Test',
    answers: { level: 'Advanced' },
  });
  // The QR code of the entry link.
  await page.getByRole('button', { name: 'QR code' }).click();
  await expect(page.getByTestId('qr-image')).toBeVisible();
  await page.keyboard.press('Escape');
  // Edit the answers.
  await page.getByRole('button', { name: 'Edit answers' }).click();
  await page.getByLabel(/^Anything we should know/).fill('Left-handed');
  await page.getByRole('button', { name: 'Save answers' }).click();
  await expect
    .poll(async () => {
      const lobbyNow = await (await request.get(`/api/registrations/${id}`, { headers })).json();
      return lobbyNow.registrants[0].answers.notes;
    })
    .toBe('Left-handed');
  // Withdraw (with a confirmation), then come back with the passphrase.
  await page.getByRole('button', { name: 'Withdraw', exact: true }).click();
  await page.getByRole('button', { name: 'Keep my spot' }).click();
  await expect(page.getByRole('button', { name: 'Yes, withdraw' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Withdraw', exact: true }).click();
  await page.getByRole('button', { name: 'Yes, withdraw' }).click();
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toBeVisible();
  const emptied = await (await request.get(`/api/registrations/${id}`, { headers })).json();
  expect(emptied.registrants).toHaveLength(0);
  await page.getByLabel(/^Join code/).fill('open-sesame');
  await signUp(page, 'Lola Test');
  await expect(page.getByRole('heading', { name: "You're registered, Lola Test!" })).toBeVisible();
  const again = (await page.getByTestId('entry-passphrase').textContent())!.trim();
  await page.evaluate(() => localStorage.clear());
  await page.goto(`/register/${alias}`);
  await page.getByRole('button', { name: /Returning\? Log in to autofill or edit/ }).click();
  await page.getByLabel(/^Your passphrase/).fill('wrong-wrong-wrong');
  await page.getByRole('button', { name: 'Log in', exact: true }).click();
  await expect(page.getByText('Passphrase not found')).toBeVisible();
  await page.getByLabel(/^Your passphrase/).fill(again);
  await page.getByRole('button', { name: 'Log in', exact: true }).click();
  await expect(page.getByRole('heading', { name: "You're registered, Lola Test!" })).toBeVisible();
});

test('a taken name points to recovery, and the recovery options answer', async ({
  page,
  request,
}) => {
  const { alias, id, headers } = await lobby(request);
  expect(
    (
      await request.post(`/api/registrations/${id}/registrant`, {
        headers,
        data: { player_name: 'Ana Taken', email: '', answers: { level: 'Beginner' } },
      })
    ).ok(),
  ).toBeTruthy();
  await page.goto(`/register/${alias}`);
  await signUp(page, 'Ana Taken');
  await expect(page.getByTestId('register-error')).toContainText('already registered');
  await expect(page.getByTestId('register-error')).toContainText('add an initial or surname');
  // The recovery section opened by itself.
  await page.getByRole('tab', { name: 'Find me by email' }).click();
  await page
    .getByLabel(/^Email/)
    .first()
    .fill('someone@example.com');
  await page.getByRole('button', { name: 'Email me a login link' }).click();
  await expect(page.getByText(/we've sent a login link/)).toBeVisible();
  await page.getByRole('tab', { name: /find me by name/ }).click();
  await page.getByLabel('Your name').first().fill('Zzyzx Nobody');
  await page.getByRole('button', { name: 'Search', exact: true }).click();
  await expect(page.getByText('No matching past registrations found')).toBeVisible();
});

test('a closed registration says so, and an unknown one leads to the not-found page', async ({
  page,
  request,
}) => {
  const { alias, id, headers } = await lobby(request);
  expect(
    (await request.patch(`/api/registrations/${id}`, { headers, data: { open: false } })).ok(),
  ).toBeTruthy();
  await page.goto(`/register/${alias}`);
  await expect(page.getByText('Registration is closed.')).toBeVisible();
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toHaveCount(0);
  await page.goto('/register/not-a-lobby-xyz');
  await expect(page).toHaveURL(/\/404\?/);
  await expect(page.getByTestId('not-found-reason')).toContainText('Registration data not found');
});

test('the entry fee and payment report', async ({ page, request }) => {
  const { alias, id, headers } = await lobby(request);
  const fee = await request.patch(`/api/registrations/${id}/payment-settings`, {
    headers,
    data: {
      fee_cents: 1500,
      currency: 'EUR',
      instructions: 'Pay before the first match',
      methods: [{ kind: 'iban', label: null, value: 'ES00 1234' }],
      show_methods: 'always',
    },
  });
  expect(fee.ok()).toBeTruthy();
  await page.goto(`/register/${alias}`);
  await expect(page.getByTestId('fee-notice')).toContainText('15');
  await signUp(page, 'Pay Player');
  const panel = page.getByTestId('payment-panel');
  await expect(panel).toContainText('Pay before the first match');
  await panel.getByPlaceholder('Reference or note').fill('bank ref 77');
  await panel.getByRole('button', { name: "I've paid" }).click();
  await expect(panel.getByText('Reported. Waiting for the organizer to confirm.')).toBeVisible();
});

test('the sign-up page works in Spanish and on a phone', async ({ page, request }) => {
  const { alias } = await lobby(request);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/register/${alias}`);
  await chooseLanguage(page, 'Español');
  await expect(page.getByRole('button', { name: 'Registrarse', exact: true })).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
});

test('the success screen offers a player profile only when no Hub link is e-mailed', async ({
  page,
  request,
}) => {
  // Auto-send on and an email given: the confirmation carries the Hub link, so no second form.
  const sent = await lobby(request, { auto_send_email: true });
  await page.goto(`/register/${sent.alias}`);
  await page
    .getByRole('textbox', { name: 'Email (optional)' })
    .fill(`mailed-${stamp()}@example.com`);
  await signUp(page, 'Mailed Mia');
  await expect(page.getByRole('heading', { name: "You're registered, Mailed Mia!" })).toBeVisible();
  await expect(
    page.getByText('We sent you a link to your player profile.', { exact: false }),
  ).toBeVisible();
  await expect(page.getByRole('button', { name: 'Save your player profile' })).toHaveCount(0);

  // Auto-send off: nothing is e-mailed, so the form stays.
  const quiet = await lobby(request);
  await page.goto(`/register/${quiet.alias}`);
  await page
    .getByRole('textbox', { name: 'Email (optional)' })
    .fill(`quiet-${stamp()}@example.com`);
  await signUp(page, 'Quiet Quinn');
  await expect(
    page.getByRole('heading', { name: "You're registered, Quiet Quinn!" }),
  ).toBeVisible();
  await expect(
    page.getByRole('button', { name: 'Save your player profile' }).first(),
  ).toBeVisible();
});

test('a new entry shows what happens next, on a phone too', async ({ page, request }) => {
  const { alias, id, headers } = await lobby(request);
  expect(
    (
      await request.patch(`/api/registrations/${id}/payment-settings`, {
        headers,
        data: {
          fee_cents: 1500,
          currency: 'EUR',
          methods: [{ kind: 'iban', label: null, value: 'ES00 1234' }],
          show_methods: 'always',
        },
      })
    ).ok(),
  ).toBeTruthy();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/register/${alias}`);
  await signUp(page, 'Nora New');
  const steps = page.getByRole('region', { name: 'What happens next' });
  await expect(steps.getByRole('listitem')).toHaveText([
    /Done.*You are signed up/,
    /To do.*Pay the entry fee/,
    /To do.*Save your profile/,
    /The link to your matches appears/,
  ]);
  // One action, on the first open step.
  await expect(steps.getByRole('button')).toHaveText(/^Pay /);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  await expectFooter(page);
  // Once the payment is reported, the fee step goes and the profile is next.
  const panel = page.getByTestId('payment-panel');
  await panel.getByRole('button', { name: "I've paid" }).click();
  await expect(steps.getByText('Pay the entry fee')).toHaveCount(0);
  await expect(steps.getByRole('button')).toHaveText('Set up profile');
});

const phoneFits = (page: import('@playwright/test').Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
const savedToken = (page: import('@playwright/test').Page, id: string) =>
  page.evaluate((key) => localStorage.getItem(key), `reg_token_${id}`);
const passphraseOf = async (page: import('@playwright/test').Page) =>
  (await page.getByTestId('entry-passphrase').textContent())!.trim();
const registered = (page: import('@playwright/test').Page, who: string) =>
  page.getByRole('heading', { name: `You're registered, ${who}!` });
const close = async (
  request: APIRequestContext,
  { id, headers }: { id: string; headers: Record<string, string> },
) =>
  expect(
    (await request.patch(`/api/registrations/${id}`, { headers, data: { open: false } })).ok(),
  ).toBeTruthy();

/** An entry in the lobby with a Player Hub profile made from it, so the two are linked. */
async function linkedPlayer(request: APIRequestContext, id: string, who: string) {
  const entry = await (
    await request.post(`/api/registrations/${id}/register`, {
      data: { player_name: who, answers: { level: 'Beginner' } },
    })
  ).json();
  const created = await request.post('/api/player-profile', {
    data: {
      participant_passphrase: entry.passphrase,
      name: who,
      email: `linked-${stamp()}@example.com`,
    },
  });
  expect(created.ok()).toBeTruthy();
  const session = await created.json();
  return {
    passphrase: entry.passphrase as string,
    token: session.access_token as string,
    profile: session.profile as { email: string },
  };
}

test('a reload keeps the entry, and a closed registration still shows it to its player only', async ({
  page,
  request,
  browser,
}) => {
  const made = await lobby(request);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/register/${made.alias}`);
  await signUp(page, 'Rita Reload');
  await expect(registered(page, 'Rita Reload')).toBeVisible();
  const passphrase = await passphraseOf(page);
  await page.reload();
  await expect(registered(page, 'Rita Reload')).toBeVisible();
  await expect(page.getByTestId('entry-passphrase')).toHaveText(passphrase);
  await expect(page.getByText('Sign-ups are closed.')).toHaveCount(0);

  await close(request, made);
  await page.reload();
  await expect(registered(page, 'Rita Reload')).toBeVisible();
  await expect(page.getByTestId('entry-passphrase')).toHaveText(passphrase);
  await expect(page.getByText('Sign-ups are closed.')).toBeVisible();
  for (const name of ['Edit answers', 'Withdraw', 'Sign up another player'])
    await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0);
  expect(await phoneFits(page)).toBeTruthy();
  await expectFooter(page);

  const stranger = await browser.newPage();
  await stranger.goto(new URL(`/register/${made.alias}`, page.url()).href);
  await expect(stranger.getByText('Registration is closed.')).toBeVisible();
  await expect(stranger.getByTestId('entry-view')).toHaveCount(0);
  await stranger.close();
});

test('a linked Hub player sees their entry on a closed registration', async ({ page, request }) => {
  const made = await lobby(request);
  const player = await linkedPlayer(request, made.id, 'Hugo Hub');
  await close(request, made);
  await page.goto(`/register/${made.alias}#hub_token=${player.token}`);
  await expect(registered(page, 'Hugo Hub')).toBeVisible();
  await expect(page.getByTestId('entry-passphrase')).toHaveText(player.passphrase);
  await expect(page.getByText('Sign-ups are closed.')).toBeVisible();
});

test('"Sign up another player" gives an empty form and keeps the first entry on the server', async ({
  page,
  request,
}) => {
  const made = await lobby(request);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/register/${made.alias}`);
  await signUp(page, 'First Fran');
  await expect(registered(page, 'First Fran')).toBeVisible();
  expect(await phoneFits(page)).toBeTruthy();
  const passphrase = await page.getByTestId('entry-passphrase').innerText();
  await page.getByRole('button', { name: 'Sign up another player' }).click();
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toHaveValue('');
  await page.getByRole('button', { name: 'Back to my sign-up' }).click();
  await expect(registered(page, 'First Fran')).toBeVisible();
  await expect(page.getByTestId('entry-passphrase')).toHaveText(passphrase);
  await page.getByRole('button', { name: 'Sign up another player' }).click();
  await signUp(page, 'Second Sam');
  await expect(registered(page, 'Second Sam')).toBeVisible();
  const stored = await (
    await request.get(`/api/registrations/${made.id}`, { headers: made.headers })
  ).json();
  expect(stored.registrants.map((r: { player_name: string }) => r.player_name)).toEqual([
    'First Fran',
    'Second Sam',
  ]);
  // The browser remembers the latest entry.
  await page.reload();
  await expect(registered(page, 'Second Sam')).toBeVisible();
});

test('a signed-in Hub profile does not prefill or link the other player', async ({
  page,
  request,
}) => {
  const made = await lobby(request);
  const player = await linkedPlayer(request, made.id, 'Olga Owner');
  await page.goto(`/register/${made.alias}#hub_token=${player.token}`);
  await expect(registered(page, 'Olga Owner')).toBeVisible();
  await page.getByRole('button', { name: 'Sign up another player' }).click();
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toHaveValue('');
  await expect(page.getByRole('textbox', { name: 'Email (optional)' })).toHaveValue('');
  await expect(page.getByText('Pre-filled from your player profile')).toHaveCount(0);
  await expect(page.getByTestId('identity-strip')).toHaveCount(0);
  // A taken name: the "Returning?" section is not here, so the message does not point at it.
  await signUp(page, 'Olga Owner');
  await expect(page.getByTestId('register-error')).toHaveText(
    'This name is already registered. Add an initial or surname.',
  );
  const sent = page.waitForRequest((r) => r.url().endsWith('/register'));
  await page.getByRole('textbox', { name: /^Your name/ }).fill('Friend Fred');
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  expect((await sent).postDataJSON()).not.toHaveProperty('profile_passphrase');
  await expect(registered(page, 'Friend Fred')).toBeVisible();
  await expect(page.getByTestId('entry-passphrase')).not.toHaveText(player.passphrase);
  await expect(page.getByText('linked to this entry')).toHaveCount(0);
  // Signed in, a reload shows the profile's own entry.
  await page.reload();
  await expect(registered(page, 'Olga Owner')).toBeVisible();
});

test('a taken name names the login section for an anonymous visitor', async ({ page, request }) => {
  const made = await lobby(request);
  await linkedPlayer(request, made.id, 'Tina Taken');
  await page.goto(`/register/${made.alias}`);
  await signUp(page, 'Tina Taken');
  await expect(page.getByTestId('register-error')).toHaveText(
    'This name is already registered. If it\'s you, use "Returning? Log in to autofill or edit" above. If not, add an initial or surname.',
  );
});

test('the saved entry is dropped after a withdrawal or a refusal, and kept on a server error', async ({
  page,
  request,
}) => {
  const made = await lobby(request);
  await page.goto(`/register/${made.alias}`);
  await signUp(page, 'Wendy Withdraw');
  await expect(registered(page, 'Wendy Withdraw')).toBeVisible();
  await page.getByRole('button', { name: 'Withdraw', exact: true }).click();
  await page.getByRole('button', { name: 'Yes, withdraw' }).click();
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toBeVisible();
  expect(await savedToken(page, made.id)).toBeNull();
  await page.reload();
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toBeVisible();
  await expect(page.getByTestId('entry-view')).toHaveCount(0);

  const login = '**/player-login';
  await signUp(page, 'Wendy Withdraw');
  await expect(registered(page, 'Wendy Withdraw')).toBeVisible();
  for (const status of [429, 503]) {
    await page.route(login, (route) => route.fulfill({ status, json: { detail: 'Later' } }));
    await page.reload();
    await expect(page.getByRole('textbox', { name: /^Your name/ })).toBeVisible();
    expect(await savedToken(page, made.id)).not.toBeNull();
    await page.unroute(login);
  }
  // The older bare-token form is still read.
  await page.evaluate((key) => localStorage.setItem(key, 'no-such-token'), `reg_token_${made.id}`);
  await page.reload();
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toBeVisible();
  await expect.poll(() => savedToken(page, made.id)).toBeNull();
});

/** The stored sign-up memory of one lobby: the latest entry's token and the earlier ones. */
const remembered = async (page: import('@playwright/test').Page, id: string) => {
  const value = JSON.parse((await savedToken(page, id)) ?? 'null') as {
    token: string;
    name?: string;
    earlier?: { token: string; name?: string }[];
  } | null;
  return value ? [value, ...(value.earlier ?? [])] : [];
};

test('a Hub player on a phone with a friend’s sign-up can sign up as themselves', async ({
  page,
  request,
}) => {
  const made = await lobby(request);
  const elsewhere = await lobby(request);
  const who = `Ana ${stamp()}`;
  const ana = await linkedPlayer(request, elsewhere.id, who);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/register/${made.alias}`);
  await signUp(page, 'Friend Felix');
  await expect(registered(page, 'Friend Felix')).toBeVisible();
  const signUpAs = page.getByRole('button', { name: `Sign up as ${who}` });
  await expect(signUpAs).toHaveCount(0);
  const [friend] = await remembered(page, made.id);

  // Ana signs in to her Hub: the friend's entry is still shown, now with a way to sign up herself.
  await page.goto('/events');
  await page.goto(`/register/${made.alias}#hub_token=${ana.token}`);
  await expect(registered(page, 'Friend Felix')).toBeVisible();
  await expect(signUpAs).toBeVisible();
  await expect(page.getByRole('button', { name: 'Sign up another player' })).toBeVisible();
  expect(await phoneFits(page)).toBeTruthy();
  // The same on the friend's own entry link, where the profile is not looked up first.
  await page.goto(`/register/${made.alias}?token=${friend!.token}`);
  await expect(registered(page, 'Friend Felix')).toBeVisible();
  await expect(signUpAs).toBeVisible();

  await signUpAs.click();
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toHaveValue(who);
  await expect(page.getByRole('textbox', { name: 'Email (optional)' })).toHaveValue(
    ana.profile.email,
  );
  const sent = page.waitForRequest((r) => r.url().endsWith('/register'));
  await page.getByRole('combobox', { name: /^Level/ }).click();
  await page.getByRole('option', { name: 'Advanced' }).click();
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  expect((await sent).postDataJSON()).toHaveProperty('profile_passphrase');
  await expect(registered(page, who)).toBeVisible();
  await expect(page.getByText('linked to this entry')).toBeVisible();
  await expect(signUpAs).toHaveCount(0);
  // Registered now: the friend's entry link no longer offers it either.
  const looked = page.waitForResponse((r) => r.url().endsWith('/my-entry'));
  await page.goto(`/register/${made.alias}?token=${friend!.token}`);
  expect((await looked).ok()).toBeTruthy();
  await expect(registered(page, 'Friend Felix')).toBeVisible();
  await expect(signUpAs).toHaveCount(0);

  const space = await (
    await request.get('/api/player-profile/space', {
      headers: { Authorization: `Bearer ${ana.token}` },
    })
  ).json();
  expect(space.entries.map((e: { entity_id: string }) => e.entity_id)).toContain(made.id);
  await page.goto('/player');
  await expect(page.getByText(made.name).first()).toBeVisible();
});

test('no "Sign up as" for an entry under the profile name, and none after logging out', async ({
  page,
  request,
}) => {
  const made = await lobby(request);
  const elsewhere = await lobby(request);
  const who = `Nora ${stamp()}`;
  const nora = await linkedPlayer(request, elsewhere.id, who);
  await page.goto(`/register/${made.alias}`);
  await signUp(page, who.toUpperCase());
  await expect(registered(page, who.toUpperCase())).toBeVisible();
  const looked = page.waitForResponse((r) => r.url().endsWith('/my-entry'));
  await page.goto('/events');
  await page.goto(`/register/${made.alias}#hub_token=${nora.token}`);
  expect((await looked).status()).toBe(404);
  await expect(registered(page, who.toUpperCase())).toBeVisible();
  await expect(page.getByTestId('identity-strip')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Sign up another player' })).toBeVisible();
  await expect(page.getByRole('button', { name: /^Sign up as/ })).toHaveCount(0);

  // Another name shows the button; logging out on the page takes it away.
  await page.getByRole('button', { name: 'Sign up another player' }).click();
  await signUp(page, 'Other Omar');
  await expect(registered(page, 'Other Omar')).toBeVisible();
  await expect(page.getByRole('button', { name: `Sign up as ${who}` })).toBeVisible();
  await page.getByRole('button', { name: 'Log out' }).click();
  await expect(page.getByRole('button', { name: /^Sign up as/ })).toHaveCount(0);
});

test('every sign-up made on the phone is remembered, and withdrawing one keeps the others', async ({
  page,
  request,
}) => {
  const made = await lobby(request);
  await page.goto(`/register/${made.alias}`);
  await signUp(page, 'Keep Kim');
  await expect(registered(page, 'Keep Kim')).toBeVisible();
  const passphrase = await passphraseOf(page);
  await page.getByRole('button', { name: 'Sign up another player' }).click();
  await signUp(page, 'Gone Gus');
  await expect(registered(page, 'Gone Gus')).toBeVisible();
  await page.reload();
  await expect(registered(page, 'Gone Gus')).toBeVisible();
  expect((await remembered(page, made.id)).map((e) => e.name)).toEqual(['Gone Gus', 'Keep Kim']);
  expect(await savedToken(page, made.id)).not.toContain(passphrase);

  const withdraw = async () => {
    await page.getByRole('button', { name: 'Withdraw', exact: true }).click();
    await page.getByRole('button', { name: 'Yes, withdraw' }).click();
  };
  await withdraw();
  await expect(registered(page, 'Keep Kim')).toBeVisible();
  await expect(page.getByTestId('entry-passphrase')).toHaveText(passphrase);
  await page.reload();
  await expect(registered(page, 'Keep Kim')).toBeVisible();
  expect((await remembered(page, made.id)).map((e) => e.name)).toEqual(['Keep Kim']);
  await withdraw();
  await expect(page.getByRole('textbox', { name: /^Your name/ })).toBeVisible();
  expect(await savedToken(page, made.id)).toBeNull();
});

test('a dead saved token falls through to the next, and the older stored forms still work', async ({
  page,
  request,
}) => {
  const made = await lobby(request);
  await page.goto(`/register/${made.alias}`);
  await signUp(page, 'Olive Old');
  await expect(registered(page, 'Olive Old')).toBeVisible();
  const token = (await remembered(page, made.id))[0]!.token;
  const store = (value: string) =>
    page.evaluate(([key, v]) => localStorage.setItem(key!, v!), [`reg_token_${made.id}`, value]);
  const forms = [
    token,
    JSON.stringify({ token }),
    JSON.stringify({ token: 'no-such-token', earlier: [{ token }] }),
  ];
  for (const form of forms) {
    await store(form);
    await page.reload();
    await expect(registered(page, 'Olive Old')).toBeVisible();
    expect((await remembered(page, made.id)).map((e) => e.token)).toEqual([token]);
  }
});

test('partner sign-up: name somebody who comes later, confirm, and see them leave', async ({
  page,
  request,
  browser,
}) => {
  const { alias } = await lobby(request, { partner_signup: true, questions: [] });
  await page.goto(`/register/${alias}`);
  await page.getByRole('textbox', { name: /^Your name/ }).fill('Ana');
  await page.getByRole('combobox', { name: 'Partner (optional)' }).fill('Bea');
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  const anaCard = page.getByTestId('partner-card');
  await expect(anaCard.getByTestId('partner-choice')).toContainText('Bea');
  await expect(anaCard.getByText('Not signed up yet')).toBeVisible();
  await expect(anaCard.getByRole('button', { name: 'Copy sign-up link' })).toBeVisible();

  const other = await browser.newContext();
  const bea = await other.newPage();
  await bea.goto(`/register/${alias}`);
  await bea.getByRole('textbox', { name: /^Your name/ }).fill('Bea');
  await bea.getByRole('button', { name: 'Register', exact: true }).click();
  const beaCard = bea.getByTestId('partner-card');
  await expect(beaCard.getByText('Ana wants to play with you')).toBeVisible();
  await beaCard.getByRole('button', { name: 'Confirm', exact: true }).click();
  await expect(beaCard.getByText('Confirmed', { exact: true })).toBeVisible();

  const focus = () => page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')));
  await focus();
  await expect(anaCard.getByText('Confirmed', { exact: true })).toBeVisible();

  await bea.getByRole('button', { name: 'Withdraw', exact: true }).click();
  await expect(bea.getByText('Your partner stays signed up.')).toBeVisible();
  await bea.getByRole('button', { name: 'Yes, withdraw' }).click();
  await expect(bea.getByRole('textbox', { name: /^Your name/ })).toBeVisible();
  await focus();
  await expect(anaCard.getByText('Is not your partner any more')).toBeVisible();
  // A new partner can be named, picked from the list.
  await anaCard.getByRole('combobox', { name: "Partner's name" }).fill('Cleo');
  await anaCard.getByRole('button', { name: 'Save partner' }).click();
  await expect(anaCard.getByTestId('partner-choice')).toContainText('Cleo');
  // A request that nobody answered can be taken back.
  await anaCard.getByRole('button', { name: 'Remove partner' }).click();
  await expect(anaCard.getByTestId('partner-choice')).toHaveCount(0);
  await expect(anaCard.getByRole('combobox', { name: "Partner's name" })).toBeVisible();
  await other.close();
});

test('partner sign-up: who has a partner is not suggested, and a typed name says so', async ({
  page,
  request,
}) => {
  const { alias, id, headers } = await lobby(request, { partner_signup: true, questions: [] });
  const join = async (data: Record<string, string>) => {
    const res = await request.post(`/api/registrations/${id}/register`, { data });
    expect(res.ok()).toBeTruthy();
    return (await res.json()).player_id as string;
  };
  await join({ player_name: 'Ana', partner_name: 'Bea' });
  const bea = await join({ player_name: 'Bea', partner_name: 'Ana' });
  await join({ player_name: 'Dina' });
  const option = (name: string) => page.getByRole('option', { name, exact: true });

  await page.goto(`/register/${alias}`);
  await page.getByRole('textbox', { name: /^Your name/ }).fill('Cleo');
  const field = page.getByRole('combobox', { name: 'Partner (optional)' });
  await field.click();
  await expect(option('Dina')).toBeVisible();
  await expect(option('Ana')).toHaveCount(0);
  await expect(option('Bea')).toHaveCount(0);
  // The name can still be typed by hand.
  await field.fill('Bea');
  await page.getByRole('button', { name: 'Register', exact: true }).click();
  const card = page.getByTestId('partner-card');
  const choice = card.getByTestId('partner-choice');
  await expect(choice).toContainText('has a partner');
  await expect(choice).not.toContainText('Waiting for confirmation');
  await expect(card.getByRole('button', { name: 'Remove partner' })).toBeVisible();
  await card.getByRole('button', { name: 'Change partner' }).click();
  await card.getByRole('combobox', { name: "Partner's name" }).click();
  await expect(option('Dina')).toBeVisible();
  await expect(option('Ana')).toHaveCount(0);
  await expect(option('Bea')).toHaveCount(0);

  // The pair ends: the player is suggested again, and the request is a normal one.
  const ended = await request.put(`/api/registrations/${id}/registrant/${bea}/partner`, {
    headers,
    data: { partner_id: null },
  });
  expect(ended.ok()).toBeTruthy();
  await page.reload();
  await expect(choice).toContainText('Waiting for confirmation');
  await card.getByRole('button', { name: 'Change partner' }).click();
  await card.getByRole('combobox', { name: "Partner's name" }).click();
  await expect(option('Bea')).toBeVisible();
});

test('partner sign-up in Spanish on a phone', async ({ page, request }) => {
  const { alias, id } = await lobby(request, { partner_signup: true, questions: [] });
  const first = await request.post(`/api/registrations/${id}/register`, {
    data: { player_name: 'Maximiliano Fernández', partner_name: 'Inmaculada Valderrama' },
  });
  expect(first.ok()).toBeTruthy();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/register/${alias}`);
  await chooseLanguage(page, 'Español');
  await page.getByRole('textbox', { name: /^Tu nombre/ }).fill('Inmaculada Valderrama');
  await expect(page.getByRole('combobox', { name: 'Compañero (opcional)' })).toBeVisible();
  await page.getByRole('button', { name: 'Registrarse', exact: true }).click();
  const card = page.getByTestId('partner-card');
  await expect(card.getByText('Maximiliano Fernández quiere jugar contigo')).toBeVisible();
  await expect(card.getByRole('button', { name: 'Rechazar' })).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  await card.screenshot({ path: test.info().outputPath('partner-card.png') });
});
