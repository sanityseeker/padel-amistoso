import { useSyncExternalStore } from 'react';
import { busyOf, find, items, subscribe, type Busy, type Role } from './store';

export const useOutboxItems = (role: Role) => useSyncExternalStore(subscribe, () => items(role));
export const useOutboxItem = (role: Role, tid: string, matchId: string) =>
  useSyncExternalStore(subscribe, () => find(role, tid, matchId));
export const useBusy = (id: string | undefined): Busy =>
  useSyncExternalStore(subscribe, () => (id ? busyOf(id) : null));
