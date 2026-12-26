import { useRef } from 'react';
import {
  Badge,
  Button,
  Group,
  Loader,
  NumberInput,
  SimpleGrid,
  Stack,
  Table,
  Text,
  VisuallyHidden,
} from '@mantine/core';
import { useDebouncedValue } from '@mantine/hooks';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { api, ApiError } from '../../api';
import { localeTag, t as tx, useLocale } from '../../i18n';
import { InfoHeading, Notice, StatTile } from '../../ui';

// A made-up league on the real pairing engine: what the pairing balance does to rematches and to
// the levels of the opponents. Its size is the organizer's to change; the form never follows it.

/** POST /api/explain/league (backend/tournaments/mexicano/league_example.py). */
interface Example {
  players: number;
  rounds: number;
  leagues: number;
  rematches: number;
  level_difference: number;
  player: string;
  player_level: number;
  season: {
    round: number;
    opponent: string | null;
    opponent_level: number | null;
    rematch: boolean;
  }[];
}

const PLAYERS = { min: 6, max: 32 };
const ROUNDS = { min: 2, max: 16 };
const QUICK = [
  { players: 8, rounds: 6 },
  { players: 16, rounds: 8 },
  { players: 24, rounds: 8 },
];

/** The inputs as typed: a field can be empty or out of range for a moment. */
export interface ExampleSize {
  players: number | string;
  rounds: number | string;
}

/** An average, always with one decimal. */
const average = (value: number) =>
  value.toLocaleString(localeTag(), { minimumFractionDigits: 1, maximumFractionDigits: 1 });

const clamp = (value: number, { min, max }: { min: number; max: number }) =>
  Math.min(max, Math.max(min, value));

/** The organizer's own league, or the smallest quick choice while it is not known. */
export const startingSize = (players: number, rounds: number): ExampleSize =>
  players && rounds
    ? { players: clamp(players, PLAYERS), rounds: clamp(rounds, ROUNDS) }
    : QUICK[0]!;

const valid = (value: number | string, { min, max }: { min: number; max: number }) =>
  typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max;

function useExample(players: number | string, rounds: number | string, closeness: number) {
  const complete = valid(players, PLAYERS) && valid(rounds, ROUNDS);
  const wanted = complete
    ? JSON.stringify({ players, rounds, pairing_closeness: closeness })
    : null;
  const [body] = useDebouncedValue(wanted, 300);
  const query = useQuery({
    queryKey: ['admin', 'explain-league', body],
    queryFn: ({ signal }) =>
      api<Example>('/explain/league', { method: 'POST', body: body!, signal }),
    enabled: body !== null,
    placeholderData: keepPreviousData,
    staleTime: Infinity,
    retry: false,
  });
  // A refused request (too many of them) must not take the last example off the screen.
  const last = useRef<Example | undefined>(undefined);
  if (query.data) last.current = query.data;
  return { ...query, shown: query.data ?? last.current };
}

