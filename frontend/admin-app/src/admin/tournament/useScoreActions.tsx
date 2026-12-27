import { Button, Group, Text } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { t as tx } from '../../i18n';
import { offerRedraw } from '../../features/pozo/redraw';
import { write } from '../../api';
import { useAuth } from '../../auth';
import { expectedOf, submitScore } from '../../features/outbox/send';
import type { Expected } from '../../features/outbox/store';
import type { Match, ResolveDisputeBody, SetMatchFormatBody } from '../../types';
import {
  allMatches,
  mapMatches,
  optimisticMatch,
  recordRequest,
  scorePayloadOf,
  type Ctx,
  type ScorePayload,
  type TournamentPageData,
} from './scoring';

const UNDO_MS = 8000;

function useRefresh(tid: string) {
  const client = useQueryClient();
  return () => {
    void client.invalidateQueries({ queryKey: ['admin', 'tournament', tid] });
    void client.invalidateQueries({ queryKey: ['admin', 'tournaments'] });
  };
}

const fail = (error: Error) =>
  notifications.show({ message: tx(error.message), color: 'red', autoClose: 6000 });

// Records or corrects a score. The list updates at once and rolls back if the server refuses;
// a toast offers Undo instead of a confirm dialog (clear for a first score, re-record for a correction).
export function useRecordScore(tid: string, ctx: Ctx) {
  const client = useQueryClient();
  const refresh = useRefresh(tid);
  const { username } = useAuth();
  const key = ['admin', 'tournament', tid];
  const send = (matchId: string, payload: ScorePayload) => {
    const { path, body } = recordRequest(tid, ctx, matchId, payload);
    return write(path, body);
  };
  return useMutation({
    // Without a connection the score goes to the outbox at once instead of waiting.
    networkMode: 'always',
    mutationFn: ({
      match,
      payload,
      expected = expectedOf(match),
    }: {
      match: Match;
      payload: ScorePayload;
      /** The match as the form showed it when it opened. */
      expected?: Expected;
    }) =>
      submitScore({
        role: 'admin',
        actor: username,
        tid,
        matchId: match.id,
        names: [match.team1.join(' & '), match.team2.join(' & ')],
        ...recordRequest(tid, ctx, match.id, payload),
        payload,
        decider: match.effective_decider ?? 'full_set',
        expected,
      }),
    onMutate: async ({ match, payload }) => {
      await client.cancelQueries({ queryKey: key });
      const previous = client.getQueryData<TournamentPageData>(key);
      client.setQueryData<TournamentPageData>(key, (old) =>
        old
          ? {
              ...old,
              data: mapMatches(old.data, (m) =>
                m.id === match.id ? optimisticMatch(m, payload) : m,
              ),
            }
          : old,
      );
      return { previous };
    },
    onError: (error, _vars, context) => {
      if (context?.previous) client.setQueryData(key, context.previous);
      fail(error);
    },
    onSuccess: ({ outcome }, { match, payload }, context) => {
      if (outcome !== 'sent') {
        // Only this match goes back: other saves stay, and offline nothing would repair them.
        const old = context.previous && allMatches(context.previous.data);
        const original = old?.find((m) => m.id === match.id) ?? match;
        client.setQueryData<TournamentPageData>(key, (page) =>
          page
            ? {
                ...page,
                data: mapMatches(page.data, (m) => (m.id === match.id ? original : m)),
              }
            : page,
        );
        if (outcome === 'queued')
          notifications.show({
            color: 'gray',
            message: tx(
              'No connection. The score is kept on this device and is sent when the connection returns.',
            ),
          });
        return;
      }
      const before = scorePayloadOf(match.score, match.sets);
      const hadScore = match.status === 'completed' && !!before;
      // Unique per save: Mantine ignores show() for an id that is still on screen.
      const id = `undo-${match.id}-${Date.now()}`;
      const undo = async () => {
        notifications.hide(id);
        try {
          // Only Pozo lets a walkover be replaced; its marker must not come back as a score.
          if (match.walkover && match.score)
            await write(`/tournaments/${tid}/pozo/matches/${match.id}/walkover`, {
              winner: match.score[0] > match.score[1] ? 1 : 2,
            });
          else if (hadScore && before) await send(match.id, before);
          else await write(`/tournaments/${tid}/matches/${match.id}/clear`);
          notifications.show({ message: tx('Score restored'), color: 'gray' });
        } catch (e) {
          fail(e as Error);
        } finally {
          refresh();
        }
      };
      notifications.show({
        id,
        color: 'green',
        autoClose: UNDO_MS,
        message: (
          <Group justify="space-between" wrap="nowrap" gap="md">
            <Text size="sm">
              {payload.kind === 'points'
                ? tx('Saved {score}', { score: payload.score.join('-') })
                : tx('Score saved')}
            </Text>
            <Button size="compact-md" variant="white" onClick={() => void undo()}>
              {tx('Undo')}
            </Button>
          </Group>
        ),
      });
    },
    onSettled: refresh,
  });
}

// Review-queue actions: dispute resolution, parked-score approval, unconfirmed-score rejection.
export function useReviewActions(tid: string) {
  const refresh = useRefresh(tid);
  const base = `/tournaments/${tid}/matches`;
  const run = useMutation({
    networkMode: 'always',
    mutationFn: ({ path, body }: { path: string; body?: unknown; matchId: string }) =>
      write<{ next_round_can_be_redrawn?: boolean }>(path, body),
    onSuccess: (reply, { matchId }) => {
      if (reply?.next_round_can_be_redrawn) offerRedraw(tid, matchId);
      notifications.show({ message: tx('Done'), color: 'green' });
    },
    onError: fail,
    onSettled: refresh,
  });
  return {
    pending: run.isPending,
    resolve: async (m: Match, body: ResolveDisputeBody): Promise<void> => {
      await run.mutateAsync({ path: `${base}/${m.id}/resolve-dispute`, body, matchId: m.id });
    },
    approve: (m: Match) => run.mutate({ path: `${base}/${m.id}/approve-review`, matchId: m.id }),
    reject: (m: Match) => run.mutate({ path: `${base}/${m.id}/reject-review`, matchId: m.id }),
    clear: (m: Match) => run.mutate({ path: `${base}/${m.id}/clear`, matchId: m.id }),
    record: (m: Match, ctx: Ctx, payload: ScorePayload) => {
      const { path, body } = recordRequest(tid, ctx, m.id, payload);
      run.mutate({ path, body, matchId: m.id });
    },
  };
}

export function useSetFormat(tid: string) {
  const refresh = useRefresh(tid);
  return useMutation({
    networkMode: 'always',
    mutationFn: ({ match, body }: { match: Match; body: SetMatchFormatBody }) =>
      write(`/tournaments/${tid}/matches/${match.id}/format`, body, 'PATCH'),
    onSuccess: () => notifications.show({ message: tx('Match format updated'), color: 'green' }),
    onSettled: refresh,
  });
}
