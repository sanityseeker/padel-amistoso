import { useLayoutEffect, useRef, useState } from 'react';
import { ActionIcon, Group, NativeSelect, Paper, Stack, Text, VisuallyHidden } from '@mantine/core';
import { useMediaQuery } from '@mantine/hooks';
import { IconArrowDown, IconArrowUp } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { StatusBadge } from '../../ui/StatusBadge';
import {
  entryKey,
  entryName,
  firstOpponents,
  moveEntry,
  sameGroup,
  type SeedEntry,
  type SeedMember,
  type SeedSide,
} from './seeding';

/** What a member was seeded by: "Group A #1 · Wins: 3", "#1 · 48 pts", "Strength: 7", or a guest's score. */
function originText(m: SeedMember): string | null {
  if (m.external) return `${tx('External')} · ${m.score ?? 0}`;
  if (m.group != null)
    return `${tx('Group {name}', { name: m.group })} #${m.group_rank} · ${tx('Wins')}: ${m.wins}`;
  if (m.points != null) return `${m.rank ? `#${m.rank} · ` : ''}${m.points} ${tx('pts')}`;
  // A Pozo has a place and no points.
  if (m.rank != null) return `#${m.rank}`;
  return m.strength != null ? `${tx('Strength')}: ${Math.round(m.strength * 10) / 10}` : null;
}

/** A Pozo has a place and nothing else: a pair has one, the better of its two. */
function onePlace(entry: SeedEntry): SeedEntry {
  const placeOnly = (m: SeedMember) => m.group == null && m.points == null && m.rank != null;
  if (entry.length < 2 || !entry.every(placeOnly)) return entry;
  return [entry.reduce((best, m) => (m.rank! < best.rank! ? m : best))];
}

function Origin({ entry }: { entry: SeedEntry }) {
  const known = onePlace(entry).flatMap((m) => {
    const text = originText(m);
    return text ? [{ id: m.id, external: m.external, text }] : [];
  });
  if (!known.length) return null;
  return (
    <Group gap={6}>
      {known.map((m) => (
        <StatusBadge key={m.id} size="xs" variant={m.external ? 'outline' : undefined}>
          {m.text}
        </StatusBadge>
      ))}
    </Group>
  );
}

// The entries of one bracket in seed order. A seed moves with its number field (jump anywhere) or the
// arrows (one place), so the list works the same by touch, mouse and keyboard.
export function SeedList({
  side,
  onChange,
  disabled = false,
}: {
  side: SeedSide;
  onChange: (entries: SeedEntry[]) => void;
  disabled?: boolean;
}) {
  useLocale();
  const phone = !!useMediaQuery('(max-width: 767px)', false, { getInitialValueInEffect: false });
  const root = useRef<HTMLDivElement>(null);
  // Reordering can move the focused control in the page, which drops its focus.
  const refocus = useRef<string | null>(null);
  const [announced, setAnnounced] = useState('');
  const { entries } = side;
  useLayoutEffect(() => {
    if (!refocus.current) return;
    root.current
      ?.querySelector<HTMLElement>(`[data-seed-control="${CSS.escape(refocus.current)}"]`)
      ?.focus();
    refocus.current = null;
  }, [entries]);
  const opponents = firstOpponents(side.first_matches);
  // With a single group everybody has already met, so a warning would say nothing.
  const severalGroups = new Set(entries.flat().flatMap((m) => m.group ?? [])).size > 1;

  const move = (from: number, to: number, control: string) => {
    if (disabled || to < 0 || to >= entries.length || to === from) return;
    refocus.current = control;
    setAnnounced(tx('{name} is now seed {n}', { name: entryName(entries[from]!), n: to + 1 }));
    onChange(moveEntry(entries, from, to));
  };

  return (
    <Stack gap="xs" ref={root} data-testid={`seed-list-${side.side}`}>
      <VisuallyHidden aria-live="polite">{announced}</VisuallyHidden>
      <Stack gap={6} component="ol" m={0} p={0} style={{ listStyle: 'none' }}>
        {entries.map((entry, i) => {
          const key = entryKey(entry);
          const name = entryName(entry);
          const opponent = opponents.get(i);
          const clash =
            severalGroups && opponent !== undefined && sameGroup(entry, entries[opponent]!);
          const arrow = (delta: -1 | 1) => {
            const blocked = disabled || i + delta < 0 || i + delta >= entries.length;
            const control = `${key}:${delta}`;
            return (
              <ActionIcon
                variant="default"
                size={phone ? 'touch' : 'lg'}
                aria-label={
                  delta < 0 ? tx('Move {name} up', { name }) : tx('Move {name} down', { name })
                }
                // Stays focusable at the ends of the list, so a keyboard user keeps their place.
                aria-disabled={blocked}
                data-disabled={blocked || undefined}
                data-seed-control={control}
                onClick={() => move(i, i + delta, control)}
              >
                {delta < 0 ? <IconArrowUp size={16} /> : <IconArrowDown size={16} />}
              </ActionIcon>
            );
          };
          return (
            <Paper key={key} component="li" variant="row" px="sm" py="xs" data-testid="seed-row">
              <Group wrap="nowrap" gap="sm">
                <NativeSelect
                  w={72}
                  flex="none"
                  aria-label={tx('Seed of {name}', { name })}
                  disabled={disabled}
                  data-seed-control={`${key}:n`}
                  value={String(i + 1)}
                  onChange={(e) => move(i, Number(e.currentTarget.value) - 1, `${key}:n`)}
                  data={entries.map((_, n) => String(n + 1))}
                />
                <Stack gap={4} flex={1} miw={0}>
                  <Text size="sm" fw={600} style={{ overflowWrap: 'anywhere' }}>
                    {name}
                  </Text>
                  <Origin entry={entry} />
                  <Group gap={6}>
                    <Text size="xs" c="dimmed" style={{ overflowWrap: 'anywhere' }}>
                      {opponent === undefined
                        ? tx('Bye in the first round')
                        : tx('First match: seed {n}, {name}', {
                            n: opponent + 1,
                            name: entryName(entries[opponent]!),
                          })}
                    </Text>
                    {clash && (
                      <StatusBadge size="xs" tone="warning">
                        {tx('Same group')}
                      </StatusBadge>
                    )}
                  </Group>
                </Stack>
                <Group gap={4} wrap="nowrap">
                  {arrow(-1)}
                  {arrow(1)}
                </Group>
              </Group>
            </Paper>
          );
        })}
      </Stack>
    </Stack>
  );
}
