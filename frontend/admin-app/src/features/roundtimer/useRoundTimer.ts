import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { publicApi } from '../../events/api';

export interface RoundTimerBody {
  available: boolean;
  state: 'off' | 'ready' | 'running' | 'paused' | 'finished';
  minutes: number | null;
  remaining_seconds: number | null;
  /** The countdown that was started; a pause and Continue keep it. */
  run: string | null;
}
export interface RoundTimer extends RoundTimerBody {
  /** When a running countdown ends, on this device's own clock. */
  deadline: number | null;
}

export const roundTimerKey = (tid: string) => ['public', 'round-timer', tid];

// The server sends the seconds that are left, so a device with a wrong clock still agrees. They are
// counted from the middle of the request.
export const withDeadline = (body: RoundTimerBody, sent: number, received: number): RoundTimer => ({
  ...body,
  deadline:
    body.state === 'running' ? (sent + received) / 2 + (body.remaining_seconds ?? 0) * 1000 : null,
});

/** The part of a tournament status that says whether a countdown can exist. */
export interface TimerStatus {
  phase: string;
  current_round?: number;
  rounds_ended?: boolean;
}

/** Only the rounds of a Pozo have a countdown. */
export const timerPossible = (status: TimerStatus | undefined) =>
  status?.phase === 'rounds' && !!status.current_round && !status.rounds_ended;

export function useRoundTimer(tid: string, enabled: boolean) {
  const query = useQuery({
    queryKey: roundTimerKey(tid),
    enabled,
    queryFn: async ({ signal }) => {
      const sent = Date.now();
      const body = await publicApi<RoundTimerBody>(`/tournaments/${tid}/round-timer`, signal);
      return withDeadline(body, sent, Date.now());
    },
    // Repairs a countdown after the device clock changed.
    refetchInterval: (q) => (q.state.data?.state === 'running' ? 60_000 : false),
  });
  return enabled && query.data?.available ? query.data : null;
}

/** Whole seconds left, rounded up. It reaches 0 on the device, without a server message. */
export function useRemaining(timer: RoundTimer): number {
  const left = () =>
    timer.deadline
      ? Math.max(0, Math.ceil((timer.deadline - Date.now()) / 1000))
      : Math.ceil(timer.remaining_seconds ?? 0);
  const [seconds, setSeconds] = useState(left);
  useEffect(() => {
    setSeconds(left());
    if (!timer.deadline) return;
    const interval = window.setInterval(() => setSeconds(left()), 500);
    return () => window.clearInterval(interval);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [timer]);
  return seconds;
}

/** The countdown reached zero (the server said so, or this device counted down to it). */
export function useTimeUp(timer: RoundTimer): boolean {
  const left = useRemaining(timer);
  return timer.state === 'finished' || (timer.state === 'running' && left === 0);
}
