import { useState } from 'react';
import { Button, Group, SimpleGrid, Stack, Switch, Text, TextInput, Textarea } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { IconMail } from '@tabler/icons-react';
import { useQuery } from '@tanstack/react-query';
import { api, write } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import { ConfirmAction, FormActions, MutationError, Section } from '../../ui';
import {
  NotificationMethods,
  usesEmail,
  usesPush,
  type Methods,
  type SendKind,
} from './NotificationMethods';
import { useAdminMutation } from '../../useAdminMutation';
import { Notice } from '../../ui/Notice';

interface SendResult {
  sent?: number | boolean;
  pushed?: number;
  skipped?: number;
  failed?: number;
}
interface EmailSettings {
  sender_name: string;
  reply_to: string;
  // Tournaments only: lobbies have no push subscriptions.
  methods?: Methods;
  push_available?: boolean;
  push_subscribers?: number;
  // Lobbies only; tournaments set it among the notification methods.
  event_reminder?: boolean;
}

const summary = (r: SendResult) => {
  const counts = {
    sent: typeof r.sent === 'number' ? r.sent : r.sent ? 1 : 0,
    pushed: r.pushed ?? 0,
    skipped: r.skipped ?? 0,
    failed: r.failed ?? 0,
  };
  return counts.pushed
    ? tx('Emails {sent}, notifications {pushed}, skipped {skipped}, failed {failed}', counts)
    : tx('Sent {sent}, skipped {skipped}, failed {failed}', counts);
};

interface Bulk {
  key: string;
  label: string;
  description: string;
  path: string;
  body?: unknown;
  /** The notification type whose method applies. Without one the message goes by email. */
  kind?: SendKind;
}

