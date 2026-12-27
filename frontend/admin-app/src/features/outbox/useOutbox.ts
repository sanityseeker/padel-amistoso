import { useSyncExternalStore } from 'react';
import { busyOf, find, isShown, items, subscribe, type Busy, type Role } from './store';

export const useOutboxItems = (role: Role) => useSyncExternalStore(subscribe, () => items(role));
export const useOutboxItem = (role: Role, tid: string, matchId: string) =>
  useSyncExternalStore(subscribe, () => find(role, tid, matchId));
export const useBusy = (id: string | undefined): Busy =>
  useSyncExternalStore(subscribe, () => (id ? busyOf(id) : null));
/** The ids of the items that a match notice shows now, as one string: a stable snapshot. */
export const useShownIds = (role: Role) =>
  useSyncExternalStore(subscribe, () =>
    items(role)
      .filter((item) => isShown(item.id))
      .map((item) => item.id)
      .join(' '),
  );
