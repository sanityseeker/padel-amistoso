import { Anchor, Paper, Title } from '@mantine/core';
import { useQueries } from '@tanstack/react-query';
import { t as tx, useLocale } from '../../../i18n';
import { DataTable } from '../../../ui';
import { usePlayerSpace } from '../context';
import type { Sport } from '../stats';
import { isMe, leaderboardQuery } from './Leaderboard';

// The player's clubs side by side: rating, place and record in each. A tap on a club shows the whole
// page for it. Only with two clubs or more; a club subdomain shows its own club only.
export function ClubStats({ sport }: { sport: Sport }) {
  useLocale();
  const { space, scope, scopeOptions, liveEntries, clubEntries, setScope } = usePlayerSpace();
  const clubs = clubEntries ? [] : scopeOptions.filter((o) => o.value.startsWith('club:'));
  const boards = useQueries({
    queries: clubs.map((c) => leaderboardQuery(`?club_id=${encodeURIComponent(c.value.slice(5))}`)),
  });
  if (clubs.length < 2) return null;
  const rows = clubs.map((club, i) => {
    const me = boards[i]?.data?.[sport].find((r) => isMe(r, space.profile));
    const played = liveEntries.filter(
      (e) => `club:${e.club_id}` === club.value && (e.sport || 'padel') === sport,
    );
    const sum = (key: 'wins' | 'losses') => played.reduce((n, e) => n + (e[key] || 0), 0);
    return { ...club, me, wins: sum('wins'), losses: sum('losses') };
  });
  return (
    <Paper p="lg" data-testid="club-stats">
      <Title order={3} mb="md">
        {tx('My clubs')}
      </Title>
      <DataTable
        rows={rows}
        rowKey={(r) => r.value}
        columns={[
          {
            key: 'club',
            label: tx('Club'),
            cell: (r) =>
              r.value === scope ? (
                <b>{r.label}</b>
              ) : (
                <Anchor
                  component="button"
                  type="button"
                  ta="start"
                  onClick={() => setScope(r.value)}
                >
                  {r.label}
                </Anchor>
              ),
          },
          {
            key: 'elo',
            label: 'ELO',
            kind: 'num',
            chars: 4,
            bold: true,
            cell: (r) => (r.me ? Math.round(r.me.elo) : '-'),
          },
          {
            key: 'place',
            label: tx('Place'),
            kind: 'num',
            chars: 4,
            cell: (r) => (r.me ? `#${r.me.rank}` : '-'),
          },
          {
            key: 'record',
            label: tx('W–L'),
            title: tx('Wins and losses'),
            kind: 'num',
            chars: 5,
            cell: (r) => `${r.wins}–${r.losses}`,
          },
        ]}
      />
    </Paper>
  );
}
