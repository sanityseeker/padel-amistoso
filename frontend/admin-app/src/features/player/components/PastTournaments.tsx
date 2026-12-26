import { Anchor, Badge, Group, Stack, Title } from '@mantine/core';
import { Link } from 'react-router-dom';
import { t as tx, useLocale } from '../../../i18n';
import { formatType } from '../../../api';
import type { Entry } from '../../../player/types';
import { EventRow } from '../../../ui';
import { entryPath } from '../context';
import { entrySummary } from '../stats';
import { EntryPaymentBadge, openPaymentOf, usePayments } from '../payments';
import { StatusBadge } from '../../../ui/StatusBadge';

const SHOWN = 3;

/** Finished tournaments you can still open: the newest few of "My events > Finished". */
export const pastOf = (entries: Entry[]) =>
  entries.filter(
    (e) => e.entity_type === 'tournament' && e.status === 'finished' && !e.entity_deleted,
  );

// The Hub's Past section. Each row opens the same page as an active card (read-only, with the
// Finished banner); the full list with unlink lives on My events.
export function PastTournaments({ entries }: { entries: Entry[] }) {
  useLocale();
  const payments = usePayments();
  // Rows with an open payment come first and are never cut off: their badge must stay reachable.
  const owing = pastOf(entries).filter((e) => openPaymentOf(payments.data, e));
  const rest = pastOf(entries).filter((e) => !openPaymentOf(payments.data, e));
  const past = [...owing, ...rest];
  if (!past.length) return null;
  return (
    <Stack gap="sm" component="section" aria-labelledby="hub-past">
      <Group justify="space-between">
        <Title order={2} id="hub-past" size="h3">
          {tx('Past tournaments')}
        </Title>
        <Anchor component={Link} to="/player/matches?tab=finished" size="sm">
          {tx('All past events')}
        </Anchor>
      </Group>
      <Stack gap="xs">
        {past.slice(0, Math.max(SHOWN, owing.length)).map((entry) => {
          const { place } = entrySummary(entry);
          return (
            <EventRow
              key={entry.entity_id}
              testId="past-tournament"
              to={entryPath(entry)}
              sport={entry.sport}
              title={entry.entity_name}
              meta={[
                entry.tournament_type ? formatType(entry.tournament_type, entry.league) : '',
                tx(entry.sport === 'tennis' ? 'Tennis' : 'Padel'),
              ]
                .filter(Boolean)
                .join(' · ')}
              badges={
                <>
                  {place && <StatusBadge>{place}</StatusBadge>}
                  <EntryPaymentBadge entry={entry} />
                  <Badge variant="light">
                    {entry.wins} {tx('wins ·')} {entry.losses} {tx('losses')}
                  </Badge>
                </>
              }
            />
          );
        })}
      </Stack>
    </Stack>
  );
}
