// The countdown on the screens that only watch: the TV page and the player's event page.
import { Paper, Stack, Text } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import { RoundClock } from './RoundClock';
import { timerPossible, useRoundTimer } from './useRoundTimer';

interface Props {
  tid: string;
  status: { phase: string; current_round?: number; mode?: string } | undefined;
  league: boolean;
}

export function TvRoundTimer({ tid, status, league }: Props) {
  useLocale();
  const timer = useRoundTimer(tid, timerPossible(status, league));
  if (!timer || timer.state === 'off') return null;
  return (
    <Stack gap={0} align="center" data-testid="tv-round-timer" data-state={timer.state}>
      <Text c="dimmed" fw={600} fz="var(--fs-tv-md)">
        {status?.phase === 'groups'
          ? tx('Group stage')
          : tx('Round {round}', { round: status?.current_round ?? 0 })}
      </Text>
      <RoundClock timer={timer} warn fz="var(--fs-tv-clock)" lh={1.1} />
      {timer.state === 'paused' && <Text fz="var(--fs-tv-lg)">{tx('Paused')}</Text>}
    </Stack>
  );
}

export function HubRoundTimer({ tid, status, league }: Props) {
  useLocale();
  const timer = useRoundTimer(tid, timerPossible(status, league));
  // A timer that has not started is the organizer's business.
  if (!timer || timer.state === 'off' || timer.state === 'ready') return null;
  return (
    <Paper p="sm" data-testid="event-round-timer" data-state={timer.state}>
      <Stack gap={0} align="center">
        <Text size="sm" c="dimmed">
          {tx('Round timer')}
        </Text>
        <RoundClock timer={timer} warn fz="2rem" />
        {timer.state === 'paused' && <Text size="sm">{tx('Paused')}</Text>}
      </Stack>
    </Paper>
  );
}
