// The entry tokens of the sign-ups made in this browser, per lobby (`reg_token_<lobbyId>`). The sign-up
// page shows an entry again with them, links to the started tournament sign the player in with them, and the
// Hub login offers to continue as that player. Only the token is a credential: never store the passphrase.

export interface RememberedEntry {
  token: string;
  name?: string;
  event?: string;
  at?: number;
}

/** The stored value: the latest entry on top (all an older reader looks at), the earlier ones beside it. */
type Stored = RememberedEntry & { earlier?: RememberedEntry[] };

const PREFIX = 'reg_token_';
const STORES = [() => localStorage, () => sessionStorage];
/** Entries kept per lobby. */
const KEPT = 10;

const isEntry = (value: unknown): value is RememberedEntry =>
  typeof (value as RememberedEntry | null)?.token === 'string';

/** Latest first. JSON, or the older forms: `{"token": ...}` and the bare token. */
function parse(raw: string | null): RememberedEntry[] {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw) as Stored | null;
    if (!isEntry(parsed)) return [];
    const { earlier, ...latest } = parsed;
    return [latest, ...(Array.isArray(earlier) ? earlier.filter(isEntry) : [])];
  } catch {
    return [{ token: raw }];
  }
}

const unique = (entries: RememberedEntry[]) =>
  entries.filter((entry, i) => entries.findIndex((other) => other.token === entry.token) === i);

function serialize([latest, ...earlier]: RememberedEntry[]): string {
  return JSON.stringify(earlier.length ? { ...latest, earlier } : latest);
}

export function readEntries(ids: (string | undefined)[]): RememberedEntry[] {
  const found: RememberedEntry[] = [];
  for (const id of ids) {
    if (!id) continue;
    for (const storage of STORES) {
      try {
        found.push(...parse(storage().getItem(PREFIX + id)));
      } catch {
        /* Try the next store. */
      }
    }
  }
  return unique(found);
}

export function readEntryToken(ids: (string | undefined)[]): string | null {
  return readEntries(ids)[0]?.token ?? null;
}

/** Save an entry, or move it to the front. */
export function writeEntryToken(id: string, { token, name, event }: RememberedEntry) {
  const entry = { token, name, event, at: Date.now() };
  const value = serialize(unique([entry, ...readEntries([id])]).slice(0, KEPT));
  try {
    localStorage.setItem(PREFIX + id, value);
  } catch {
    try {
      sessionStorage.setItem(PREFIX + id, value);
    } catch {
      /* Not remembered. */
    }
  }
}

/** Drop one entry; the others stay. */
export function forgetEntryToken(ids: (string | undefined)[], token: string) {
  for (const id of ids) {
    if (!id) continue;
    for (const storage of STORES) {
      try {
        const store = storage();
        const entries = parse(store.getItem(PREFIX + id));
        const kept = entries.filter((entry) => entry.token !== token);
        if (kept.length === entries.length) continue;
        if (kept.length) store.setItem(PREFIX + id, serialize(kept));
        else store.removeItem(PREFIX + id);
      } catch {
        /* Nothing stored. */
      }
    }
  }
}

/** Drop every entry of these players, in all lobbies (their profile is deleted). */
export function forgetEntriesNamed(names: string[]) {
  const gone = new Set(names.map((name) => name.trim().toLowerCase()));
  for (const storage of STORES) {
    try {
      const store = storage();
      for (const key of Object.keys(store).filter((k) => k.startsWith(PREFIX))) {
        const entries = parse(store.getItem(key));
        const kept = entries.filter((e) => !e.name || !gone.has(e.name.trim().toLowerCase()));
        if (kept.length === entries.length) continue;
        if (kept.length) store.setItem(key, serialize(kept));
        else store.removeItem(key);
      }
    } catch {
      /* Nothing stored. */
    }
  }
}

/** The most recently saved entry that names its player, with the lobby it belongs to. */
export function latestEntry(): (RememberedEntry & { id: string; name: string }) | null {
  let latest: (RememberedEntry & { id: string; name: string }) | null = null;
  for (const storage of STORES) {
    try {
      const store = storage();
      for (let i = 0; i < store.length; i++) {
        const key = store.key(i);
        if (!key?.startsWith(PREFIX)) continue;
        const entry = parse(store.getItem(key)).find((e) => e.name);
        if (entry?.name && (!latest || (entry.at ?? 0) > (latest.at ?? 0)))
          latest = { ...entry, name: entry.name, id: key.slice(PREFIX.length) };
      }
    } catch {
      /* Try the next store. */
    }
  }
  return latest;
}
