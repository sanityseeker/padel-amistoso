import type { ReactNode } from 'react';
import {
  Badge,
  Group,
  Loader,
  Paper,
  SimpleGrid,
  Stack,
  Table,
  Text,
  VisuallyHidden,
} from '@mantine/core';
import { useDebouncedValue } from '@mantine/hooks';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { IconArrowDown, IconArrowsExchange, IconArrowUp } from '@tabler/icons-react';
import { api } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import { Notice } from '../../ui';
import { MEXICANO_DEFAULTS, type MexicanoOptions } from './MexicanoOptions';
import {
  EVENT_DEFAULTS,
  EXAMPLE_POINTS,
  formatNumber,
  LONGEST_REST_CYCLE,
  restPlan,
  restsEach,
  suggestedValues,
  type Knobs,
  type SetupContext,
  type SituationId,
} from './situations';

// The same evening played with the usual and with the suggested values, side by side.

/** POST /api/explain/mexicano (backend/tournaments/mexicano/example.py). */
interface Example {
  standings: { player: string; total: number; wins: number; rank: number }[];
  sample: {
    team1: string[];
    team2: string[];
    score: [number, number];
    credits: Record<string, { final: number }>;
  };
  next_round: { matches: { team1: string[]; team2: string[]; partner_gap: number }[] };
}

const SAMPLE_SCORE = [18, 14];

function useExample(options: MexicanoOptions, enabled: boolean) {
  const body = {
    ...options,
    skill_gap: options.skill_gap === '' ? null : options.skill_gap,
    sample_score: SAMPLE_SCORE,
  };
  return useQuery({
    queryKey: ['admin', 'explain-mexicano', body],
    queryFn: ({ signal }) =>
      api<Example>('/explain/mexicano', { method: 'POST', body: JSON.stringify(body), signal }),
    enabled,
    // The previous result stays on screen while a dragged slider asks for the next one.
    placeholderData: keepPreviousData,
    staleTime: Infinity,
    retry: false,
  });
}

function Columns({ usual, suggested }: { usual: ReactNode; suggested: ReactNode }) {
  return (
    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
      {[
        { title: tx('Usual'), body: usual, id: 'usual' },
        { title: tx('Suggested'), body: suggested, id: 'suggested' },
      ].map((column) => (
        <Paper key={column.id} withBorder p="sm" data-testid={`example-${column.id}`}>
          <Stack gap="xs">
            <Text fw={700} size="sm">
              {column.title}
            </Text>
            {column.body}
          </Stack>
        </Paper>
      ))}
    </SimpleGrid>
  );
}

function ChangedBadge({ children, icon }: { children: ReactNode; icon?: ReactNode }) {
  return (
    <Badge variant="light" size="sm" leftSection={icon} style={{ flexShrink: 0 }}>
      {children}
    </Badge>
  );
}

function Matches({ example, usual }: { example: Example; usual?: Example }) {
  const key = (m: Example['next_round']['matches'][number]) =>
    [m.team1, m.team2]
      .map((team) => [...team].sort().join('+'))
      .sort()
      .join('|');
  const usualKeys = new Set(usual?.next_round.matches.map(key));
  return (
    <Stack gap="sm">
      {example.next_round.matches.map((match) => (
        <Stack key={key(match)} gap={2}>
          <Group justify="space-between" gap="xs" wrap="nowrap" align="flex-start">
            <Text size="sm">
              {match.team1.join(' + ')}
              <br />
              {match.team2.join(' + ')}
            </Text>
            {usual && !usualKeys.has(key(match)) && (
              <ChangedBadge icon={<IconArrowsExchange size={12} aria-hidden />}>
                {tx('Changed')}
              </ChangedBadge>
            )}
          </Group>
          <Text size="xs" c="dimmed">
            {tx('Partner difference: {n}', { n: formatNumber(Math.round(match.partner_gap)) })}
          </Text>
        </Stack>
      ))}
    </Stack>
  );
}

function Standings({ example, usual }: { example: Example; usual?: Example }) {
  const before = new Map(usual?.standings.map((row) => [row.player, row.rank]));
  return (
    <Table verticalSpacing={2} horizontalSpacing={4} fz="sm">
      <Table.Thead>
        <Table.Tr>
          <Table.Th w={28}>#</Table.Th>
          <Table.Th>{tx('Player')}</Table.Th>
          <Table.Th ta="right">{tx('Pts')}</Table.Th>
          <Table.Th ta="right">{tx('Wins')}</Table.Th>
        </Table.Tr>
      </Table.Thead>
      <Table.Tbody>
        {example.standings.map((row) => {
          const was = before.get(row.player);
          return (
            <Table.Tr key={row.player}>
              <Table.Td>{row.rank}</Table.Td>
              <Table.Td>
                <Group gap={4} wrap="nowrap">
                  {row.player}
                  {was !== undefined && was > row.rank && (
                    <IconArrowUp size={14} role="img" aria-label={tx('Moved up')} />
                  )}
                  {was !== undefined && was < row.rank && (
                    <IconArrowDown size={14} role="img" aria-label={tx('Moved down')} />
                  )}
                </Group>
              </Table.Td>
              <Table.Td ta="right">{row.total}</Table.Td>
              <Table.Td ta="right">{row.wins}</Table.Td>
            </Table.Tr>
          );
        })}
      </Table.Tbody>
    </Table>
  );
}

