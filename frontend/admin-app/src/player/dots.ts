import { useSyncExternalStore } from 'react';

// Which Hub pages wait for the player. A store, like the scope: the phone tab bar sits outside the
// Hub layout that works them out.
export interface HubDots {
  hub: boolean;
  matches: boolean;
  me: boolean;
}

const NONE: HubDots = { hub: false, matches: false, me: false };
let current = NONE;
const listeners = new Set<() => void>();

export function setHubDots(next: HubDots | null) {
  const value = next ?? NONE;
  if (value.hub === current.hub && value.matches === current.matches && value.me === current.me)
    return;
  current = value;
  listeners.forEach((listener) => listener());
}

export function useHubDots(): HubDots {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    () => current,
    () => NONE,
  );
}
