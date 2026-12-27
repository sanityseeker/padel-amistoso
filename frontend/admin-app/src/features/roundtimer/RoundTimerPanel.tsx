// The organizer's controls. Not kept for later: a countdown started late would be wrong.
import { useEffect, useState } from 'react';
import {
  ActionIcon,
  Button,
  CloseButton,
  Group,
  NumberInput,
  Paper,
  Stack,
  Text,
} from '@mantine/core';
import { useMediaQuery } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { IconRotate, IconVolume, IconVolumeOff } from '@tabler/icons-react';
import { write } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import { RoundClock } from './RoundClock';
import { unlockSound, useSoundSwitch } from './sound';
import {
  roundTimerKey,
  useRemaining,
  withDeadline,
  type RoundTimer,
  type RoundTimerBody,
} from './useRoundTimer';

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
    // One at a time, in tap order: typed minutes must not arrive after the start.
    scope: { id: `round-timer-${tid}` },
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
  const sound = useSoundSwitch('organizer');
  // A phone has no width for the word beside the other controls: Reset is an icon there.
  const phone = !!useMediaQuery('(max-width: 767px)', false, { getInitialValueInEffect: false });
  const left = useRemaining(timer);
  // "Time is up" is words, much wider than the digits.
  const over = timer.state === 'finished' || (timer.state === 'running' && left === 0);
  const editable = timer.state === 'ready' || timer.state === 'finished';
  const minutes = typed ?? timer.minutes ?? lastMinutes();
  const valid = () => {
    const n = Number(minutes);
    return Number.isInteger(n) && n >= 1 && n <= 180 ? n : undefined;
  };
  // An empty or out-of-range field stays as typed, and nothing starts with another number.
  const invalid = editable && valid() === undefined;
  // What was typed stays until the server has it, so a failed request loses nothing.
  useEffect(() => {
    setTyped((value) => (Number(value) === timer.minutes ? null : value));
  }, [timer.minutes]);
  const apply = () => {
    const n = valid();
    if (n === timer.minutes) setTyped(null);
    else if (n) act.mutate({ action: 'reset', minutes: n });
  };
  const start = () => {
    setSure(false);
    // After a reload this tap unlocks the sound that was switched on before.
    if (sound.wanted) void unlockSound();
    act.mutate({ action: 'start', minutes: editable ? valid() : undefined });
  };
  const resetLabel = sure ? tx('Confirm: reset') : tx('Reset');
  const reset = () => {
    // A running round is only reset on the second tap.
    if (timer.state === 'running' && !sure) return setSure(true);
    setSure(false);
    if (invalid) setTyped(null);
    act.mutate({ action: 'reset', minutes: editable ? valid() : undefined });
  };
  return (
    // One row where it fits: the courts below must stay on the first screen of a phone. A narrow
    // panel or large text wraps the controls, whatever the width of the window.
    <Paper
      p="xs"
      withBorder
      data-testid="round-timer"
      data-state={timer.state}
      role="group"
      aria-label={tx('Round timer')}
    >
      <Group justify="space-between" align="center" gap={phone ? 6 : 'xs'}>
        {/* The switch sits under the clock and takes the room of the panel's padding: the row has
            no width to spare on a phone, and must not grow taller. */}
        <Stack gap={0} my={sound.supported ? -5 : 0} miw={0}>
          <RoundClock
            timer={timer}
            fz={phone && over ? 'sm' : '2rem'}
            lh={phone && over ? 1.1 : 1}
          />
          <Group gap={4} wrap="nowrap">
            {sound.supported && (
              <ActionIcon
                size={24}
                variant={sound.on ? 'light' : sound.wanted ? 'outline' : 'subtle'}
                color={sound.on || sound.wanted ? undefined : 'gray'}
                aria-label={tx('Sound')}
                aria-pressed={sound.on}
                data-testid="timer-sound"
                onClick={sound.toggle}
              >
                {sound.on ? <IconVolume size={18} /> : <IconVolumeOff size={18} />}
              </ActionIcon>
            )}
            {timer.state === 'paused' && <Text size="sm">{tx('Paused')}</Text>}
          </Group>
        </Stack>
        <Group gap={phone ? 4 : 6} justify="flex-end" ml="auto">
          {editable && (
            <NumberInput
              aria-label={tx('Minutes')}
              w={phone ? '3.5rem' : '4.5rem'}
              size="md"
              // The arrows would cover a third digit on a phone.
              hideControls={phone}
              min={1}
              max={180}
              allowDecimal={false}
              allowNegative={false}
              // No change on blur: it would come between the press on Start and the click.
              clampBehavior="none"
              error={invalid}
              inputMode="numeric"
              value={minutes}
              onChange={setTyped}
              onBlur={apply}
              onKeyDown={(e) => {
                if (e.key === 'Enter') apply();
              }}
            />
          )}
          {timer.state === 'running' ? (
            <Button
              size="touch"
              px={phone ? 'xs' : undefined}
              variant="light"
              onClick={() => act.mutate({ action: 'pause' })}
            >
              {tx('Pause')}
            </Button>
          ) : (
            <Button size="touch" px={phone ? 'xs' : undefined} disabled={invalid} onClick={start}>
              {timer.state === 'paused' ? tx('Continue') : tx('Start')}
            </Button>
          )}
          {phone ? (
            <ActionIcon
              size="touch"
              variant={sure ? 'filled' : 'default'}
              color={sure ? 'red' : undefined}
              aria-label={resetLabel}
              onClick={reset}
            >
              <IconRotate size={20} />
            </ActionIcon>
          ) : (
            <Button
              size="touch"
              variant={sure ? 'light' : 'default'}
              color={sure ? 'red' : undefined}
              onClick={reset}
            >
              {resetLabel}
            </Button>
          )}
          <CloseButton
            aria-label={tx('Hide timer')}
            onClick={() => act.mutate({ action: 'off' })}
          />
        </Group>
      </Group>
    </Paper>
  );
}
