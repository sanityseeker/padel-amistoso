// The organizer's controls. Not kept for later: a countdown started late would be wrong.
import { useState } from 'react';
import { Button, CloseButton, Group, NumberInput, Paper, Stack, Text } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { write } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import { RoundClock } from './RoundClock';
import { roundTimerKey, withDeadline, type RoundTimer, type RoundTimerBody } from './useRoundTimer';

const MINUTES_KEY = 'amistoso-round-timer-minutes';
export function lastMinutes(): number {
  try {
    const value = Number(localStorage.getItem(MINUTES_KEY));
    return value >= 1 && value <= 180 ? value : 15;
  } catch {
    return 15;
  }
}

type Change = { action: 'start' | 'pause' | 'reset' | 'off'; minutes?: number };

export function useRoundTimerAction(tid: string) {
  const client = useQueryClient();
  return useMutation({
    networkMode: 'always',
    mutationFn: async (change: Change) => {
      const sent = Date.now();
      const body = await write<RoundTimerBody>(`/tournaments/${tid}/round-timer`, change);
      return withDeadline(body, sent, Date.now());
    },
    // An older read still on its way must not overwrite the answer.
    onMutate: () => client.cancelQueries({ queryKey: roundTimerKey(tid) }),
    onSuccess: (timer, { minutes }) => {
      client.setQueryData<RoundTimer>(roundTimerKey(tid), timer);
      if (minutes)
        try {
          localStorage.setItem(MINUTES_KEY, String(minutes));
        } catch {
          /* Only a default for next time. */
        }
    },
    onError: (error: Error) =>
      notifications.show({ message: tx(error.message), color: 'red', autoClose: 6000 }),
  });
}

export function RoundTimerPanel({ tid, timer }: { tid: string; timer: RoundTimer }) {
  useLocale();
  const act = useRoundTimerAction(tid);
  const [typed, setTyped] = useState<number | string | null>(null);
  const [sure, setSure] = useState(false);
  const editable = timer.state === 'ready' || timer.state === 'finished';
  const minutes = typed ?? timer.minutes ?? lastMinutes();
  const valid = () => {
    const n = Number(minutes);
    return Number.isInteger(n) && n >= 1 && n <= 180 ? n : undefined;
  };
  const apply = () => {
    const n = valid();
    setTyped(null);
    if (n && n !== timer.minutes) act.mutate({ action: 'reset', minutes: n });
  };
  const start = () => {
    setSure(false);
    act.mutate({ action: 'start', minutes: editable ? valid() : undefined });
  };
  return (
    <Paper p="sm" data-testid="round-timer" data-state={timer.state}>
      <Stack gap="xs">
        <Group justify="space-between" wrap="nowrap">
          <Text fw={600}>{tx('Round timer')}</Text>
          <CloseButton
            aria-label={tx('Hide timer')}
            onClick={() => act.mutate({ action: 'off' })}
          />
        </Group>
        <Group justify="space-between" align="flex-end" gap="sm">
          <Stack gap={0}>
            <RoundClock timer={timer} fz="2.5rem" lh={1.1} />
            {timer.state === 'paused' && <Text size="sm">{tx('Paused')}</Text>}
          </Stack>
          {editable && (
            <NumberInput
              label={tx('Minutes')}
              w="6rem"
              min={1}
              max={180}
              allowDecimal={false}
              allowNegative={false}
              inputMode="numeric"
              value={minutes}
              onChange={setTyped}
              onBlur={apply}
              onKeyDown={(e) => {
                if (e.key === 'Enter') apply();
              }}
            />
          )}
          <Group gap="xs">
            {timer.state === 'running' ? (
              <Button size="touch" variant="light" onClick={() => act.mutate({ action: 'pause' })}>
                {tx('Pause')}
              </Button>
            ) : (
              <Button size="touch" onClick={start}>
                {timer.state === 'paused' ? tx('Continue') : tx('Start')}
              </Button>
            )}
            <Button
              size="touch"
              variant={sure ? 'light' : 'default'}
              color={sure ? 'red' : undefined}
              onClick={() => {
                // A running round is only reset on the second tap.
                if (timer.state === 'running' && !sure) return setSure(true);
                setSure(false);
                act.mutate({ action: 'reset' });
              }}
            >
              {sure ? tx('Confirm: reset') : tx('Reset')}
            </Button>
          </Group>
        </Group>
      </Stack>
    </Paper>
  );
}
