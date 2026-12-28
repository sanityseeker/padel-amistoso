import { ActionIcon, Button, Group, Select, SimpleGrid, Stack } from '@mantine/core';
import { IconPlus, IconX } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { InfoHeading } from '../../ui/InfoHeading';
import { newTeam, type Team } from './rules';

// Partners for round 1 of a Pozo with individual entry. Players left out are paired by the draw.
export function StartingPairs({
  pairs,
  onChange,
  pool,
  signedUp = [],
}: {
  pairs: Team[];
  onChange: (pairs: Team[]) => void;
  /** The players who can be paired. */
  pool: string[];
  /** Confirmed partner pairs of a lobby. */
  signedUp?: [string, string][];
}) {
  useLocale();
  const taken = new Set(pairs.flatMap((pair) => pair.members).filter(Boolean));
  const offered = signedUp.filter((pair) => pair.every((n) => pool.includes(n) && !taken.has(n)));
  return (
    <Stack gap="xs" data-testid="starting-pairs">
      <InfoHeading title={tx('Starting pairs')}>
        {tx(
          'These players are partners in round 1. The draw finds a partner for everyone else. Later, partners change as you set in the options.',
        )}
      </InfoHeading>
      {pairs.map((pair, index) => (
        <Group key={pair.id} gap="xs" wrap="nowrap">
          <SimpleGrid cols={2} spacing="xs" flex={1} miw={0}>
            {pair.members.map((member, slot) => (
              <Select
                key={slot}
                aria-label={tx('Pair {n}, player {p}', { n: index + 1, p: slot + 1 })}
                placeholder={tx('Player {n}', { n: slot + 1 })}
                searchable
                clearable
                data={pool.map((name) => ({
                  value: name,
                  label: name,
                  disabled: taken.has(name) && name !== member,
                }))}
                value={member || null}
                onChange={(value) =>
                  onChange(
                    pairs.map((p) =>
                      p.id === pair.id
                        ? {
                            ...p,
                            members: p.members.map((m, i) => (i === slot ? (value ?? '') : m)),
                          }
                        : p,
                    ),
                  )
                }
              />
            ))}
          </SimpleGrid>
          <ActionIcon
            aria-label={tx('Remove pair {n}', { n: index + 1 })}
            onClick={() => onChange(pairs.filter((p) => p.id !== pair.id))}
          >
            <IconX size={16} />
          </ActionIcon>
        </Group>
      ))}
      <Group gap="xs">
        <Button
          variant="light"
          leftSection={<IconPlus size={16} />}
          disabled={(pairs.length + 1) * 2 > pool.length}
          onClick={() => onChange([...pairs, newTeam()])}
        >
          {tx('Add pair')}
        </Button>
        {offered.length > 0 && (
          <Button
            variant="default"
            onClick={() => onChange([...pairs, ...offered.map((pair) => newTeam([...pair]))])}
          >
            {tx('Add pairs from sign-up')}
          </Button>
        )}
      </Group>
    </Stack>
  );
}
