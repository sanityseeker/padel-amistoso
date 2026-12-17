import { useState } from 'react';

/** Play-off seeding as the API describes it (`{prefix}/playoff-preview`, `{prefix}/playoff-seeding`). */
export interface SeedMember {
  /** An external participant keeps the dialog's own id until the play-offs start. */
  id: string;
  name: string;
  group: string | null;
  group_rank: number | null;
  wins: number | null;
  /** Mexicano and Dynamic League: place and points in the table. */
  rank: number | null;
  points: number | null;
  /** Direct play-off: the strength the bracket was seeded with. */
  strength: number | null;
  external: boolean;
  score: number | null;
}
export type SeedEntry = SeedMember[];
export type SeedSideName = 'main' | 'oro' | 'plata';
export interface SeedSide {
  side: SeedSideName;
  entries: SeedEntry[];
  /** Seeds (from 0) that are certain to meet in their first match, whoever holds them. */
  first_matches: [number, number][];
}
export interface PlayoffSeeding {
  locked: string | null;
  revision: string;
  sides: SeedSide[];
}

export const entryKey = (entry: SeedEntry) => entry.map((m) => m.id).join('+');
export const entryName = (entry: SeedEntry) => entry.map((m) => m.name).join(' & ');

export function moveEntry(entries: SeedEntry[], from: number, to: number): SeedEntry[] {
  const next = [...entries];
  const [entry] = next.splice(from, 1);
  if (entry) next.splice(to, 0, entry);
  return next;
}

/** The first opponent of every seed; a seed without one has a bye. */
export const firstOpponents = (pairs: [number, number][]) =>
  new Map(
    pairs.flatMap(([a, b]): [number, number][] => [
      [a, b],
      [b, a],
    ]),
  );

/** Everyone in both entries comes from one group, so they have already played each other. */
export function sameGroup(a: SeedEntry, b: SeedEntry): boolean {
  const groups = new Set([...a, ...b].map((m) => m.group));
  return groups.size === 1 && !groups.has(null);
}

/** Request fields for the order of every side. */
export function orderBody(sides: SeedSide[]): Record<string, string[][]> {
  const field = { main: 'seed_order', oro: 'oro_seed_order', plata: 'plata_seed_order' } as const;
  return Object.fromEntries(
    sides.map((s) => [field[s.side], s.entries.map((entry) => entry.map((m) => m.id))]),
  );
}

/**
 * The organizer's order on top of the server's. `version` identifies what the order was made from; when
 * it changes, the manual order no longer applies and `discarded` tells the organizer so.
 */
export function useSeedOrder(sides: SeedSide[] | undefined, version: string | undefined) {
  const [manual, setManual] = useState<{ version: string; sides: SeedSide[] } | null>(null);
  const active = !!manual && manual.version === version;
  return {
    sides: active ? manual.sides : sides,
    changed: active,
    discarded: !!manual && version !== undefined && !active,
    set: (side: SeedSideName, entries: SeedEntry[]) => {
      if (!sides || version === undefined) return;
      const next = (active ? manual.sides : sides).map((s) =>
        s.side === side ? { ...s, entries } : s,
      );
      setManual({ version, sides: next });
    },
    reset: () => setManual(null),
  };
}