// Everything about e-mailing players for a running tournament or a registration lobby: sender
// identity, bulk sends (each behind a confirmation), and the organizer message.
export function CommunicateSection({ kind, id }: { kind: 'tournament' | 'lobby'; id: string }) {
  useLocale();
  const base = kind === 'tournament' ? `/tournaments/${id}` : `/registrations/${id}`;
  const status = useQuery({
    queryKey: ['admin', 'email-status'],
    queryFn: () => api<{ configured: boolean }>('/tournaments/email-status'),
    staleTime: 5 * 60_000,
  });
  const settingsKey = ['admin', 'email-settings', base];
  const settings = useQuery({
    queryKey: settingsKey,
    queryFn: () => api<EmailSettings>(`${base}/email-settings`),
  });
  const [sender, setSender] = useState<string | null>(null);
  const [reply, setReply] = useState<string | null>(null);
  const [message, setMessage] = useState('');
  const [pending, setPending] = useState<Bulk | null>(null);
  const saveSettings = useAdminMutation({
    request: () =>
      write(
        `${base}/email-settings`,
        {
          sender_name: sender ?? settings.data?.sender_name ?? '',
          reply_to: reply ?? settings.data?.reply_to ?? '',
        },
        'PATCH',
      ),
    invalidate: [settingsKey],
    success: 'Email settings saved',
  });
  const saveReminder = useAdminMutation({
    request: (event_reminder: boolean) =>
      write(`${base}/email-settings`, { event_reminder }, 'PATCH'),
    invalidate: [settingsKey],
    success: 'Email settings saved',
  });
  const send = useAdminMutation({
    request: (bulk: Bulk) => write<SendResult>(`${base}/${bulk.path}`, bulk.body),
    success: (result) => summary(result),
    onSuccess: () => {
      setPending(null);
      setMessage('');
    },
  });
  const configured = status.data?.configured !== false;
  const methods = kind === 'tournament' ? settings.data?.methods : undefined;
  const pushReady = settings.data?.push_available === true;
  const pushes = (k?: SendKind) => pushReady && !!k && !!methods && usesPush(methods[k]);
  const emails = (k?: SendKind) => configured && (!k || !methods || usesEmail(methods[k]));
  const canSend = (k?: SendKind) => pushes(k) || emails(k);
  const bulks: Bulk[] =
    kind === 'tournament'
      ? [
          {
            key: 'started',
            label: 'Tournament started',
            description: 'Tell everyone the event has begun, with their login link.',
            path: 'notify-players',
            kind: 'started',
          },
          {
            key: 'codes',
            label: 'Login codes',
            description: 'Send each player their passphrase and link. Always by email.',
            path: 'send-all-emails',
          },
          {
            key: 'round',
            label: 'Next round',
            description: 'Tell the players in the current round where to go.',
            path: 'send-next-round-emails',
            kind: 'next_round',
          },
          {
            key: 'results',
            label: 'Final results',
            description: 'Send the final standings to everyone.',
            path: 'send-results-emails',
            kind: 'results',
          },
        ]
      : [
          {
            key: 'codes',
            label: 'Login codes',
            description: 'Send each registrant their passphrase and link.',
            path: 'send-all-emails',
          },
        ];
  return (
    <Stack gap="md">
      {!configured && (
        <Notice tone="warning" icon={<IconMail size={18} />}>
          {pushReady
            ? tx(
                'Email is not set up on this server. Only players with notifications on are reached.',
              )
            : tx('Email is not set up on this server, so sending is disabled.')}
        </Notice>
      )}
      {methods && (
        <NotificationMethods
          base={base}
          settingsKey={settingsKey}
          methods={methods}
          pushReady={pushReady}
          emailReady={configured}
          subscribers={settings.data?.push_subscribers ?? 0}
        />
      )}
      {kind === 'lobby' && (
        <Section title={tx('Reminder')}>
          <Switch
            label={tx('Remind players the day before')}
            checked={settings.data?.event_reminder ?? true}
            disabled={!settings.data || saveReminder.isPending}
            onChange={(e) => saveReminder.mutate(e.currentTarget.checked)}
          />
          <MutationError error={saveReminder.error} />
        </Section>
      )}
      <Section
        title={tx('Sender')}
        description={tx('Name and reply address shown on emails to players.')}
      >
        <SimpleGrid cols={{ base: 1, xs: 2 }}>
          <TextInput
            label={tx('Sender name')}
            maxLength={100}
            value={sender ?? settings.data?.sender_name ?? ''}
            onChange={(e) => setSender(e.currentTarget.value)}
          />
          <TextInput
            label={tx('Reply-to address')}
            type="email"
            value={reply ?? settings.data?.reply_to ?? ''}
            onChange={(e) => setReply(e.currentTarget.value)}
          />
        </SimpleGrid>
        <MutationError error={saveSettings.error} />
        <FormActions>
          <Button
            variant="default"
            loading={saveSettings.isPending}
            disabled={sender === null && reply === null}
            onClick={() => saveSettings.mutate()}
          >
            {tx('Save sender')}
          </Button>
        </FormActions>
      </Section>
      <Section
        title={tx('Send to everyone')}
        description={
          pushReady && kind === 'tournament'
            ? tx('Players who cannot get the message by the chosen method are skipped.')
            : tx('Only players with an email address receive these.')
        }
      >
        <Stack gap="xs">
          {bulks.map((b) => (
            <Group key={b.key} justify="space-between" wrap="nowrap" align="center">
              <div>
                <Text fw={600} size="sm">
                  {tx(b.label)}
                </Text>
                <Text size="xs" c="dimmed">
                  {tx(b.description)}
                </Text>
              </div>
              <Button
                variant="light"
                flex="none"
                disabled={!canSend(b.kind)}
                onClick={() => {
                  send.reset();
                  setPending(b);
                }}
              >
                {tx('Send')}
              </Button>
            </Group>
          ))}
        </Stack>
      </Section>
      {kind === 'tournament' && (
        <Section
          title={tx('Message to players')}
          description={tx('A short note from you, sent to every player who can be reached.')}
        >
          <Textarea
            aria-label={tx('Message to players')}
            autosize
            minRows={3}
            maxLength={2000}
            value={message}
            onChange={(e) => setMessage(e.currentTarget.value)}
          />
          <FormActions>
            <Button
              disabled={!canSend('message') || !message.trim()}
              onClick={() => {
                send.reset();
                setPending({
                  key: 'message',
                  label: 'Message to players',
                  description: '',
                  path: 'send-message-emails',
                  kind: 'message',
                  body: { message: message.trim() },
                });
              }}
            >
              {tx('Send message')}
            </Button>
          </FormActions>
        </Section>
      )}
      {kind === 'lobby' && (
        <Section
          title={tx('Organizer message')}
          description={tx('Sends the message saved in lobby settings to registrants.')}
        >
          <Group justify="flex-end">
            {[false, true].map((eligible) => (
              <Button
                key={String(eligible)}
                variant="light"
                disabled={!configured}
                onClick={() => {
                  send.reset();
                  setPending({
                    key: eligible ? 'message-eligible' : 'message-all',
                    label: eligible ? 'Message to eligible players' : 'Message to everyone',
                    description: '',
                    path: 'send-message-emails',
                    body: { eligible_only: eligible },
                  });
                }}
              >
                {eligible ? tx('Eligible players only') : tx('Everyone')}
              </Button>
            ))}
          </Group>
        </Section>
      )}
      <ConfirmAction
        opened={!!pending}
        title={pending ? tx(pending.label) : undefined}
        description={
          pushes(pending?.kind)
            ? tx('Send this now? It cannot be recalled.')
            : tx('Send this email now? It cannot be recalled.')
        }
        confirmLabel={tx('Send')}
        loading={send.isPending}
        error={send.error}
        onConfirm={() => pending && send.mutate(pending)}
        onClose={() => setPending(null)}
      />
    </Stack>
  );
}

// A single "send login email" action used from player rows.
export function useSendOne(base: string) {
  return useAdminMutation({
    request: (playerId: string) => write(`${base}/send-email/${playerId}`),
    success: 'Email sent',
  });
}

export function notifyError(error: Error) {
  notifications.show({ message: tx(error.message), color: 'red' });
}
