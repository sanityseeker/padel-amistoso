// The alert subscription of an organizer's device (admin token). Kept apart from the dialog, so that
// signing out and the admin shell can use it.
import { write } from '../../api';
import type { Language } from '../../i18n';
import {
  currentSubscription,
  ORGANIZER_PUSH_KEY,
  releaseBrowserSubscription,
  subscribeBrowser,
} from '../../pwa/push';

// No `padel-push-` prefix: this key must not keep the browser subscription alive.
const LANG_KEY = 'amistoso-organizer-push-lang';
const BASE = '/organizer/alerts';

const read = (key: string) => {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
};

const send = (username: string, language: Language, sub: PushSubscriptionJSON) =>
  write(`${BASE}/subscribe`, {
    endpoint: sub.endpoint,
    keys: { p256dh: sub.keys?.p256dh, auth: sub.keys?.auth },
    lang: language,
  }).then(() => {
    localStorage.setItem(ORGANIZER_PUSH_KEY, username);
    localStorage.setItem(LANG_KEY, `${username}|${language}`);
  });

function forget() {
  localStorage.removeItem(ORGANIZER_PUSH_KEY);
  localStorage.removeItem(LANG_KEY);
}

/** Whether this device gets the alerts of the signed-in organizer. */
export async function organizerDeviceOn(username: string): Promise<boolean> {
  const sub = await currentSubscription();
  const on =
    !!sub && (await write<{ on: boolean }>(`${BASE}/device`, { endpoint: sub.endpoint })).on;
  // The key tells the other push switches of this device to keep the browser subscription.
  if (on) localStorage.setItem(ORGANIZER_PUSH_KEY, username);
  else if (read(ORGANIZER_PUSH_KEY) === username) forget();
  return on;
}

export async function organizerDeviceTurnOn(username: string, language: Language) {
  const sub = await subscribeBrowser(
    async () =>
      (await write<{ public_key: string }>(`${BASE}/vapid-key`, undefined, 'GET')).public_key,
  );
  await send(username, language, sub);
}

export async function organizerDeviceTurnOff() {
  const sub = await currentSubscription();
  if (sub) await write(`${BASE}/unsubscribe`, { endpoint: sub.endpoint });
  forget();
  await releaseBrowserSubscription();
}

/** Tell the server the language of a device that is on, when it changed (or always, with *force*). */
export async function syncOrganizerDevice(username: string, language: Language, force = false) {
  if (read(ORGANIZER_PUSH_KEY) !== username) return;
  if (!force && read(LANG_KEY) === `${username}|${language}`) return;
  const sub = await currentSubscription();
  if (sub) await send(username, language, sub.toJSON());
}

/**
 * Signing out stops the alerts on this device (a shared tablet must not keep showing names). Takes the
 * token because it is removed right after; never fails and never blocks the sign-out.
 */
export async function endOrganizerPush(token: string | null) {
  try {
    if (!read(ORGANIZER_PUSH_KEY)) return;
    forget();
    const sub = await currentSubscription();
    if (sub && token)
      await fetch(`/api${BASE}/unsubscribe`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ endpoint: sub.endpoint }),
        keepalive: true,
      }).catch(() => undefined);
    await releaseBrowserSubscription();
  } catch {
    /* The server drops a dead subscription on its own. */
  }
}
