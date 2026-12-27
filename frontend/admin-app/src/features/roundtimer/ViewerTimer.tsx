// The countdown of a Pozo round on the screens that only watch: the TV page and the player's page.
import { Button, Group, Stack, Text } from '@mantine/core';
import { IconVolume, IconVolumeOff } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { RoundClock } from './RoundClock';
import { useSoundSwitch, useTimerSignals } from './sound';
import {
  timerPossible,
  useRoundTimer,
  useTimeUp,
  type RoundTimer,
  type TimerStatus,
} from './useRoundTimer';

interface Props {
  tid: string;
  status: TimerStatus | undefined;
}

/** Zero does not close a match: say how a level one is decided. */
function GoldenPoint({ timer, fz }: { timer: RoundTimer; fz: string }) {
  const up = useTimeUp(timer);
  if (!up) return null;
  return (
    <Text fw={700} fz={fz} c="var(--mantine-color-orange-text)" data-testid="golden-point">
      {tx('Level? Golden point.')}
    </Text>
  );
}

/** Off until tapped, and again after a reload: then the button stands out. */
function TvSoundButton({ sound }: { sound: ReturnType<typeof useSoundSwitch> }) {
  if (!sound.supported) return null;
  return (
    <Button
      size="compact-md"
      variant={sound.on ? 'light' : sound.wanted ? 'filled' : 'subtle'}
      leftSection={sound.on ? <IconVolume size={18} /> : <IconVolumeOff size={18} />}
      aria-pressed={sound.on}
      onClick={sound.toggle}
    >
      {sound.on ? tx('Sound on') : tx('Turn on sound')}
    </Button>
  );
}

export function TvRoundTimer({ tid, status }: Props) {
  useLocale();
  const timer = useRoundTimer(tid, timerPossible(status));
  const sound = useSoundSwitch('tv');
  useTimerSignals(tid, timer, sound.wanted);
  if (!timer || timer.state === 'off') return null;
  return (
    // The button stands beside the clock, so the ladder below does not move down.
    <Group gap="md" justify="center">
      <TvSoundButton sound={sound} />
      <Stack
        gap={0}
        align="center"
        ta="center"
        data-testid="tv-round-timer"
        data-state={timer.state}
      >
        <RoundClock timer={timer} warn fz="min(var(--fs-tv-clock), 13vh)" lh={1.05} />
        {timer.state === 'paused' && <Text fz="var(--fs-tv-lg)">{tx('Paused')}</Text>}
        <GoldenPoint timer={timer} fz="var(--fs-tv-lg)" />
      </Stack>
    </Group>
  );
}

export function HubRoundTimer({ tid, status }: Props) {
  useLocale();
  const timer = useRoundTimer(tid, timerPossible(status));
  // A timer that has not started is the organizer's business.
  if (!timer || timer.state === 'off' || timer.state === 'ready') return null;
  return (
    <Stack
      gap={0}
      align="flex-end"
      ta="right"
      data-testid="event-round-timer"
      data-state={timer.state}
    >
      <RoundClock timer={timer} warn fz="1.75rem" lh={1.1} />
      {timer.state === 'paused' && <Text size="sm">{tx('Paused')}</Text>}
      <GoldenPoint timer={timer} fz="var(--mantine-font-size-sm)" />
    </Stack>
  );
}
