import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Button, Checkbox, Group, List, Loader, PasswordInput, Stack, Text } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { IconTrash } from '@tabler/icons-react';
import { useNavigate } from 'react-router-dom';
import { money } from '../../../api';
import { t as tx, useLocale } from '../../../i18n';
import { playerApi } from '../../../player/api';
import { forgetEntriesNamed } from '../../../player/entryTokens';
import { usePlayerSession } from '../../../player/session';
import { ORGANIZER_PUSH_KEY, PUSH_PREFIX, releaseBrowserSubscription } from '../../../pwa/push';
import { FormActions } from '../../../ui/FormActions';
import { InfoHeading } from '../../../ui/InfoHeading';
import { MutationError } from '../../../ui/MutationError';
import { Notice } from '../../../ui/Notice';
import { ResponsiveSheet } from '../../../ui/ResponsiveSheet';
import { forgetTvSessions } from '../../tv/useTvPlayer';

interface DeletionEvent {
  entity_id: string;
  name: string;
}
interface DeletionPreview {
  blocking: DeletionEvent[];
  sign_ups: DeletionEvent[];
  open_payments: { name: string; amount_cents: number; currency: string; status: string }[];
  finished_events: number;
  backup_days: number;
}

const PAYMENT_STATUS: Record<string, string> = {
  paid: 'Paid',
  reported: 'Reported',
  refund_due: 'Refund due',
};

/** What this browser keeps about a deleted player: entry codes, TV sign-ins and push switches. */
async function forgetPlayer(names: string[], passphrase: string) {
  forgetEntriesNamed(names);
  forgetTvSessions(names, passphrase);
  try {
    // The organizer alerts of this device belong to the organizer account, which stays.
    Object.keys(localStorage)
      .filter((k) => k.startsWith(PUSH_PREFIX) && k !== ORGANIZER_PUSH_KEY)
      .forEach((k) => localStorage.removeItem(k));
  } catch {
    /* Storage unavailable: nothing was kept. */
  }
  await releaseBrowserSubscription();
}

/** The last block of the Me page: a player deletes their own profile for ever. */
export function DeleteProfile({ names }: { names: string[] }) {
  useLocale();
  const [opened, setOpened] = useState(false);
  return (
    <Group justify="center">
      <Button
        variant="subtle"
        color="red"
        size="xs"
        leftSection={<IconTrash size={14} />}
        onClick={() => setOpened(true)}
      >
        {tx('Delete my profile')}
      </Button>
      <ResponsiveSheet
        opened={opened}
        onClose={() => setOpened(false)}
        title={tx('Delete your profile')}
      >
        {opened && <DeleteForm names={names} onClose={() => setOpened(false)} />}
      </ResponsiveSheet>
    </Group>
  );
}

function DeleteForm({ names, onClose }: { names: string[]; onClose: () => void }) {
  const { logout } = usePlayerSession();
  const navigate = useNavigate();
  const [passphrase, setPassphrase] = useState('');
  const [accepted, setAccepted] = useState(false);
  const preview = useQuery({
    queryKey: ['player', 'deletion-preview'],
    queryFn: () => playerApi<DeletionPreview>('/player-profile/deletion-preview'),
    gcTime: 0,
  });
  const remove = useMutation({
    mutationFn: async () => {
      await playerApi(
        '/player-profile/delete',
        { passphrase, accept_open_payments: accepted },
        'POST',
      );
      // Here, not in onSuccess: another request may sign the player out and close this form first.
      await forgetPlayer(names, passphrase.trim());
      logout();
      navigate('/player');
      notifications.show({ message: tx('Your profile is deleted.'), color: 'green' });
    },
    onError: () => void preview.refetch(),
  });
  const data = preview.data;
  if (!data) return preview.error ? <MutationError error={preview.error} /> : <Loader />;
  if (data.blocking.length)
    return (
      <Stack>
        <Text fw={600}>{tx('You are in a running event')}</Text>
        <List size="sm">
          {data.blocking.map((event) => (
            <List.Item key={event.entity_id}>{event.name}</List.Item>
          ))}
        </List>
        <Text size="sm">
          {tx('Ask the organizer to withdraw you, or wait until the event ends.')}
        </Text>
        <Button variant="default" onClick={onClose}>
          {tx('Close')}
        </Button>
      </Stack>
    );
  const needsConsent = data.open_payments.length > 0;
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        remove.mutate();
      }}
    >
      <Stack>
        {data.sign_ups.length > 0 && (
          <Text size="sm">
            {tx('These sign-ups are cancelled: {names}', {
              names: data.sign_ups.map((s) => s.name).join(', '),
            })}
          </Text>
        )}
        <Text size="sm">{tx('Your results stay under the name Anon.')}</Text>
        <InfoHeading title={tx('What stays and what goes')}>
          {[
            tx('Stays: match results, standings, rating numbers, and payment amounts and status.'),
            tx(
              'Goes: your name, email, contact, passphrase, sign-in links, sign-up answers, club memberships and notifications.',
            ),
            tx('All your events show the same new name: Anon and a short code.'),
            tx('Not removed: text that other people wrote, sent emails and exported files.'),
            tx('Backups on the server keep the old data for about {days} days.', {
              days: data.backup_days,
            }),
          ].map((line) => (
            <Text key={line} component="span" size="sm" display="block" mb={4}>
              {line}
            </Text>
          ))}
        </InfoHeading>
        {needsConsent && (
          <>
            <Notice tone="warning">
              <Text size="sm" fw={600}>
                {tx('Some payments are not settled')}
              </Text>
              {data.open_payments.map((payment, i) => (
                <Text size="sm" key={i}>
                  {payment.name}: {money(payment.amount_cents, payment.currency)} (
                  {tx(PAYMENT_STATUS[payment.status] ?? payment.status)})
                </Text>
              ))}
            </Notice>
            <Checkbox
              checked={accepted}
              onChange={(e) => setAccepted(e.currentTarget.checked)}
              label={tx('Delete anyway. The organizer can no longer see who paid.')}
            />
          </>
        )}
        <PasswordInput
          label={tx('Your player passphrase')}
          autoComplete="off"
          value={passphrase}
          onChange={(e) => setPassphrase(e.currentTarget.value)}
        />
        <MutationError error={remove.error} />
        <FormActions onCancel={onClose}>
          <Button
            type="submit"
            color="red"
            loading={remove.isPending}
            disabled={!passphrase.trim() || (needsConsent && !accepted)}
          >
            {tx('Delete for ever')}
          </Button>
        </FormActions>
      </Stack>
    </form>
  );
}
