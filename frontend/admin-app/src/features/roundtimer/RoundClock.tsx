import { Text, type TextProps } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import { useRemaining, type RoundTimer } from './useRoundTimer';

const two = (n: number) => String(n).padStart(2, '0');

/** `mm:ss`, or "Time is up". The last minute of a running round changes color with `warn`. */
export function RoundClock({
  timer,
  warn,
  ...props
}: { timer: RoundTimer; warn?: boolean } & TextProps) {
  useLocale();
  const left = useRemaining(timer);
  if (timer.state === 'finished' || (timer.state === 'running' && left === 0))
    return (
      <Text fw={700} {...props} role="status">
        {tx('Time is up')}
      </Text>
    );
  return (
    <Text
      variant="score"
      {...props}
      c={
        warn && timer.state === 'running' && left <= 60
          ? 'var(--mantine-color-orange-text)'
          : undefined
      }
      role="timer"
      aria-live="off"
    >
      {two(Math.floor(left / 60))}:{two(left % 60)}
    </Text>
  );
}
