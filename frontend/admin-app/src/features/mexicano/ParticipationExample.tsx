import { Badge, Group, Loader, Stack, Table, Text } from '@mantine/core';
import { useDebouncedValue } from '@mantine/hooks';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { api } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import { InfoHeading, Notice } from '../../ui';
import { formatNumber } from './situations';

// A made-up table where the strongest player missed most rounds, ranked by the server with the
// league's own rule.

/** POST /api/explain/league/participation. */
interface Example {
  rounds: number;
  absent: string;
  rows: {
    rank: number;
    player: string;
    matches: number;
    points_per_match: number;
    qualified: boolean;
  }[];
}

export default function ParticipationExample({ minimum }: { minimum: number }) {
  useLocale();
  const [settled] = useDebouncedValue(Math.min(100, Math.max(0, Math.round(minimum))), 300);
  const example = useQuery({
    queryKey: ['admin', 'explain-participation', settled],
    queryFn: ({ signal }) =>
      api<Example>('/explain/league/participation', {
        method: 'POST',
        body: JSON.stringify({ min_participation_pct: settled }),
        signal,
      }),
    placeholderData: keepPreviousData,
    staleTime: Infinity,
    retry: false,
  });
  const data = example.data;
  return (
    <Stack gap={4} data-testid="participation-example" aria-busy={example.isFetching}>
      <InfoHeading title={tx('Example')} topic={tx('Minimum participation (%)')}>
        {tx(
          'This is a made-up league. Points per match decide the order. A player below the minimum ranks after the others.',
        )}
      </InfoHeading>
      {example.isError && !data ? (
        <Notice tone="warning">{tx('The example is not available. Try again in a moment.')}</Notice>
      ) : !data ? (
        <Loader size="sm" aria-label={tx('Loading')} />
      ) : (
        <Table verticalSpacing={2} horizontalSpacing={4} fz="sm">
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={28}>#</Table.Th>
              <Table.Th>{tx('Player')}</Table.Th>
              <Table.Th ta="right">{tx('Matches')}</Table.Th>
              <Table.Th ta="right">{tx('Pts/M')}</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {data.rows.map((row) => (
              <Table.Tr key={row.player} fw={row.player === data.absent ? 700 : undefined}>
                <Table.Td>{row.rank}</Table.Td>
                <Table.Td>
                  <Group gap={6}>
                    <Text span size="sm" inherit>
                      {row.player}
                    </Text>
                    {!row.qualified && (
                      <Badge variant="light" color="yellow" size="sm">
                        {tx('Too few matches')}
                      </Badge>
                    )}
                  </Group>
                </Table.Td>
                <Table.Td ta="right">{row.matches}</Table.Td>
                <Table.Td ta="right">{formatNumber(row.points_per_match)}</Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
    </Stack>
  );
}
