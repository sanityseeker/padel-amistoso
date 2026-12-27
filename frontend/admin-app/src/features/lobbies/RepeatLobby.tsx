import { useState } from 'react';
import { Button, Stack, Text, TextInput } from '@mantine/core';
import { useNavigate } from 'react-router-dom';
import { write } from '../../api';
import { addDaysWall, toWallInput, wallDate } from '../../eventTime';
import { t as tx, useLocale } from '../../i18n';
import type { Lobby } from '../../types';
import {
  EventDetailsFields,
  eventDetailsBody,
  eventDetailsError,
  eventDetailsValue,
  FormActions,
  InfoHeading,
  MutationError,
  ResponsiveSheet,
  type EventDetailsValue,
} from '../../ui';
import { useAdminMutation } from '../../useAdminMutation';
import { titleDate } from '../create/rules';

/** The old date and time, a week later, as often as it takes to be ahead. Empty without a date. */
function nextWeek(lobby: Lobby): EventDetailsValue {
  const old = eventDetailsValue(lobby);
  if (!old.starts) return old;
  const now = toWallInput(new Date().toISOString(), old.timezone);
  let days = 7;
  while (addDaysWall(old.starts, days) <= now) days += 7;
  return {
    ...old,
    starts: addDaysWall(old.starts, days),
    ends: old.ends ? addDaysWall(old.ends, days) : '',
  };
}

/** A date written into the old name follows the new date. */
function nameFor(lobby: Lobby, starts: string): string {
  const before = wallDate(toWallInput(lobby.starts_at, lobby.timezone));
  const after = wallDate(starts);
  return before && after ? lobby.name.replace(titleDate(before), titleDate(after)) : lobby.name;
}

// A new lobby with the settings of this one, for the next time it is played.
export function RepeatLobby({ lobby, onClose }: { lobby: Lobby; onClose: () => void }) {
  useLocale();
  const navigate = useNavigate();
  const [details, setDetails] = useState(() => nextWeek(lobby));
  // `null` until the organizer types: the name then follows the date.
  const [typed, setTyped] = useState<string | null>(null);
  const name = typed ?? nameFor(lobby, details.starts);
  const repeat = useAdminMutation({
    request: () =>
      write<{ id: string }>(`/registrations/${lobby.id}/repeat`, {
        name: name.trim(),
        ...eventDetailsBody(details),
      }),
    invalidate: [['admin', 'lobbies']],
    onSuccess: (created) => {
      onClose();
      navigate(`/admin/lobby/${created.id}`);
    },
  });
  return (
    <ResponsiveSheet opened onClose={onClose} title={tx('Repeat event')}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!eventDetailsError(details)) repeat.mutate();
        }}
      >
        <Stack gap="sm">
          <MutationError error={repeat.error} />
          <Text size="sm">{tx('Players and payments are not copied.')}</Text>
          <InfoHeading title={tx('What is copied')}>
            {tx(
              'The description, message, sign-up rules, questions, player limit, email and payment settings and co-editors are copied. A join code is replaced by a new one.',
            )}
          </InfoHeading>
          <TextInput
            label={tx('Event name')}
            required
            maxLength={255}
            value={name}
            onChange={(e) => setTyped(e.currentTarget.value)}
          />
          <EventDetailsFields value={details} onChange={setDetails} />
          <FormActions onCancel={onClose}>
            <Button type="submit" loading={repeat.isPending}>
              {tx('Create lobby')}
            </Button>
          </FormActions>
        </Stack>
      </form>
    </ResponsiveSheet>
  );
}
