import { NativeSelect, ScrollArea, SegmentedControl } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import type { LeagueRound } from '../../types';
import { roundStatusLabel, windowText } from './league/model';

// Mexicano rounds as one control that is also the round navigation: finished rounds are filled, the
// current round carries a ball-colored ring, and "All" removes the round filter.
export function RoundBar({
  rounds,
  current,
  value,
  onChange,
  league,
  all = true,
}: {
  /** Number of rounds that exist so far. */
  rounds: number;
  current: number;
  value: string;
  onChange: (value: string) => void;
  /** Mexicano League: each chip names its round's status (draft, published, closed) and window. */
  league?: LeagueRound[];
  /** False where one round is always shown (Pozo). */
  all?: boolean;
}) {
  useLocale();
  if (!rounds) return null;
  const info = new Map((league ?? []).map((r) => [r.round_number, r]));
  // "R3 · Draft": a league chip says where its round stands; closed rounds stay plain.
  const labelOf = (n: number) => {
    const r = info.get(n);
    return r && r.status !== 'closed' ? `R${n} · ${roundStatusLabel(r.status)}` : `R${n}`;
  };
  const data = [
    ...(all ? [{ value: 'all', label: tx('All') }] : []),
    ...Array.from({ length: rounds }, (_, i) => ({
      value: String(i + 1),
      label: labelOf(i + 1),
    })),
  ];
  const titleOf = (n: number) => {
    const r = info.get(n);
    return r ? [roundStatusLabel(r.status), windowText(r)].filter(Boolean).join(' · ') : undefined;
  };
  // Many rounds collapse into a select; a handful stay one-tap chips.
  if (rounds > 8)
    return (
      <NativeSelect
        size="xs"
        w={96}
        aria-label={tx('Round')}
        value={value}
        onChange={(e) => onChange(e.currentTarget.value)}
        data={data.map((d) => ({
          value: d.value,
          label: d.value === String(current) ? `${d.label} •` : d.label,
        }))}
      />
    );
  return (
    <ScrollArea type="never" scrollbars="x" maw="60vw">
      <SegmentedControl
        size="xs"
        value={value}
        onChange={onChange}
        data={data.map((d) =>
          d.value === 'all'
            ? d
            : { value: d.value, label: <span title={titleOf(Number(d.value))}>{d.label}</span> },
        )}
        aria-label={tx('Round')}
      />
    </ScrollArea>
  );
}