export function LeagueExample({
  closeness,
  size,
  onSize,
  teams,
}: {
  closeness: number;
  size: ExampleSize;
  onSize: (size: ExampleSize) => void;
  /** The sides are teams. */
  teams: boolean;
}) {
  useLocale();
  const example = useExample(size.players, size.rounds, closeness);
  const data = example.shown;
  // The last round in which every side can still have a new opponent.
  const lastNew = data ? data.players - (data.players % 2 ? 0 : 1) : 0;
  const range = ({ min, max }: { min: number; max: number }, value: number | string) =>
    value === '' || valid(value, { min, max })
      ? undefined
      : tx('From {min} to {max}', { min, max });

  return (
    <Stack gap="sm" data-testid="league-example" aria-busy={example.isFetching}>
      <InfoHeading title={tx('Example')}>
        {tx(
          'These are made-up leagues. Level 1 is the strongest. The level difference is the average difference between the levels of two opponents. Your league gives different numbers.',
        )}
      </InfoHeading>
      <Group gap="xs">
        {QUICK.map((choice) => {
          const active = choice.players === size.players && choice.rounds === size.rounds;
          return (
            <Button
              key={choice.players}
              type="button"
              size="compact-md"
              variant={active ? 'filled' : 'default'}
              aria-pressed={active}
              onClick={() => onSize(choice)}
            >
              {teams
                ? tx('{players} teams, {rounds} rounds', { ...choice })
                : tx('{players} players, {rounds} rounds', { ...choice })}
            </Button>
          );
        })}
      </Group>
      <SimpleGrid cols={2} spacing="sm">
        <NumberInput
          label={teams ? tx('Teams') : tx('Players')}
          {...PLAYERS}
          allowDecimal={false}
          allowNegative={false}
          value={size.players}
          error={range(PLAYERS, size.players)}
          onChange={(v) => onSize({ ...size, players: v })}
        />
        <NumberInput
          label={tx('Rounds')}
          {...ROUNDS}
          allowDecimal={false}
          allowNegative={false}
          value={size.rounds}
          error={range(ROUNDS, size.rounds)}
          onChange={(v) => onSize({ ...size, rounds: v })}
        />
      </SimpleGrid>
      {example.isError && (
        <Notice tone="warning">
          {example.error instanceof ApiError && example.error.status === 429
            ? tx('Too many example requests. Try again in a moment.')
            : tx('The example is not available. You can still use the suggested values.')}
        </Notice>
      )}
      {!data && !example.isError && <Loader size="sm" aria-label={tx('Loading')} />}
      {data && (
        <>
          <Group justify="space-between" align="flex-start">
            <SimpleGrid cols={2} spacing="sm" style={{ flex: 1 }}>
              <StatTile
                testId="example-rematches"
                label={tx('Rematches')}
                value={average(data.rematches)}
              />
              <StatTile
                testId="example-difference"
                label={tx('Level difference')}
                value={average(data.level_difference)}
              />
            </SimpleGrid>
            {example.isFetching && <Loader size="xs" aria-label={tx('Loading')} />}
          </Group>
          <Text size="xs" c="dimmed">
            {tx('Average of {n} simulated leagues', { n: data.leagues })}
          </Text>
          {data.rounds > lastNew && (
            <Text size="sm">
              {teams
                ? tx('With {n} teams, rematches start after round {round}.', {
                    n: data.players,
                    round: lastNew,
                  })
                : tx('With {n} players, rematches start after round {round}.', {
                    n: data.players,
                    round: lastNew,
                  })}
            </Text>
          )}
          <Stack gap={4}>
            <Text variant="eyebrow" component="h4">
              {teams
                ? tx('One team in one of these leagues')
                : tx('One player in one of these leagues')}
            </Text>
            <Text size="sm" fw={600}>
              {tx('{name}, level {level}', { name: data.player, level: data.player_level })}
            </Text>
            <Table verticalSpacing={2} horizontalSpacing={4} fz="sm" data-testid="example-season">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>{tx('Round')}</Table.Th>
                  <Table.Th>{tx('Opponent')}</Table.Th>
                  <Table.Th ta="right">{tx('Level')}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {data.season.map((row) => (
                  <Table.Tr key={row.round}>
                    <Table.Td>{row.round}</Table.Td>
                    <Table.Td>
                      {row.opponent === null ? (
                        <Text span size="sm" c="dimmed">
                          {tx('No match: rest')}
                        </Text>
                      ) : (
                        <Group gap={6}>
                          {row.opponent}
                          {row.rematch && (
                            <Badge variant="light" color="yellow" size="sm">
                              {tx('Rematch')}
                            </Badge>
                          )}
                        </Group>
                      )}
                    </Table.Td>
                    <Table.Td ta="right">{row.opponent_level}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Stack>
          {/* One short sentence for screen readers instead of the whole table. */}
          <VisuallyHidden role="status">
            {tx('Rematches: {a}. Level difference: {b}.', {
              a: average(data.rematches),
              b: average(data.level_difference),
            })}
          </VisuallyHidden>
        </>
      )}
    </Stack>
  );
}