function Credits({ example, usual }: { example: Example; usual?: Example }) {
  return (
    <Stack gap={4}>
      {Object.entries(example.sample.credits).map(([player, credit]) => {
        const difference = usual ? credit.final - (usual.sample.credits[player]?.final ?? 0) : 0;
        return (
          <Group key={player} justify="space-between" gap="xs" wrap="nowrap">
            <Text size="sm">{player}</Text>
            <Group gap="xs" wrap="nowrap">
              {!!difference && (
                <ChangedBadge>{`${difference > 0 ? '+' : ''}${difference}`}</ChangedBadge>
              )}
              <Text size="sm" fw={600}>
                {tx('{n} points', { n: credit.final })}
              </Text>
            </Group>
          </Group>
        );
      })}
    </Stack>
  );
}

/** How often each entry rests, without asking the server. */
function Rests({ context, fixedTeams }: { context: SetupContext; fixedTeams: boolean }) {
  const plan = restPlan(context, fixedTeams);
  if (plan.kind === 'missing')
    return (
      <Notice tone="info">
        {plan.missingPlayers && plan.missingCourts
          ? tx('Enter the players and a court first.')
          : plan.missingPlayers
            ? tx('Enter the players first.')
            : tx('Add a court first.')}
      </Notice>
    );
  if (plan.kind === 'none') return <Text size="sm">{tx('No player rests.')}</Text>;
  if (plan.kind === 'uneven')
    return (
      <Text size="sm">
        {tx('Equal rests need more than {n} rounds. The table uses average points.', {
          n: LONGEST_REST_CYCLE,
        })}
      </Text>
    );
  const column = (rounds: number) => (
    <>
      <Text size="sm" fw={600}>
        {tx('Rounds: {n}', { n: rounds })}
      </Text>
      <Text size="sm">
        {fixedTeams
          ? tx('Rests for each team: {n}', {
              n: restsEach(rounds, plan.resting, context.players),
            })
          : tx('Rests for each player: {n}', {
              n: restsEach(rounds, plan.resting, context.players),
            })}
      </Text>
    </>
  );
  return (
    <Stack gap="xs">
      {!!context.rounds && (
        <Columns usual={column(EVENT_DEFAULTS.rounds)} suggested={column(plan.rounds)} />
      )}
      <Text size="sm">{tx('Rests are equal after every {n} rounds.', { n: plan.cycle })}</Text>
    </Stack>
  );
}

/** Whether the server's example shows this situation. It uses single players, so it cannot show how
 *  fixed teams are paired. */
export const simulates = (situation: SituationId, fixedTeams: boolean) =>
  situation === 'winning' || situation === 'tough' || (situation === 'social' && !fixedTeams);

export function ExampleEvening({
  situation,
  knobs,
  context,
  fixedTeams,
}: {
  situation: SituationId;
  knobs: Knobs;
  context: SetupContext;
  fixedTeams: boolean;
}) {
  useLocale();
  const [settled] = useDebouncedValue(knobs, 150);
  const rolling = !context.rounds;
  const values = suggestedValues(situation, settled, {
    points: EXAMPLE_POINTS,
    fixedTeams,
    rolling,
  });
  const { rounds: _rounds, points: _points, ...options } = values;
  const pairing = situation === 'social';
  const simulated = simulates(situation, fixedTeams);
  const usual = useExample(MEXICANO_DEFAULTS, simulated);
  const suggested = useExample({ ...MEXICANO_DEFAULTS, ...options }, simulated);

  if (situation === 'many') return <Rests context={context} fixedTeams={fixedTeams} />;

  if (!simulated)
    return situation === 'short' && rolling ? (
      <Text size="sm">{tx('Stop after {n} rounds.', { n: knobs.rounds! })}</Text>
    ) : null;

  if (usual.isError || suggested.isError)
    return (
      <Notice tone="warning">
        {tx('The example is not available. You can still use the suggested values.')}
      </Notice>
    );

  const view = (example: Example, compare?: Example) =>
    pairing ? (
      <Matches example={example} usual={compare} />
    ) : situation === 'winning' ? (
      <Standings example={example} usual={compare} />
    ) : (
      <Credits example={example} usual={compare} />
    );

  const a = usual.data;
  const b = suggested.data;
  if (!a || !b) return <Loader size="sm" aria-label={tx('Loading')} />;

  const rank = (example: Example, player: string) =>
    example.standings.find((row) => row.player === player)!;
  const elenaPassedBeto =
    situation === 'winning' &&
    rank(b, 'Elena').wins > rank(b, 'Beto').wins &&
    rank(b, 'Elena').rank < rank(b, 'Beto').rank &&
    rank(a, 'Elena').rank > rank(a, 'Beto').rank;
  const widest = (example: Example) =>
    formatNumber(Math.round(Math.max(...example.next_round.matches.map((m) => m.partner_gap))));
  // One short sentence for screen readers instead of the whole table.
  const summary = pairing
    ? tx('Largest partner difference: {a} usual, {b} suggested.', { a: widest(a), b: widest(b) })
    : situation === 'winning'
      ? tx('First place: {a} usual, {b} suggested.', {
          a: a.standings[0]!.player,
          b: b.standings[0]!.player,
        })
      : tx('Gala: {a} points usual, {b} suggested.', {
          a: a.sample.credits.Gala!.final,
          b: b.sample.credits.Gala!.final,
        });

  return (
    <Stack gap="xs" aria-busy={suggested.isFetching}>
      {situation === 'tough' && (
        <Text size="sm">
          {tx('{a} beat {b} {score}.', {
            a: b.sample.team1.join(' + '),
            b: b.sample.team2.join(' + '),
            score: b.sample.score.join('–'),
          })}
        </Text>
      )}
      <Columns usual={view(a)} suggested={view(b, a)} />
      {elenaPassedBeto && (
        <Text size="sm">{tx('Elena has more wins and now ranks above Beto.')}</Text>
      )}
      <VisuallyHidden role="status">{summary}</VisuallyHidden>
    </Stack>
  );
}
