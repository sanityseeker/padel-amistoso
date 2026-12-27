// The courts of one round, top court first: what an organizer holds in one hand next to the courts.
import { useEffect, type ReactNode } from 'react';
import { Button, Group, Menu, Stack, Text, Title, VisuallyHidden } from '@mantine/core';
import { useMutation } from '@tanstack/react-query';
import { IconFlag, IconRefresh } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { write } from '../../api';
import type { Match, TvSettings } from '../../types';
import { MatchMenu } from '../../admin/tournament/MatchTools';
import { recordRequest, type TournamentPageData } from '../../admin/tournament/scoring';
import { EmptyState, StatusBadge } from '../../ui';
import { Notice } from '../../ui/Notice';
import { RoundTimerPanel } from '../roundtimer/RoundTimerPanel';
import { timerPossible, useRoundTimer } from '../roundtimer/useRoundTimer';
import type { QuickProps } from '../tournaments/MatchList';
import { CourtCard } from './CourtCard';
import classes from './Ladder.module.css';
import { asPozo, entryNames, restingIn, useTimeLeft, type LadderMatch } from './model';
import { offerRedraw, useRedrawOffer } from './redraw';
import { showError, undoToast, useRefresh } from './steps';

export interface LadderProps {
  tid: string;
  page: TournamentPageData;
  /** The round on screen. */
  round: number;
  matches: Match[];
  settings: TvSettings;
  canEdit: boolean;
  selectedId?: string | null;
  editingId: string | null;
  onScore: (match: Match) => void;
  renderEditor: (match: Match) => ReactNode;
  onComment: (match: Match) => void;
  onHistory: (match: Match) => void;
  onReview: () => void;
  quick?: QuickProps;
  /** The standings pane switch of a wide screen. */
  controls?: ReactNode;
}

function useWalkover(tid: string) {
  const refresh = useRefresh(tid);
  const path = (m: Match) => `/tournaments/${tid}/pozo/matches/${m.id}/walkover`;
  const record = useMutation({
    networkMode: 'always',
    mutationFn: ({ match, winner }: { match: Match; winner: 1 | 2 }) =>
      write<{ next_round_can_be_redrawn: boolean }>(path(match), { winner }),
    onSuccess: (reply, { match, winner }) => {
      if (reply.next_round_can_be_redrawn) offerRedraw(tid, match.id);
      const undo = async () => {
        // Back to what the match was: another walkover, its score, or unplayed.
        if (match.walkover && match.score)
          await write(path(match), { winner: match.score[0] > match.score[1] ? 1 : 2 });
        else if (match.status === 'completed' && match.score) {
          const request = recordRequest(tid, 'pozo', match.id, {
            kind: 'points',
            score: match.score,
          });
          await write(request.path, request.body);
        } else await write(`/tournaments/${tid}/matches/${match.id}/clear`);
        await refresh();
      };
      const names = (winner === 1 ? match.team1 : match.team2).join(' & ');
      undoToast(tx('Walkover to {team}', { team: names }), undo);
    },
    onError: showError,
    onSettled: refresh,
  });
  return record.mutate;
}

