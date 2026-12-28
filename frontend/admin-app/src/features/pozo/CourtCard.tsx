// One court of a round: position, the two teams with where each player came from, and the score.
import type { ReactNode } from 'react';
import { Button, Group, Paper, Stack, Text, VisuallyHidden } from '@mantine/core';
import {
  IconArrowBackUp,
  IconArrowDown,
  IconArrowUp,
  IconCheck,
  IconEqual,
  IconPencil,
  IconPlus,
} from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import type { Match, TvSettings } from '../../types';
import { ScoreDigits, StatusBadge } from '../../ui';
import { UnsentScore } from '../outbox/UnsentScore';
import { useBusy, useOutboxItem } from '../outbox/useOutbox';
import { toMatchView } from '../tournaments/adapters';
import type { QuickProps } from '../tournaments/MatchList';
import { QuickScore } from '../tournaments/QuickScore';
import classes from './Ladder.module.css';
import type { Move, PlayerRound } from './model';

const MOVES: Record<Move, { icon: typeof IconArrowUp; label: () => string }> = {
  up: { icon: IconArrowUp, label: () => tx('moved up') },
  down: { icon: IconArrowDown, label: () => tx('moved down') },
  stay: { icon: IconEqual, label: () => tx('stayed') },
  back: { icon: IconArrowBackUp, label: () => tx('back from rest') },
  new: { icon: IconPlus, label: () => tx('joined') },
};

export function MoveIcon({ move }: { move: Move }) {
  const { icon: Icon, label } = MOVES[move];
  return (
    <span className={classes.move} data-move={move} title={label()}>
      <Icon size={16} aria-hidden />
      <VisuallyHidden>{label()}</VisuallyHidden>
    </span>
  );
}

export interface CourtCardProps {
  tid: string;
  match: Match;
  /** 1 = top court. */
  position: number;
  /** How each entry of the current round arrived; empty for an earlier round. */
  players: Record<string, PlayerRound>;
  /** Round 1 by pairs or rating: show the number that decided the court of each team. */
  numbered?: boolean;
  settings: TvSettings;
  canEdit: boolean;
  selected: boolean;
  editor: ReactNode;
  onScore: (match: Match) => void;
  onReview: () => void;
  menu: ReactNode;
  quick?: QuickProps;
}

export function CourtCard({
  tid,
  match: m,
  position,
  players,
  numbered = false,
  settings,
  canEdit,
  selected,
  editor,
  onScore,
  onReview,
  menu,
  quick,
}: CourtCardProps) {
  useLocale();
  const stored = useOutboxItem('admin', tid, m.id);
  const busy = useBusy(stored?.id);
  // While the first try runs the card looks as after any save.
  const item = canEdit && busy !== 'first' ? stored : undefined;
  const view = toMatchView(m, settings, 'pozo');
  const done = m.status === 'completed';
  const names = `${m.team1.join(' & ')} vs ${m.team2.join(' & ')}`;
  const inline = !!(quick && canEdit && !done && !item && !editor);
  const inReview = view.tone !== undefined;

  const score = (side: 0 | 1) => {
    if (m.walkover)
      return (
        <Text fw={700} variant="score">
          {view.sides[side].win ? tx('W/O') : '–'}
        </Text>
      );
    if (!m.score) return null;
    return <ScoreDigits score={m.score[side]} games={null} win={view.sides[side].win} />;
  };

  // The score, or the box to type it, ends the row of its team.
  const teams = (end: (side: 0 | 1) => ReactNode) => (
    <div>
      {([0, 1] as const).map((side) => {
        const team = side ? m.team2 : m.team1;
        const ids = (side ? m.team2_ids : m.team1_ids) ?? [];
        const start = 2 * position - 1 + side;
        return (
          <Group
            key={side}
            className={classes.team}
            justify="space-between"
            wrap="nowrap"
            gap="xs"
            py={4}
            data-testid={`court-team-${side + 1}`}
            data-win={view.sides[side].win ? '' : undefined}
          >
            <Text component="div" miw={0} fw={view.sides[side].win ? 700 : 400}>
              {numbered && (
                <Text
                  span
                  size="sm"
                  c="dimmed"
                  mr={6}
                  title={tx('Starting number {n}', { n: start })}
                  data-testid="start-number"
                >
                  <span aria-hidden>#{start}</span>
                  <VisuallyHidden>{tx('Starting number {n}', { n: start })}</VisuallyHidden>
                </Text>
              )}
              {team.map((name, i) => {
                const move = players[ids[i] ?? '']?.move;
                return (
                  <span key={ids[i] ?? name} className={classes.member}>
                    {move && <MoveIcon move={move} />}
                    <span>{name}</span>
                  </span>
                );
              })}
            </Text>
            {end(side)}
          </Group>
        );
      })}
    </div>
  );

  return (
    <Paper
      withBorder
      p="sm"
      role="listitem"
      className={classes.card}
      data-testid="match-row"
      data-match-id={m.id}
      data-status={m.status}
      data-position={position}
      data-tone={view.tone}
      data-selected={selected ? '' : undefined}
    >
      <Stack gap={6}>
        <Group gap="xs" wrap="nowrap">
          <span className={classes.position} aria-hidden>
            {position}
          </span>
          <Stack gap={0} miw={0} flex={1}>
            {position === 1 && <Text variant="eyebrow">{tx('Top court')}</Text>}
            <Text fw={600} component="h3" m={0} size="md">
              <VisuallyHidden>{`${position}. `}</VisuallyHidden>
              {m.court}
            </Text>
          </Stack>
          {canEdit && done && !item && !editor && (
            <Button
              size="touch"
              variant="subtle"
              color="gray"
              px="xs"
              leftSection={<IconPencil size={16} />}
              aria-label={`${tx('Edit score')}: ${names}`}
              data-score-action
              onClick={() => onScore(m)}
            >
              {tx('Edit')}
            </Button>
          )}
          {canEdit && menu}
        </Group>
        {view.flags.length > 0 && (
          <Group gap={6}>
            {view.flags.map((f) => (
              <StatusBadge key={f.key} tone={f.tone} variant={f.variant ?? 'light'} size="sm">
                {f.label}
              </StatusBadge>
            ))}
            {canEdit && inReview && (
              <Button size="compact-sm" variant="light" onClick={onReview}>
                {tx('Review')}
              </Button>
            )}
          </Group>
        )}
        {inline && quick ? (
          <QuickScore
            names={[m.team1.join(' & '), m.team2.join(' & ')]}
            total={0}
            noLevel={quick.noLevel}
            onSave={(payload) => quick.onSave(m, payload)}
            onMore={() => onScore(m)}
          >
            {(boxes) => teams((side) => boxes[side])}
          </QuickScore>
        ) : (
          teams(score)
        )}
        {item && <UnsentScore item={item} match={m} onEdit={() => onScore(m)} />}
        {!quick && canEdit && !done && !item && !editor && (
          <Button
            size="touch"
            variant="light"
            fullWidth
            leftSection={<IconCheck size={16} />}
            aria-label={`${tx('Record score')}: ${names}`}
            data-score-action
            onClick={() => onScore(m)}
          >
            {tx('Set score')}
          </Button>
        )}
        {m.comment && (
          <Text size="sm" c="dimmed" data-testid="match-comment">
            {m.comment}
          </Text>
        )}
        {editor}
      </Stack>
    </Paper>
  );
}
