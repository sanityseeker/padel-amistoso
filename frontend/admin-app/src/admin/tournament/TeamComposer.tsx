import { Button, Group, NativeSelect, Stack, Switch, Text } from '@mantine/core';
import { IconX } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { InfoHeading } from '../../ui';

/** Pairs the pool in its order: first with second, third with fourth. */
export function autoPairs(ids: string[]): string[][] {
  const out: string[][] = [];
  for (let i = 0; i + 1 < ids.length; i += 2) out.push([ids[i]!, ids[i + 1]!]);
  return out;
}

// "Compose teams by hand": choose both players of every play-off pair. `teams` is null while off.
export function TeamComposer({
  teams,
  onChange,
  pool,
  description,
}: {
  teams: string[][] | null;
  onChange: (next: string[][] | null) => void;
  pool: { id: string; name: string }[];
  description: string;
}) {
  useLocale();
  const auto = () => onChange(autoPairs(pool.map((p) => p.id)));
  const taken = new Set(teams?.flat().filter(Boolean));
  return (
    <Stack gap="xs">
      <Group gap="sm">
        <Switch
          aria-label={tx('Compose teams by hand')}
          checked={!!teams}
          onChange={(e) => (e.currentTarget.checked ? auto() : onChange(null))}
        />
        <InfoHeading title={tx('Compose teams by hand')}>{description}</InfoHeading>
      </Group>
      {teams && (
        <Stack gap={6}>
          {teams.map((team, ti) => (
            <Group key={ti} gap="xs" wrap="nowrap">
              <Text size="sm" w={60}>
                {tx('Team {n}', { n: ti + 1 })}
              </Text>
              {[0, 1].map((slot) => (
                <NativeSelect
                  key={slot}
                  flex={1}
                  aria-label={tx('Team {n}, player {p}', { n: ti + 1, p: slot + 1 })}
                  value={team[slot] ?? ''}
                  onChange={(e) => {
                    const id = e.currentTarget.value;
                    onChange(
                      teams.map((t, i) => (i === ti ? t.map((v, j) => (j === slot ? id : v)) : t)),
                    );
                  }}
                  data={[
                    { value: '', label: '—' },
                    ...pool.map((p) => ({
                      value: p.id,
                      label: p.name,
                      disabled: taken.has(p.id) && team[slot] !== p.id,
                    })),
                  ]}
                />
              ))}
              <Button
                variant="subtle"
                color="red"
                size="compact-sm"
                aria-label={tx('Remove team {n}', { n: ti + 1 })}
                onClick={() => onChange(teams.filter((_, i) => i !== ti))}
              >
                <IconX size={14} />
              </Button>
            </Group>
          ))}
          <Group gap="xs">
            <Button
              variant="light"
              size="compact-md"
              onClick={() => onChange([...teams, ['', '']])}
            >
              {tx('Add team')}
            </Button>
            <Button variant="default" size="compact-md" onClick={auto}>
              {tx('Auto-pair')}
            </Button>
          </Group>
        </Stack>
      )}
    </Stack>
  );
}
