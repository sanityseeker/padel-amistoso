// The countdown of a Pozo round on the screens that only watch: the TV page and the player's page.
import { Stack, Text } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import { RoundClock } from './RoundClock';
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

export function TvRoundTimer({ tid, status }: Props) {
  useLocale();
  const timer = useRoundTimer(tid, timerPossible(status));
  if (!timer || timer.state === 'off') return null;
  return (
    <Stack gap={0} align="center" ta="center" data-testid="tv-round-timer" data-state={timer.state}>
      <RoundClock timer={timer} warn fz="min(var(--fs-tv-clock), 13vh)" lh={1.05} />
      {timer.state === 'paused' && <Text fz="var(--fs-tv-lg)">{tx('Paused')}</Text>}
      <GoldenPoint timer={timer} fz="var(--fs-tv-lg)" />
    </Stack>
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
