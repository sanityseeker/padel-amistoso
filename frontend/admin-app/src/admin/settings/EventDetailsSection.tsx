import { useState } from 'react';
import { Button } from '@mantine/core';
import { write } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import type { WorkspaceTournament } from '../../types';
import {
  EventDetailsFields,
  eventDetailsBody,
  eventDetailsError,
  eventDetailsValue,
  FormActions,
  InfoHeading,
  MutationError,
  Section,
} from '../../ui';
import { useAdminMutation } from '../../useAdminMutation';

// When and where the tournament is played. It has its own copy, apart from the lobby it came from.
export function EventDetailsSection({ tournament }: { tournament: WorkspaceTournament }) {
  useLocale();
  const [details, setDetails] = useState(() => eventDetailsValue(tournament));
  const save = useAdminMutation({
    request: () =>
      write(`/tournaments/${tournament.id}/event-details`, eventDetailsBody(details), 'PATCH'),
    invalidate: [
      ['admin', 'tournaments'],
      ['admin', 'tournament', tournament.id],
    ],
    success: 'Settings saved',
  });
  return (
    <Section title={tx('Date and place')}>
      <InfoHeading title={tx('Messages about the date')}>
        {tx(
          'A reminder goes out to the players the day before. Changing the date or place does not send a message by itself.',
        )}
      </InfoHeading>
      <EventDetailsFields value={details} onChange={setDetails} />
      <MutationError error={save.error} />
      <FormActions>
        <Button
          variant="default"
          loading={save.isPending}
          disabled={!!eventDetailsError(details)}
          onClick={() => save.mutate()}
        >
          {tx('Save date and place')}
        </Button>
      </FormActions>
    </Section>
  );
}
