import { lazy, Suspense, useCallback, useState } from 'react';
import { Group, Paper, SimpleGrid, Skeleton, Stack, Text, Title, useMatches } from '@mantine/core';
import { t as tx, useLocale } from '../../../i18n';
import { EmptyState, HistoryLimit, PageHeader, useHistoryLimit } from '../../../ui';
import { CareerStats } from '../components/CareerStats';
import { ClubStats } from '../components/ClubStats';
import { FormGuide } from '../components/FormGuide';
import { EloInfoButton } from '../../info/EloInfo';
import { Leaderboard } from '../components/Leaderboard';
import { ResultRow, scoreOf } from '../components/ResultRow';
import { usePlayerSpace } from '../context';
import { eloOf, formOf, historyOf, matchHistoryOf, opponentsOf, trendLineOf } from '../stats';
import { PlayerCardModal, playerCardSource } from '../../playercard';

const EloChart = lazy(() => import('../charts/EloChart'));

// Stats: the ELO chart, career statistics, the player's clubs side by side, recent results and the
// full leaderboard of the chosen scope. One sport at a time.
export default function Ratings() {
  const gap = useMatches({ base: 'md', sm: 'xl' });
  const locale = useLocale();
  const { space, scope, scopeQuery, sport } = usePlayerSpace();
  const history = historyOf(space, sport);
  const [choice, setChoice] = useHistoryLimit();
  // The Hub already holds its latest 50 rating changes (the chart's); "All" shows those.
  const shown = choice === 'all' ? Infinity : Number(choice);
  const recent = history.slice().reverse();
  // The trend line and its change count rated matches only: a manual club rating is a starting
  // value, not a result (the Recent results list still shows it).
  const trend = matchHistoryOf(space, sport);
  // The line is the first match's starting rating plus each match's change, so it never mixes the
  // stored ratings of tournaments that ran side by side; its end and its rise always agree.
  const line = trendLineOf(trend);
  const now = line.length ? line[line.length - 1] : 0;
  const change = Math.round(now - (line[0] ?? 0));
  const visible = recent.slice(0, shown);
  // A tap on a name in a result opens that player's card from that event (it can widen to its scope).
  const [card, setCard] = useState<{ tid: string; playerId: string } | null>(null);
  const closeCard = useCallback(() => setCard(null), []);
  return (
    <Stack gap={gap}>
      <PageHeader
        title={tx('Stats')}
        // The Hub navigation (sidebar, tabs or bottom tabs) shows this name.
        named
        dense
        actions={
          <EloInfoButton
            start={{
              rating: Math.round(eloOf(space, sport) ?? 1000),
              matches:
                sport === 'padel'
                  ? space.profile.elo_padel_matches
                  : space.profile.elo_tennis_matches,
              sport,
            }}
          />
        }
      />
      <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="xl" style={{ alignItems: 'start' }}>
        <Stack gap="xl">
          {trend.length > 0 ? (
            <Paper p="lg">
              <Group justify="space-between" align="flex-start" mb="sm">
                <Stack gap={2}>
                  <Title order={3}>{tx('Recent rating trend')}</Title>
                  {/* The line's end value: where the rating is now and how far it moved. */}
                  <Group gap={8} align="baseline" data-testid="rating-trend-now">
                    <Text fw={700} size="lg" ff="var(--font-display)">
                      {Math.round(now)}
                    </Text>
                    <Text size="sm" fw={650} c={change >= 0 ? 'success' : 'danger'}>
                      {change > 0 ? '+' : ''}
                      {change}
                    </Text>
                    <Text size="xs" c="dimmed">
                      {tx('over {n} rating changes', { n: trend.length })}
                    </Text>
                  </Group>
                </Stack>
                <FormGuide form={formOf(space, sport)} />
              </Group>
              <Suspense fallback={<Skeleton h={240} />}>
                <EloChart
                  label={tx('{value1} ELO trend', { value1: sport })}
                  data={[
                    {
                      match: '0',
                      elo: Math.round(line[0]),
                      delta: 0,
                      title: tx('Starting rating'),
                      score: '',
                      opponent: '',
                    },
                    ...trend.map((m, i) => {
                      const opponents = opponentsOf(m);
                      return {
                        match: String(i + 1),
                        elo: Math.round(line[i + 1]),
                        delta: Math.round(m.elo_delta ?? m.elo_after - m.elo_before),
                        title: m.is_manual
                          ? tx('Manual adjustment')
                          : m.tournament_name || m.tournament_id,
                        score: m.is_manual ? '' : scoreOf(m),
                        opponent: opponents.length ? `${tx('vs')} ${opponents.join(' & ')}` : '',
                      };
                    }),
                  ]}
                />
              </Suspense>
              <Text size="xs" c="dimmed" mt="md">
                {tx('Oldest to newest · Up to 50 recent rating changes across sports')}
              </Text>
            </Paper>
          ) : (
            <EmptyState title={tx('No rating trend yet')}>
              {tx('Your rated match results will appear here.')}
            </EmptyState>
          )}
          <CareerStats entries={space.entries.filter((e) => (e.sport || 'padel') === sport)} />
          <ClubStats sport={sport} />
          <Paper p="lg">
            <Title order={3} mb="md">
              {scope.startsWith('club:') ? tx('Club leaderboard') : tx('Community leaderboard')}
            </Title>
            <Leaderboard scopeQuery={scopeQuery} sport={sport} me={space.profile} full />
          </Paper>
        </Stack>
        {recent.length > 0 && (
          <Paper p="lg">
            <Group justify="space-between" align="center" mb="md">
              <Title order={3}>{tx('Recent results')}</Title>
              <HistoryLimit value={choice} onChange={setChoice} total={recent.length} />
            </Group>
            <Stack gap="sm">
              {visible.map((m, i) => (
                <ResultRow
                  key={`${m.match_id}:${i}`}
                  m={m}
                  locale={locale}
                  onPlayer={(tid, playerId) => setCard({ tid, playerId })}
                />
              ))}
            </Stack>
            {shown < recent.length && (
              <Text size="xs" c="dimmed" mt="sm">
                {tx('{n} older results are not shown.', { n: recent.length - shown })}
              </Text>
            )}
          </Paper>
        )}
      </SimpleGrid>
      {card && (
        <PlayerCardModal
          tid={card.tid}
          playerId={card.playerId}
          onClose={closeCard}
          autoClose={false}
          source={playerCardSource}
        />
      )}
    </Stack>
  );
}
