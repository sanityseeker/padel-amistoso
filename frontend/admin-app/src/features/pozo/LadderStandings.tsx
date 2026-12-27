// The table of a Pozo: the place is the court, so there are no points to add up. Partners share one.
import { Table, Text, UnstyledButton, VisuallyHidden } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import classes from './Ladder.module.css';
import { courtsText, type LadderRow, type PozoStatus } from './model';

export function LadderStandings({
  status,
  onSelect,
  highlightId,
  tv = false,
}: {
  status: PozoStatus;
  onSelect: (playerId: string) => void;
  /** The signed-in entry's row is marked. */
  highlightId?: string;
  /** The spectator screen: type that grows with the screen. */
  tv?: boolean;
}) {
  useLocale();
  // Until a round is complete every entry shares place 1.
  const ranked = status.leaderboard.some((r) => (r.rank ?? 1) > 1);
  const court = (row: LadderRow) =>
    row.removed
      ? tx('Left')
      : (row.court ?? (status.resting.includes(row.player_id) ? tx('Rest') : '—'));
  return (
    <Table
      verticalSpacing="xs"
      horizontalSpacing={6}
      data-testid="ladder-standings"
      fz={tv ? 'var(--fs-tv-md)' : undefined}
    >
      <Table.Thead>
        <Table.Tr>
          <Table.Th w="2rem">#</Table.Th>
          <Table.Th>
            {status.team_roster && Object.keys(status.team_roster).length
              ? tx('Team')
              : tx('Player')}
          </Table.Th>
          <Table.Th ta="right">{tx('Court')}</Table.Th>
          <Table.Th ta="right" title={tx('Wins and losses')}>
            {tx('W–L')}
          </Table.Th>
        </Table.Tr>
      </Table.Thead>
      <Table.Tbody>
        {status.leaderboard.map((row) => (
          <Table.Tr
            key={row.player_id}
            data-testid="ladder-row"
            data-self={row.player_id === highlightId ? '' : undefined}
            bg={row.player_id === highlightId ? 'var(--mantine-primary-color-light)' : undefined}
          >
            <Table.Td>{ranked && row.rank ? row.rank : '—'}</Table.Td>
            <Table.Td className={classes.card}>
              <UnstyledButton onClick={() => onSelect(row.player_id)}>
                <Text
                  fw={600}
                  size={tv ? 'tv' : 'sm'}
                  td={row.removed ? 'line-through' : undefined}
                >
                  {row.player}
                </Text>
              </UnstyledButton>
              {row.path.length > 0 && (
                <Text size={tv ? 'tv' : 'sm'} c="dimmed" data-testid="court-path">
                  <VisuallyHidden>{`${tx('Courts')}: `}</VisuallyHidden>
                  {courtsText(row.path.map((s) => s.position))}
                </Text>
              )}
            </Table.Td>
            <Table.Td ta="right" className={classes.card} data-testid="ladder-court">
              {court(row)}
            </Table.Td>
            <Table.Td ta="right" style={{ whiteSpace: 'nowrap' }}>
              {row.wins}–{row.losses ?? 0}
            </Table.Td>
          </Table.Tr>
        ))}
      </Table.Tbody>
    </Table>
  );
}
