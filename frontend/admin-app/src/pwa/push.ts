// The browser side of web push. No React and no token access here.
// One browser has ONE push subscription for the whole origin, shared by every tournament, the Player
// Hub and an organizer account. Each user of it keeps a `padel-push-*` key; the subscription ends only
// when no such key is left.
import { t as tx } from '../i18n';

export const PUSH_PREFIX = 'padel-push-';
/** Value: the username of the organizer whose alerts this device gets. */
export const ORGANIZER_PUSH_KEY = `${PUSH_PREFIX}organizer`;

function keyBytes(base64: string) {
  const padded = (base64 + '='.repeat((4 - (base64.length % 4)) % 4))
    .replace(/-/g, '+')
    .replace(/_/g, '/');
  const raw = atob(padded);
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

export const pushSupported = () =>
  typeof window !== 'undefined' &&
  'serviceWorker' in navigator &&
  'PushManager' in window &&
  'Notification' in window;

export async function currentSubscription(): Promise<PushSubscription | null> {
  if (!pushSupported()) return null;
  const registration = await navigator.serviceWorker.ready;
  return registration.pushManager.getSubscription();
}

/** Asks the browser for permission and returns its push subscription; throws a readable error. */
export async function subscribeBrowser(
  getKey: () => Promise<string | null>,
): Promise<PushSubscriptionJSON> {
  const key = await getKey();
  if (!key) throw new Error(tx('Notifications are not set up on this server.'));
  if ((await Notification.requestPermission()) !== 'granted')
    throw new Error(tx('Notifications are blocked in this browser.'));
  const registration = await navigator.serviceWorker.ready;
  return (
    await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: keyBytes(key),
    })
  ).toJSON();
}

/** Ends the browser subscription, unless someone on this device still uses it. */
export async function releaseBrowserSubscription(): Promise<void> {
  try {
    if (Object.keys(localStorage).some((k) => k.startsWith(PUSH_PREFIX))) return;
    await (await currentSubscription())?.unsubscribe();
  } catch {
    /* Nothing to unsubscribe. */
  }
}