export function Ladder({
  tid,
  page,
  round,
  matches,
  settings,
  canEdit,
  selectedId,
  editingId,
  onScore,
  renderEditor,
  onComment,
  onHistory,
  onReview,
  quick,
  controls,
}: LadderProps) {
  useLocale();
  const status = asPozo(page.status);
  const current = status.current_round;
  const latest = round === current;
  const timer = useRoundTimer(tid, canEdit && timerPossible(status));
  const timeLeft = useTimeLeft(status.time_left_seconds, page.fetchedAt);
  const refresh = useRefresh(tid);
  const walkover = useWalkover(tid);
  const offered = useRedrawOffer(tid);
  const corrected = page.data.all_matches?.find((m) => m.id === offered);
  const redrawable = canEdit && status.can_undo_round && corrected?.round_number === current - 1;
  // An offer of a round that has gone is forgotten.
  useEffect(() => {
    if (offered && corrected && (corrected.round_number ?? 0) < current - 1) offerRedraw(tid, null);
  }, [tid, offered, corrected, current]);
  const redraw = useMutation({
    networkMode: 'always',
    mutationFn: () => write(`/tournaments/${tid}/pozo/redraw-round`, { expected_round: current }),
    onSuccess: () => offerRedraw(tid, null),
    onError: showError,
    onSettled: refresh,
  });

  if (!current)
    return (
      <EmptyState title={tx('No round yet')}>
        {tx('The first round draws the players at random.')}
      </EmptyState>
    );

  const names = entryNames(status);
  const resting = restingIn(status, round);
  const info = [
    latest && status.round_shuffled && (
      <StatusBadge key="now" tone="info" size="lg">
        {tx('New partners this round')}
      </StatusBadge>
    ),
    latest && status.next_round_shuffled && !status.rounds_ended && (
      <StatusBadge key="next" tone="warning" size="lg">
        {tx('New partners in the next round')}
      </StatusBadge>
    ),
    timeLeft != null && !status.rounds_ended && (
      <Text key="time" size="sm" fw={600} data-testid="time-left">
        {timeLeft
          ? tx('Time left: {m} min', { m: Math.ceil(timeLeft / 60) })
          : tx('The total time is up')}
      </Text>
    ),
    !latest && (
      <Text key="earlier" size="sm" c="dimmed">
        {tx('Round {round}', { round })}
      </Text>
    ),
  ].filter(Boolean);

  return (
    <Stack gap="xs" data-testid="ladder">
      <VisuallyHidden>
        <Title order={2}>{tx('Courts')}</Title>
      </VisuallyHidden>
      {latest && timer && timer.state !== 'off' && <RoundTimerPanel tid={tid} timer={timer} />}
      {(info.length > 0 || controls) && (
        <Group gap="xs">
          {info}
          {controls && <div style={{ marginLeft: 'auto' }}>{controls}</div>}
        </Group>
      )}
      {redrawable && (
        <Notice tone="warning" data-testid="redraw-offer">
          <Group justify="space-between" gap="xs">
            <Text size="sm">{tx('A winner changed. The courts stay as they are.')}</Text>
            <Button
              size="touch"
              variant="default"
              leftSection={<IconRefresh size={16} />}
              loading={redraw.isPending}
              onClick={() => redraw.mutate()}
            >
              {tx('Draw round {round} again', { round: current })}
            </Button>
          </Group>
        </Notice>
      )}
      <div className={classes.courts} role="list">
        {matches.map((m, index) => (
          <CourtCard
            key={m.id}
            tid={tid}
            match={m}
            position={(m as LadderMatch).position ?? index + 1}
            players={latest ? status.round_players : {}}
            settings={settings}
            canEdit={canEdit}
            selected={selectedId === m.id}
            editor={editingId === m.id ? renderEditor(m) : undefined}
            onScore={onScore}
            onReview={onReview}
            quick={quick}
            menu={
              <MatchMenu match={m} onComment={onComment} onHistory={onHistory}>
                <Menu.Divider />
                <Menu.Label>{tx('Did not finish')}</Menu.Label>
                {([1, 2] as const).map((winner) => (
                  <Menu.Item
                    key={winner}
                    leftSection={<IconFlag size={16} />}
                    onClick={() => walkover({ match: m, winner })}
                  >
                    {tx('Win for {team}', {
                      team: (winner === 1 ? m.team1 : m.team2).join(' & '),
                    })}
                  </Menu.Item>
                ))}
              </MatchMenu>
            }
          />
        ))}
      </div>
      {resting.length > 0 && (
        <Text size="sm" data-testid="resting">
          {latest && status.return_position && !status.rounds_ended
            ? tx('Rest: {names} (next: court {court})', {
                names: resting.map((id) => names.get(id)).join(', '),
                court: status.return_position,
              })
            : tx('Rest: {names}', { names: resting.map((id) => names.get(id)).join(', ') })}
        </Text>
      )}
      {latest && status.next_shuffle_round && !status.next_round_shuffled && (
        <Text size="sm" c="dimmed" data-testid="next-shuffle">
          {tx('Partners change again in round {round}', { round: status.next_shuffle_round })}
        </Text>
      )}
    </Stack>
  );
}
