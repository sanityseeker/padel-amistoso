import { useState } from 'react';
import { Button, Group, Paper, Stack, Text, TextInput } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { IconCalendarTime } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { leaguePlayerApi } from '../../player/api';
import type { LeagueRound } from '../../types';
import { StatusBadge } from '../../ui';
import { Notice } from '../../ui/Notice';
import { leagueErrorText, windowText } from '../tournaments/league/model';

// Mexicano League in the Player Hub: the round in play with its window and deadline, and the
// "I can't play" flags for the current and the next round. The flags use the tournament player token
// from /player-auth (passed in), never a stored organizer or profile credential.
export function LeagueRoundCard({
  tid,
  token,
  round,
  deadlinePassed,
  ended,
}: {
  tid: string;
  token: string | null;
  round: LeagueRound | null;
  deadlinePassed: boolean;
  ended: boolean;
}) {
  useLocale();
  const window = round ? windowText(round) : null;
  return (
    <Paper p="md" data-testid="league-round-card">
      <Stack gap="sm">
        {round ? (
          <Group gap="xs">
            <Text fw={700}>{tx('Round {round}', { round: round.round_number })}</Text>
            {round.status === 'closed' && <StatusBadge>{tx('Closed')}</StatusBadge>}
            {deadlinePassed && round.status === 'published' && (
              <StatusBadge tone="warning">{tx('Deadline passed')}</StatusBadge>
            )}
          </Group>
        ) : (
          <Text fw={700}>{tx('The first round is not published yet.')}</Text>
        )}
        {round && (
          <Text size="sm" c="dimmed" data-testid="league-round-window">
            <IconCalendarTime size={14} style={{ verticalAlign: '-2px' }} aria-hidden />{' '}
            {window ?? tx('No time window: play when your group agrees.')}
          </Text>
        )}
        <Text size="sm" c="dimmed">
          {tx('Arrange the court with your match: use the contacts on each match.')}
        </Text>
        {token && !ended && <Availability tid={tid} token={token} />}
      </Stack>
    </Paper>
  );
}

function Availability({ tid, token }: { tid: string; token: string }) {
  useLocale();
  const client = useQueryClient();
  const key = ['player', 'league-availability', tid];
  const query = useQuery({
    queryKey: key,
    queryFn: () => leaguePlayerApi.availability(tid, token),
    staleTime: 30_000,
  });
  const [editing, setEditing] = useState<number | null>(null);
  const [note, setNote] = useState('');
  const save = useMutation({
    mutationFn: ({ round, available }: { round: number; available: boolean }) =>
      leaguePlayerApi.setUnavailable(tid, round, token, {
        available,
        note: available ? '' : note,
      }),
    onSuccess: (_r, { available }) => {
      setEditing(null);
      setNote('');
      void client.invalidateQueries({ queryKey: key });
      void client.invalidateQueries({ queryKey: ['player', 'matches', tid] });
      notifications.show({
        color: 'green',
        message: available
          ? tx('Thanks. The organizer sees that you can play.')
          : tx('Thanks. The organizer was told that you cannot play.'),
      });
    },
  });
  const rounds = query.data?.rounds ?? [];
  if (!rounds.length) return null;
  return (
    <Stack gap="xs" data-testid="league-availability">
      {rounds.map((r) => (
        <Stack key={r.round_number} gap={4}>
          {r.unavailable ? (
            <Group justify="space-between" gap="xs">
              <Text size="sm">
                {tx("You told the organizer you can't play round {n}.", { n: r.round_number })}
                {r.note && (
                  <Text span c="dimmed">
                    {' '}
                    ({r.note})
                  </Text>
                )}
              </Text>
              <Button
                size="compact-md"
                variant="default"
                loading={save.isPending && save.variables?.round === r.round_number}
                onClick={() => save.mutate({ round: r.round_number, available: true })}
              >
                {tx('I can play after all')}
              </Button>
            </Group>
          ) : editing === r.round_number ? (
            <Stack gap="xs">
              <TextInput
                label={tx('Note for the organizer (optional)')}
                maxLength={200}
                value={note}
                onChange={(e) => setNote(e.currentTarget.value)}
              />
              <Group gap="xs">
                <Button
                  size="compact-md"
                  color="red"
                  variant="light"
                  loading={save.isPending}
                  onClick={() => save.mutate({ round: r.round_number, available: false })}
                >
                  {tx("Send: I can't play round {n}", { n: r.round_number })}
                </Button>
                <Button size="compact-md" variant="subtle" onClick={() => setEditing(null)}>
                  {tx('Cancel')}
                </Button>
              </Group>
            </Stack>
          ) : (
            <Group>
              <Button
                size="compact-md"
                variant="default"
                data-testid="league-cant-play"
                onClick={() => {
                  save.reset();
                  setNote('');
                  setEditing(r.round_number);
                }}
              >
                {tx("I can't play round {n}", { n: r.round_number })}
              </Button>
            </Group>
          )}
        </Stack>
      ))}
      {save.error && <Notice tone="danger">{leagueErrorText(save.error.message)}</Notice>}
    </Stack>
  );
}
