import { Stack, Title } from '@mantine/core';
import { formatEventWhen } from '../../../eventTime';
import { t as tx, useLocale } from '../../../i18n';
import type { Entry } from '../../../player/types';
import { EventRow } from '../../../ui';
import { StatusBadge } from '../../../ui/StatusBadge';
import { entryPath } from '../context';
import { EntryPaymentBadge } from '../payments';

/** Events the player signed up for that have not started yet, with the fee while it is open. */
export function SignUps({ entries }: { entries: Entry[] }) {
  useLocale();
  if (!entries.length) return null;
  return (
    <Stack gap="sm" component="section" aria-labelledby="hub-signups">
      <Title order={2} id="hub-signups" size="h3">
        {tx('Your sign-ups')}
      </Title>
      <Stack gap="xs">
        {entries.map((entry) => (
          <EventRow
            key={entry.entity_id}
            testId="sign-up"
            to={entryPath(entry)}
            sport={entry.sport}
            title={entry.entity_name}
            meta={[
              tx(entry.sport === 'tennis' ? 'Tennis' : 'Padel'),
              formatEventWhen(entry, { short: true }),
              entry.location,
            ]
              .filter(Boolean)
              .join(' · ')}
            badges={
              <>
                {entry.registration_open === false && (
                  <StatusBadge>{tx('Sign-ups closed')}</StatusBadge>
                )}
                <EntryPaymentBadge entry={entry} />
              </>
            }
          />
        ))}
      </Stack>
    </Stack>
  );
}
