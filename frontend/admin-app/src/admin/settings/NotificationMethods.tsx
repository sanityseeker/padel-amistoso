import { Group, Select, Stack, Text } from '@mantine/core';
import { IconBell } from '@tabler/icons-react';
import { useQueryClient, type QueryKey } from '@tanstack/react-query';
import { write } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import { MutationError, Section } from '../../ui';
import { useAdminMutation } from '../../useAdminMutation';

export type Method = 'off' | 'push' | 'email' | 'push_first' | 'both';
export type SendKind = 'started' | 'next_round' | 'results' | 'message' | 'payment_reminder';
export type AlertKind =
  | 'match_ready'
  | 'score_review'
  | 'score_disputed'
  | 'score_confirmed'
  | 'finished'
  | 'announcement'
  | 'payment_confirmed'
  | 'event_reminder';
export type Methods = Record<SendKind | AlertKind, Method>;

export const usesPush = (m: Method) => m === 'push' || m === 'push_first' || m === 'both';
export const usesEmail = (m: Method) => m === 'email' || m === 'push_first' || m === 'both';

const METHODS: { value: Method; label: string }[] = [
  { value: 'both', label: 'Notification and email' },
  { value: 'push_first', label: 'Notification first' },
  { value: 'push', label: 'Notification only' },
  { value: 'email', label: 'Email only' },
  { value: 'off', label: 'Do not send' },
];

const ALERTS: { kind: AlertKind; label: string; description: string }[] = [
  {
    kind: 'match_ready',
    label: 'Match ready',
    description: 'A new round or the play-offs begin. To the players of those matches.',
  },
  {
    kind: 'score_review',
    label: 'Score to review',
    description: 'The opponents entered a score. To the team that must confirm it.',
  },
  {
    kind: 'score_disputed',
    label: 'Score disputed',
    description: 'The opponents propose another score. To the team that entered the first one.',
  },
  {
    kind: 'score_confirmed',
    label: 'Score confirmed',
    description: 'The opponents accepted the score. To the team that entered it.',
  },
  {
    kind: 'finished',
    label: 'Tournament finished',
    description: 'The winners are known. To every player.',
  },
  {
    kind: 'announcement',
    label: 'Announcements',
    description: 'You post an announcement with "Notify players" on. To every player.',
  },
  {
    kind: 'payment_confirmed',
    label: 'Payment confirmed',
    description: 'You mark an entry fee as paid. To that player.',
  },
  {
    kind: 'event_reminder',
    label: 'Event reminder',
    description: 'The day before the tournament. To every player.',
  },
];

const SENDS: { kind: SendKind; label: string }[] = [
  { kind: 'started', label: 'Tournament started' },
  { kind: 'next_round', label: 'Next round' },
  { kind: 'results', label: 'Final results' },
  { kind: 'message', label: 'Message to players' },
  { kind: 'payment_reminder', label: 'Payment reminder' },
];

// How each notification of a tournament reaches its players. A choice is saved at once.
export function NotificationMethods({
  base,
  settingsKey,
  methods,
  pushReady,
  emailReady,
  subscribers,
}: {
  base: string;
  settingsKey: QueryKey;
  methods: Methods;
  pushReady: boolean;
  emailReady: boolean;
  subscribers: number;
}) {
  useLocale();
  const client = useQueryClient();
  const save = useAdminMutation<Partial<Methods>, unknown>({
    request: (change) => write(`${base}/email-settings`, { methods: change }, 'PATCH'),
    success: 'Notification settings saved',
    onSuccess: (result) => client.setQueryData(settingsKey, result),
  });
  const shown = save.isPending ? { ...methods, ...save.variables } : methods;
  const row = (kind: SendKind | AlertKind, label: string, description?: string) => (
    <Group key={kind} justify="space-between" gap="xs" align="center">
      <div style={{ flex: '1 1 14rem' }}>
        <Text fw={600} size="sm">
          {tx(label)}
        </Text>
        {description && (
          <Text size="xs" c="dimmed">
            {tx(description)}
          </Text>
        )}
      </div>
      <Select
        aria-label={tx(label)}
        flex="1 1 13rem"
        maw={{ xs: 260 }}
        allowDeselect={false}
        disabled={save.isPending}
        value={shown[kind]}
        data={METHODS.filter((m) => m.value !== 'off' || ALERTS.some((a) => a.kind === kind)).map(
          (m) => ({
            value: m.value,
            label: tx(m.label),
            disabled:
              (m.value === 'push' && !pushReady) ||
              (m.value === 'email' && !emailReady) ||
              (m.value === 'push_first' && !(pushReady && emailReady)),
          }),
        )}
        onChange={(v) => v && v !== methods[kind] && save.mutate({ [kind]: v as Method })}
      />
    </Group>
  );
  return (
    <>
      <Section
        title={tx('Automatic notifications')}
        description={tx('The app sends these by itself during the tournament.')}
      >
        <Stack gap="sm">
          {ALERTS.map((a) => row(a.kind, a.label, a.description))}
          <Text size="xs" c="dimmed">
            {tx(
              'Notification first: players with notifications on get a notification, the others get an email.',
            )}
          </Text>
          <Text size="xs" c="dimmed">
            <IconBell size={12} style={{ verticalAlign: 'middle' }} />{' '}
            {pushReady
              ? tx('Players with notifications on: {count}', { count: subscribers })
              : tx('Notifications are not set up on this server.')}
          </Text>
          <MutationError error={save.error} />
        </Stack>
      </Section>
      <Section
        title={tx('Messages you send')}
        description={tx(
          'How a message goes out when you press Send. Login codes always go by email.',
        )}
      >
        <Stack gap="sm">{SENDS.map((s) => row(s.kind, s.label))}</Stack>
      </Section>
    </>
  );
}
