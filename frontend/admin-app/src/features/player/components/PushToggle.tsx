import { useState } from 'react';
import { Switch } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { t as tx, useLocale } from '../../../i18n';
import { playerApi } from '../../../player/api';
import {
  currentSubscription,
  ORGANIZER_PUSH_KEY,
  PUSH_PREFIX,
  pushSupported,
  releaseBrowserSubscription,
  subscribeBrowser,
} from '../../../pwa/push';
import { Notice } from '../../../ui/Notice';

const KEY = (tid: string) => `${PUSH_PREFIX}${tid}`;
const read = (tid: string) => {
  try {
    return localStorage.getItem(KEY(tid)) === '1';
  } catch {
    return false;
  }
};
const write = (tid: string, on: boolean) => {
  try {
    if (on) localStorage.setItem(KEY(tid), '1');
    else localStorage.removeItem(KEY(tid));
  } catch {
    /* The subscription itself lives on the server and in the browser. */
  }
};
// The browser has one push subscription for the whole site, shared by every tournament.
const othersOn = (tid: string) => {
  try {
    return Object.keys(localStorage).some((k) => k.startsWith(PUSH_PREFIX) && k !== KEY(tid));
  } catch {
    return true;
  }
};
export { pushSupported };

const subscribe = (keyPath: string) =>
  subscribeBrowser(
    async () =>
      (await playerApi<{ public_key: string | null }>(keyPath, undefined, 'GET', null)).public_key,
  );

const HUB_KEY = `${PUSH_PREFIX}hub`;
const readHub = () => {
  try {
    return localStorage.getItem(HUB_KEY);
  } catch {
    return null;
  }
};

/** Whether this browser gets the profile's notifications (what HubPushToggle stored). */
export const hubPushOn = (profileId: string) => readHub() === profileId;

// The Player Hub's one switch: this browser gets the messages of every event of the profile, also of
// events the player joins later. Off also ends what single tournament pages turned on here.
export function HubPushToggle({ profileId }: { profileId: string }) {
  useLocale();
  // The stored value names the profile: another player who signs in here starts with it off.
  const [on, setOn] = useState(() => readHub() === profileId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  if (!pushSupported())
    return (
      <Notice tone="neutral">{tx('This browser does not support push notifications.')}</Notice>
    );
  const toggle = async (next: boolean) => {
    setBusy(true);
    setError('');
    try {
      if (next) {
        const sub = await subscribe('/player-profile/push/vapid-key');
        await playerApi(
          '/player-profile/push/subscribe',
          { endpoint: sub.endpoint, keys: { p256dh: sub.keys?.p256dh, auth: sub.keys?.auth } },
          'POST',
        );
        localStorage.setItem(HUB_KEY, profileId);
        setOn(true);
        notifications.show({ message: tx('Notifications are on.'), color: 'green' });
      } else {
        const sub = await currentSubscription();
        if (sub)
          await playerApi('/player-profile/push/unsubscribe', { endpoint: sub.endpoint }, 'POST');
        // The organizer alerts of this device stay, and with them the browser subscription.
        Object.keys(localStorage)
          .filter((k) => k.startsWith(PUSH_PREFIX) && k !== ORGANIZER_PUSH_KEY)
          .forEach((k) => localStorage.removeItem(k));
        await releaseBrowserSubscription();
        setOn(false);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Switch
        label={tx('Notify me about all my events')}
        checked={on}
        disabled={busy}
        onChange={(e) => void toggle(e.currentTarget.checked)}
      />
      {error && (
        <Notice tone="danger" mt="xs">
          {error}
        </Notice>
      )}
    </>
  );
}

// The same for one tournament, on its TV page (a player without a Hub session), as in the legacy TV page: GET push/vapid-key (no token), then
// POST push/subscribe or push/unsubscribe with the tournament token from /player-auth.
export function PushToggle({
  tid,
  token,
  label,
}: {
  tid: string;
  token: string | null;
  label?: string;
}) {
  useLocale();
  const [on, setOn] = useState(() => read(tid));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  if (!pushSupported())
    return (
      <Notice tone="neutral">{tx('This browser does not support push notifications.')}</Notice>
    );
  const toggle = async (next: boolean) => {
    if (!token) return;
    setBusy(true);
    setError('');
    try {
      if (next) {
        const sub = await subscribe(`/tournaments/${tid}/push/vapid-key`);
        await playerApi(
          `/tournaments/${tid}/push/subscribe`,
          { endpoint: sub.endpoint, keys: { p256dh: sub.keys?.p256dh, auth: sub.keys?.auth } },
          'POST',
          token,
        );
        write(tid, true);
        setOn(true);
        notifications.show({ message: tx('Notifications are on.'), color: 'green' });
      } else {
        const keepBrowser = othersOn(tid);
        try {
          await playerApi(`/tournaments/${tid}/push/unsubscribe`, undefined, 'POST', token);
        } catch (e) {
          // Best effort when the browser subscription goes too. If it stays for another
          // tournament, the server would keep sending, so the switch must stay on.
          if (keepBrowser) throw e;
        }
        write(tid, false);
        setOn(false);
        if (keepBrowser) return;
        try {
          const registration = await navigator.serviceWorker.ready;
          await (await registration.pushManager.getSubscription())?.unsubscribe();
        } catch {
          /* Nothing to unsubscribe. */
        }
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Switch
        label={label ?? tx('Notify me about my matches')}
        checked={on}
        disabled={busy || !token}
        onChange={(e) => void toggle(e.currentTarget.checked)}
      />
      {error && (
        <Notice tone="danger" mt="xs">
          {error}
        </Notice>
      )}
    </>
  );
}
