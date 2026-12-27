// The table of a Pozo: the place is the court, so there are no points to add up. Partners share one.
import { Table, Text, UnstyledButton, VisuallyHidden } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import classes from './Ladder.module.css';
import type { LadderRow, PozoStatus } from './model';

/** Courts of the rounds played, oldest first; a rest is a dash. */
const pathText = (row: LadderRow) => row.path.map((s) => s.position ?? '–').join(' › ');

export function LadderStandings({
  status,
  onSelect,
}: {
  status: PozoStatus;
  onSelect: (playerId: string) => void;
}) {
  useLocale();
  // Before the first result every entry would share place 1.
  const ranked = status.leaderboard.some((r) => r.wins + (r.losses ?? 0) > 0);
  const court = (row: LadderRow) =>
    row.removed ? tx('Left') : (row.position ?? (status.current_round ? tx('Rest') : '—'));
  return (
    <Table verticalSpacing="xs" horizontalSpacing={6} data-testid="ladder-standings">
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
          <Table.Tr key={row.player_id} data-testid="ladder-row">
            <Table.Td>{ranked && row.rank ? row.rank : '—'}</Table.Td>
            <Table.Td className={classes.card}>
              <UnstyledButton onClick={() => onSelect(row.player_id)}>
                <Text fw={600} size="sm" td={row.removed ? 'line-through' : undefined}>
                  {row.player}
                </Text>
              </UnstyledButton>
              {row.path.length > 0 && (
                <Text size="sm" c="dimmed" data-testid="court-path">
                  <VisuallyHidden>{`${tx('Courts')}: `}</VisuallyHidden>
                  {pathText(row)}
                </Text>
              )}
            </Table.Td>
            <Table.Td ta="right">{court(row)}</Table.Td>
            <Table.Td ta="right" style={{ whiteSpace: 'nowrap' }}>
              {row.wins}–{row.losses ?? 0}
            </Table.Td>
          </Table.Tr>
        ))}
      </Table.Tbody>
    </Table>
  );
}
