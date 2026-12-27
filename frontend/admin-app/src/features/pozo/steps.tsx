// The one next step of a running Pozo and its entries in the workspace menu. A round is drawn with
// one tap; the toast's Undo takes it back.
import { useRef } from 'react';
import { Button, Group, Text } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
  IconArrowBackUp,
  IconClock,
  IconPlayerStop,
  IconPlayerTrackNext,
} from '@tabler/icons-react';
import { t as tx } from '../../i18n';
import { write } from '../../api';
import type { TournamentPageData } from '../../admin/tournament/scoring';
import { lastMinutes, useRoundTimerAction } from '../roundtimer/RoundTimerPanel';
import { timerPossible, useRoundTimer } from '../roundtimer/useRoundTimer';
import type { MenuEntry, NextStep } from '../tournaments/WorkspaceHeader';
import { asPozo, MAX_ROUNDS, serverMessage, useTimeLeft } from './model';
import { offerRedraw } from './redraw';

export const showError = (error: Error) =>
  notifications.show({ message: serverMessage(error.message), color: 'red', autoClose: 6000 });

export function undoToast(message: string, undo: () => Promise<unknown>) {
  const id = `pozo-${Date.now()}`;
  notifications.show({
    id,
    color: 'green',
    autoClose: 8000,
    message: (
      <Group justify="space-between" wrap="nowrap" gap="md">
        <Text size="sm">{message}</Text>
        <Button
          size="compact-md"
          variant="white"
          onClick={() => {
            notifications.hide(id);
            void undo().catch(showError);
          }}
        >
          {tx('Undo')}
        </Button>
      </Group>
    ),
  });
}

export function useRefresh(tid: string) {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: ['admin', 'tournament', tid] });
}

export function useLadderSteps(
  tid: string,
  page: TournamentPageData | undefined,
  options: {
    canEdit: boolean;
    /** Matches of the current round still to play. */
    pending: number;
    disputed: boolean;
    onEnd: () => void;
    onUndoEnd: () => void;
    onFinish: () => void;
    /** A round was drawn or removed: show the current one. */
    onRound: () => void;
  },
): { next: NextStep | null; menu: MenuEntry[] } {
  const { canEdit, pending, disputed, onEnd, onUndoEnd, onFinish, onRound } = options;
  const running = canEdit && page?.prefix === 'pozo' && page.status.phase === 'rounds';
  const status = running ? asPozo(page.status) : undefined;
  const timeLeft = useTimeLeft(status?.time_left_seconds, page?.fetchedAt);
  const timer = useRoundTimer(tid, running && timerPossible(status));
  const setTimer = useRoundTimerAction(tid);
  const refresh = useRefresh(tid);
  // A second tap before the first answer would only be refused as a stale round.
  const busy = useRef(false);

  const round = useMutation({
    networkMode: 'always',
    mutationFn: (current: number) =>
      write<{ current_round: number }>(`/tournaments/${tid}/pozo/undo-round`, {
        expected_round: current,
      }),
    onSuccess: () => {
      offerRedraw(tid, null);
      onRound();
    },
    onError: showError,
    onSettled: refresh,
  });
  const draw = useMutation({
    networkMode: 'always',
    mutationFn: async ({ current, extend }: { current: number; extend: boolean }) => {
      // "One more round" after the last one of a fixed number.
      if (extend)
        await write(`/tournaments/${tid}/pozo/settings`, { num_rounds: current + 1 }, 'PATCH');
      return write<{ current_round: number }>(`/tournaments/${tid}/pozo/next-round`, {
        expected_round: current,
      });
    },
    onSuccess: ({ current_round }, { current, extend }) => {
      offerRedraw(tid, null);
      onRound();
      undoToast(tx('Round {round} drawn', { round: current_round }), async () => {
        await round.mutateAsync(current_round);
        // Undo takes the extra round back as well.
        if (extend) {
          await write(`/tournaments/${tid}/pozo/settings`, { num_rounds: current }, 'PATCH');
          await refresh();
        }
      });
    },
    onError: showError,
    onSettled: async () => {
      await refresh();
      busy.current = false;
    },
  });

  if (!status) return { next: null, menu: [] };
  const current = status.current_round;
  const drawNext = (extend = false) => {
    if (busy.current) return;
    busy.current = true;
    notifications.clean();
    draw.mutate({ current, extend });
  };
  const blocked =
    pending === 1
      ? tx('1 match still to play')
      : pending
        ? tx('{n} matches still to play', { n: pending })
        : disputed
          ? tx('Settle the disputed score first')
          : undefined;
  const usedUp = status.num_rounds > 0 && current >= status.num_rounds;
  const endDue = current > 0 && (usedUp || status.end_due || timeLeft === 0);

  const next: NextStep = status.rounds_ended
    ? { label: tx('Finish tournament'), onClick: onFinish }
    : !current
      ? { label: tx('Start first round'), onClick: () => drawNext() }
      : endDue
        ? { label: tx('End rounds'), onClick: onEnd, disabledReason: blocked }
        : { label: tx('Next round'), onClick: () => drawNext(), disabledReason: blocked };

  const menu: MenuEntry[] = [];
  if (timer?.state === 'off')
    menu.push({
      key: 'round-timer',
      label: tx('Round timer'),
      icon: <IconClock size={16} />,
      onClick: () => setTimer.mutate({ action: 'reset', minutes: lastMinutes() }),
    });
  if (status.rounds_ended)
    menu.push({
      key: 'undo-end',
      label: tx('Undo end of rounds'),
      icon: <IconArrowBackUp size={16} />,
      onClick: onUndoEnd,
    });
  else if (current) {
    if (!endDue)
      menu.push({
        key: 'end',
        label: tx('End rounds'),
        icon: <IconPlayerStop size={16} />,
        onClick: onEnd,
      });
    else if (!blocked && current < MAX_ROUNDS)
      menu.push({
        key: 'one-more',
        label: tx('One more round'),
        icon: <IconPlayerTrackNext size={16} />,
        onClick: () => drawNext(usedUp),
      });
    if (status.can_undo_round)
      menu.push({
        key: 'undo-round',
        label: tx('Undo round {round}', { round: current }),
        icon: <IconArrowBackUp size={16} />,
        onClick: () => round.mutate(current),
      });
  }
  if (menu.length) menu[0]!.divider = true;
  return { next, menu };
}
