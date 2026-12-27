import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { ADMIN, adminHeaders, loginAdmin, logoutAdmin } from './helpers';

// Headless browsers have no push service: the subscription is a stand-in kept in localStorage.
async function fakePush(page: Page) {
  await page.addInitScript(() => {
    const KEY = 'e2e-push-subscription';
    const endpoint = 'https://push.example/e2e-organizer';
    const subscription = () => ({
      endpoint,
      toJSON: () => ({ endpoint, keys: { p256dh: 'a', auth: 'b' } }),
      unsubscribe: async () => {
        localStorage.removeItem(KEY);
        return true;
      },
    });
    PushManager.prototype.getSubscription = async () =>
      (localStorage.getItem(KEY) ? subscription() : null) as unknown as PushSubscription;
    PushManager.prototype.subscribe = async () => {
      localStorage.setItem(KEY, '1');
      return subscription() as unknown as PushSubscription;
    };
    Notification.requestPermission = async () => 'granted';
  });
}

const subscribed = (page: Page) =>
  page.evaluate(() => localStorage.getItem('e2e-push-subscription') === '1');

async function openAlerts(page: Page) {
  await page.getByRole('button', { name: 'Account menu' }).click();
  await page.getByRole('menuitem', { name: 'Alerts' }).click();
  return page.getByRole('dialog');
}

async function resetSwitches(request: APIRequestContext) {
  const headers = await adminHeaders(request);
  await request.patch('/api/organizer/alerts', { headers, data: { signup: true } });
}

test.beforeEach(({ page }) => fakePush(page));
test.afterEach(({ request }) => resetSwitches(request));

test('the device switch and the alert types are kept, and signing out ends the alerts', async ({
  page,
}) => {
  await loginAdmin(page);
  let dialog = await openAlerts(page);
  const device = dialog.getByRole('switch', { name: 'Send alerts to this device' });
  const signups = dialog.getByRole('switch', { name: 'New sign-ups' });
  await expect(device).not.toBeChecked();
  await expect(signups).toBeChecked();
  await device.click();
  await expect(device).toBeChecked();
  await signups.click();
  await expect(signups).not.toBeChecked();

  await page.reload();
  dialog = await openAlerts(page);
  await expect(dialog.getByRole('switch', { name: 'Send alerts to this device' })).toBeChecked();
  await expect(dialog.getByRole('switch', { name: 'New sign-ups' })).not.toBeChecked();
  await page.keyboard.press('Escape');

  const unsubscribed = page.waitForRequest('**/api/organizer/alerts/unsubscribe');
  await logoutAdmin(page);
  expect((await unsubscribed).headers().authorization).toMatch(/^Bearer /);
  await expect.poll(() => subscribed(page)).toBe(false);
});

test('turning the Player Hub switch off keeps the organizer alerts of the device', async ({
  page,
  request,
}) => {
  const headers = await adminHeaders(request);
  const lobby = await (
    await request.post('/api/registrations', { headers, data: { name: `Alerts ${Date.now()}` } })
  ).json();
  const email = `alerts-${Date.now()}@example.com`;
  const player = await (
    await request.post(`/api/registrations/${lobby.id}/register`, {
      data: { player_name: 'Ana', email },
    })
  ).json();
  const hub = await (
    await request.post('/api/player-profile', {
      data: { participant_passphrase: player.passphrase, name: 'Ana', email },
    })
  ).json();

  await loginAdmin(page);
  const dialog = await openAlerts(page);
  const device = dialog.getByRole('switch', { name: 'Send alerts to this device' });
  await device.click();
  await expect(device).toBeChecked();

  await page.goto(`/player#token=${encodeURIComponent(hub.access_token)}`);
  await page.waitForFunction(() => !!localStorage.getItem('padel-player-profile'));
  await page.goto('/player/me');
  const hubSwitch = page.getByRole('switch', { name: 'Notify me about all my events' });
  await hubSwitch.click();
  await expect(hubSwitch).toBeChecked();
  await hubSwitch.click();
  await expect(hubSwitch).not.toBeChecked();
  expect(await subscribed(page)).toBe(true);
  expect(await page.evaluate(() => localStorage.getItem('padel-push-organizer'))).toBe(
    ADMIN.username,
  );
});

test('a signed-out alert link keeps its address and opens the tab after sign-in', async ({
  page,
  request,
}) => {
  const headers = await adminHeaders(request);
  const lobby = await (
    await request.post('/api/registrations', { headers, data: { name: `Link ${Date.now()}` } })
  ).json();
  await page.goto(`/admin/lobby/${lobby.id}?tab=payments`);
  await page.getByLabel(/^Username/).fill(ADMIN.username);
  await page.getByLabel(/^Password/).fill(ADMIN.password);
  await page.getByRole('button', { name: 'Log in', exact: true }).click();
  await expect(page.getByRole('tab', { name: 'Payments', selected: true })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/admin/lobby/${lobby.id}\\?tab=payments$`));
});
