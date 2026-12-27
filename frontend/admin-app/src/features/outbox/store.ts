// Scores that wait on this device until the server has them. One localStorage key per match and role,
// so two tabs never rewrite each other's items. No token is ever stored here.
import type { ScorePayload } from '../../admin/tournament/scoring';
import type { SetDecider } from '../../types';

export type Role = 'admin' | 'player';

/** The match as the sender's screen showed it; the server refuses the score if it changed. */
export interface Expected {
  activity_at: number | null;
  team1_ids: string[];
  team2_ids: string[];
}

export interface OutboxItem {
  v: 1;
  /** Also the request's `submission_id`: the server records it at most once. */
  id: string;
  role: Role;
  /** Organizer username, or the tournament player id. */
  actor: string;
  tid: string;
  matchId: string;
  names: [string, string];
  path: string;
  body: Record<string, unknown> & { submission_id: string; expected: Expected };
  payload: ScorePayload;
  decider: SetDecider;
  savedAt: number;
  attempts: number;
  state: 'pending' | 'conflict' | 'login' | 'rejected';
  error?: string;
  /** The score was sent again to confirm a player's equal score (done once). */
  resent?: boolean;
}

/** `first`: the try made while the form is open. `again`: a later one. */
export type Busy = 'first' | 'again' | null;

const PREFIX = 'amistoso-score-outbox:';
const keyOf = (role: Role, tid: string, matchId: string) => `${PREFIX}${role}:${tid}:${matchId}`;

const listeners = new Set<() => void>();
const busy = new Map<string, Busy>();
// Parsed items by key. An unchanged stored text keeps its object, as useSyncExternalStore needs.
let cache = new Map<string, { raw: string; item: OutboxItem }>();
let lists: Record<Role, OutboxItem[]> = { admin: [], player: [] };

function parse(raw: string): OutboxItem | null {
  try {
    const item = JSON.parse(raw) as OutboxItem;
    // Unknown versions stay in storage untouched.
    return item?.v === 1 && item.id && item.body && item.payload ? item : null;
  } catch {
    return null;
  }
}

function read() {
  const next: typeof cache = new Map();
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (!key?.startsWith(PREFIX)) continue;
      const raw = localStorage.getItem(key);
      if (raw === null) continue;
      const known = cache.get(key);
      const item = known?.raw === raw ? known.item : parse(raw);
      if (item) next.set(key, { raw, item });
    }
  } catch {
    return;
  }
  cache = next;
  for (const role of ['admin', 'player'] as const) {
    const list = [...cache.values()]
      .map((entry) => entry.item)
      .filter((item) => item.role === role)
      .sort((a, b) => a.savedAt - b.savedAt);
    if (list.length !== lists[role].length || list.some((item, i) => item !== lists[role][i]))
      lists[role] = list;
  }
}

function changed() {
  read();
  listeners.forEach((listener) => listener());
}

read();
window.addEventListener('storage', (event) => {
  if (event.key === null || event.key.startsWith(PREFIX)) changed();
});

export function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

export const items = (role: Role): OutboxItem[] => lists[role];
export const find = (role: Role, tid: string, matchId: string): OutboxItem | undefined =>
  cache.get(keyOf(role, tid, matchId))?.item;

/** False when storage refuses (private mode, full): the caller then sends without keeping. */
export function save(item: OutboxItem): boolean {
  try {
    localStorage.setItem(keyOf(item.role, item.tid, item.matchId), JSON.stringify(item));
  } catch {
    return false;
  }
  changed();
  return true;
}

// The stored item, only while it is still this entry: a finished send never touches a newer one.
function stored(item: OutboxItem): OutboxItem | null {
  try {
    const raw = localStorage.getItem(keyOf(item.role, item.tid, item.matchId));
    const current = raw === null ? null : parse(raw);
    return current?.id === item.id ? current : null;
  } catch {
    return null;
  }
}

export function update(item: OutboxItem, patch: Partial<OutboxItem>) {
  const current = stored(item);
  if (current) save({ ...current, ...patch });
}

export function remove(item: OutboxItem) {
  if (!stored(item)) return;
  try {
    localStorage.removeItem(keyOf(item.role, item.tid, item.matchId));
  } catch {
    return;
  }
  changed();
}

export const busyOf = (id: string): Busy => busy.get(id) ?? null;

export function setBusy(id: string, value: Busy) {
  if (value) busy.set(id, value);
  else busy.delete(id);
  listeners.forEach((listener) => listener());
}

// How many match notices on the screen show each item.
const shown = new Map<string, number>();
export const isShown = (id: string) => shown.has(id);

/** Returns the undo. */
export function markShown(id: string) {
  const count = (delta: number) => {
    const next = (shown.get(id) ?? 0) + delta;
    if (next > 0) shown.set(id, next);
    else shown.delete(id);
    listeners.forEach((listener) => listener());
  };
  count(1);
  return () => count(-1);
}

/** `crypto.randomUUID` exists only on https and localhost; a club may serve http on its LAN. */
export function newId(): string {
  if (crypto.randomUUID) return crypto.randomUUID();
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, '0'),
  ).join('');
}
