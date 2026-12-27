import { useState } from 'react';

// Dismissal of the "first steps" lists. Progress is always derived from real state; only "hide" is
// stored. The keys never start with `padel-auth-`, so logging out keeps them.
const PREFIX = 'amistoso-first-steps:';
export type StepsRole = 'player' | 'organizer';
export const firstStepsKey = (role: StepsRole, id: string) => `${PREFIX}${role}:${id}`;

// Hiding still works for this visit when storage is blocked.
const hidden = new Set<string>();

function isDismissed(key: string): boolean {
  try {
    return hidden.has(key) || localStorage.getItem(key) === '1';
  } catch {
    return hidden.has(key);
  }
}

export function useDismissed(key: string) {
  const [, setVersion] = useState(0);
  const dismiss = () => {
    hidden.add(key);
    try {
      localStorage.setItem(key, '1');
    } catch {
      /* Hidden for this visit. */
    }
    setVersion((v) => v + 1);
  };
  return [isDismissed(key), dismiss] as const;
}

function dismissedKeys(role: StepsRole): string[] {
  const prefix = `${PREFIX}${role}:`;
  try {
    return [...new Set([...hidden, ...Object.keys(localStorage)])].filter((k) =>
      k.startsWith(prefix),
    );
  } catch {
    return [...hidden].filter((k) => k.startsWith(prefix));
  }
}

export const hasDismissal = (role: StepsRole) => dismissedKeys(role).length > 0;

export function clearDismissals(role: StepsRole) {
  for (const key of dismissedKeys(role)) {
    hidden.delete(key);
    try {
      localStorage.removeItem(key);
    } catch {
      /* Nothing stored. */
    }
  }
}
