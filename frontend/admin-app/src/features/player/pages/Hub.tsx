import { Anchor, Button, Group, SimpleGrid, Stack, Title, useMatches } from '@mantine/core';
import { Link } from 'react-router-dom';
import { bySchedule } from '../../../eventTime';
import { t as tx, useLocale } from '../../../i18n';
import type { Entry } from '../../../player/types';
import { EmptyState, PageHeader } from '../../../ui';
import { ActiveEmpty } from '../components/ActiveEmpty';
import { TournamentNavCard } from '../components/ActiveTournaments';
import { FirstSteps, useFirstSteps } from '../components/FirstSteps';
import { isMe, useLeaderboard } from '../components/Leaderboard';
import { PastTournaments } from '../components/PastTournaments';
import { PlayerCard } from '../components/PlayerCard';
import { SignUps } from '../components/SignUps';
import { TodoCards } from '../components/TodoCards';
import { openPaymentOf, usePayments } from '../payments';
import { usePlayerSpace } from '../context';
import { sportsOf, type Sport } from '../stats';

// The Hub, in the order players asked for: your active tournaments first (each one a link to its
// page, with the match that needs you), then sign-ups, past tournaments, the rating and the to-do
// cards. The statistics are on the Stats page.
export default function Hub() {
  const gap = useMatches({ base: 'md', sm: 'xl' });
  useLocale();
  const { space, scope, scopeQuery, scopeOptions, liveEntries, openLink, sportFilter, setSport } =
    usePlayerSpace();
  // The sport filter narrows every list; All (and a single-sport player) shows everything.
  const inSport = (e: Entry) => sportFilter === 'all' || (e.sport || 'padel') === sportFilter;
  // An event with an open payment stays in view whatever the sport filter says: the badge is the
  // only place the player can pay it.
  const payments = usePayments();
  const firstSteps = useFirstSteps();
  const inView = (e: Entry) => inSport(e) || !!openPaymentOf(payments.data, e);
  // Active tournaments follow the picked community or club, like Past, the rating and history below.
  const isActive = (e: Entry) =>
    e.status === 'active' && e.entity_type === 'tournament' && !e.entity_deleted;
  const activeAll = space.entries.filter(isActive);
  const active = activeAll.filter(inView).sort(bySchedule);
  // Tournaments in progress the picked scope hides: the notice above the page leads to them.
  const elsewhere = !activeAll.length && liveEntries.some(isActive);
  const board = useLeaderboard(scopeQuery, true);
  const rankIn = (s: Sport) => board.data?.[s].find((r) => isMe(r, space.profile))?.rank ?? null;
  const pastEntries = space.entries.filter(inView);
  const scopeName = scopeOptions.find((o) => o.value === scope)?.label ?? tx('Open community');
  const ratedSports = sportsOf(space);
  const rated = ratedSports.length > 0;
  // One rating card per sport with All, the picked sport otherwise.
  const cardSports = sportFilter === 'all' ? ratedSports : [sportFilter];
  return (
    <Stack gap={gap}>
      <PageHeader title={space.profile.name} />
      <Stack gap="sm" component="section" aria-labelledby="hub-active">
        <Group justify="space-between">
          <Title order={2} id="hub-active" size="h3">
            {tx('Your active tournaments')}
          </Title>
          <Anchor component={Link} to="/player/matches" size="sm" py={4}>
            {tx('All my events')}
          </Anchor>
        </Group>
        {active.length ? (
          <SimpleGrid cols={{ base: 1, md: 2 }} spacing="sm">
            {active.map((entry) => (
              <TournamentNavCard key={entry.entity_id} entry={entry} />
            ))}
          </SimpleGrid>
        ) : elsewhere ? (
          <EmptyState title={tx('No active tournaments in {scope}.', { scope: scopeName })} />
        ) : activeAll.length ? (
          <EmptyState
            title={tx('No active tournaments in this sport.')}
            action={
              <Button variant="light" onClick={() => setSport('all')}>
                {tx('Show all sports')}
              </Button>
            }
          />
        ) : (
          <ActiveEmpty onLink={openLink} />
        )}
      </Stack>

      {firstSteps.visible && <FirstSteps onDismiss={firstSteps.dismiss} />}

      <SignUps
        entries={space.entries
          .filter(
            (e) =>
              e.entity_type === 'registration' &&
              e.status === 'active' &&
              !e.entity_deleted &&
              inView(e),
          )
          .sort(bySchedule)}
      />

      <PastTournaments entries={pastEntries} />

      <Stack gap="md" component="section" aria-labelledby="hub-rating">
        <Group justify="space-between">
          <Title order={2} id="hub-rating" size="h3">
            {tx('Rating')}
          </Title>
          {/* Statistics, form and the leaderboard live on the Stats page. */}
          <Anchor component={Link} to="/player/ratings" size="sm" py={4}>
            {tx('All my stats')}
          </Anchor>
        </Group>
        {rated ? (
          cardSports.map((s) => (
            <PlayerCard key={s} space={space} sport={s} rank={rankIn(s)} scopeName={scopeName} />
          ))
        ) : (
          <EmptyState title={tx('No rating yet')}>
            {tx('Your rated match results will appear here.')}
          </EmptyState>
        )}
      </Stack>

      {/* The first steps ask for the same things, so the to-do cards wait for them. */}
      {!firstSteps.loading && !firstSteps.visible && <TodoCards profile={space.profile} />}
    </Stack>
  );
}
