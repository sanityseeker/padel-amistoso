import { memo, type ReactNode } from 'react';
import { Button, Group, Paper, Text, Tooltip } from '@mantine/core';
import { IconCheck, IconMessage, IconPencil } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import type { Match, TvSettings } from '../../types';
import {
  inputFormat,
  pointsTarget,
  type Ctx,
  type ScorePayload,
} from '../../admin/tournament/scoring';
import { QuickScore } from './QuickScore';
import { UnsentScore } from '../outbox/UnsentScore';
import { useBusy, useOutboxItem } from '../outbox/useOutbox';
import { toMatchView } from './adapters';
import { MatchCard } from './MatchCard';
import classes from './MatchCard.module.css';

// A bordered list of match rows: one frame, hairlines between rows, no nested boxes.
export function MatchListFrame({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <Paper p={0} className={classes.list} role="list" data-testid={testId}>
      {children}
    </Paper>
  );
}

export type QuickProps = {
  totalPoints: number;
  onSave: (match: Match, payload: ScorePayload) => void;
  noLevel?: boolean;
};

// Admin match centre. A row whose editor is open shows `renderEditor(match)` in place of its action.
// Rows are memoized: a live refresh keeps unchanged match objects (React Query's structural sharing),
// so only the rows whose match changed render again. Pass stable callbacks to keep it that way.
export function MatchList({
  tid,
  matches,
  ctx,
  settings,
  canEdit,
  editingId,
  selectedId,
  onScore,
  renderEditor,
  renderMenu,
  quick,
  scoreLock,
  courts = true,
}: {
  /** Shows this tournament's unsent organizer scores on their rows. */
  tid?: string;
  matches: Match[];
  ctx: Ctx;
  settings: TvSettings;
  canEdit: boolean;
  editingId?: string | null;
  /** Keyboard selection (j / k): the row gets a visible marker. */
  selectedId?: string | null;
  onScore: (match: Match) => void;
  renderEditor?: (match: Match) => ReactNode;
  /** Overflow menu beside the score button (comment, history). */
  renderMenu?: (match: Match) => ReactNode;
  /** Desktop: pending points matches show their score boxes in the row (no Score button first). */
  quick?: QuickProps;
  /** Why a match cannot be scored yet (e.g. its league round is a draft): its score button is
   *  disabled with this text as a tooltip. Null or absent: it can be scored. */
  scoreLock?: (match: Match) => string | null;
  /** `false` when the tournament does not assign courts. */
  courts?: boolean;
}) {
  return (
    <MatchListFrame>
      {matches.map((m) => (
        <MatchRow
          key={m.id}
          tid={tid}
          match={m}
          ctx={ctx}
          settings={settings}
          canEdit={canEdit}
          courts={courts}
          selected={selectedId === m.id}
          editor={editingId === m.id ? renderEditor?.(m) : undefined}
          onScore={onScore}
          renderMenu={renderMenu}
          quick={quick}
          locked={scoreLock?.(m) ?? null}
        />
      ))}
    </MatchListFrame>
  );
}

const MatchRow = memo(function MatchRow({
  tid,
  match: m,
  ctx,
  settings,
  canEdit,
  courts,
  selected,
  editor,
  onScore,
  renderMenu,
  quick,
  locked,
}: {
  tid?: string;
  match: Match;
  ctx: Ctx;
  settings: TvSettings;
  canEdit: boolean;
  courts: boolean;
  selected: boolean;
  editor: ReactNode;
  onScore: (match: Match) => void;
  renderMenu?: (match: Match) => ReactNode;
  quick?: QuickProps;
  locked: string | null;
}) {
  // Subscribes the row to language changes, which the memo would otherwise hide.
  useLocale();
  const stored = useOutboxItem('admin', tid ?? '', m.id);
  const busy = useBusy(stored?.id);
  // While the first try runs the row looks as after any save.
  const item = canEdit && busy !== 'first' ? stored : undefined;
  const view = toMatchView(m, settings, ctx);
  const done = m.status === 'completed';
  const names = `${m.team1.join(' & ')} vs ${m.team2.join(' & ')}`;
  const inline = !!(
    canEdit &&
    view.ready &&
    !m.walkover &&
    !locked &&
    quick &&
    !done &&
    !item &&
    inputFormat(m, ctx, settings) === 'points'
  );
  return (
    <MatchCard
      match={view}
      courts={courts}
      selected={selected}
      editor={editor}
      actions={
        <Group gap={4} wrap="wrap">
          {canEdit && view.ready && !m.walkover && locked && (
            <Tooltip label={locked} withArrow>
              {/* A disabled button gets no pointer events; the span keeps the tooltip working. */}
              <span tabIndex={0} data-score-locked>
                <Button
                  size="touch"
                  variant="light"
                  color="gray"
                  leftSection={<IconCheck size={16} />}
                  aria-label={`${tx('Record score')}: ${names}`}
                  disabled
                >
                  {tx('Set score')}
                </Button>
              </span>
            </Tooltip>
          )}
          {canEdit && view.ready && !m.walkover && !inline && !locked && !item && (
            <Button
              size="touch"
              variant={done ? 'subtle' : 'light'}
              color={done ? 'gray' : 'court'}
              leftSection={done ? <IconPencil size={16} /> : <IconCheck size={16} />}
              aria-label={`${done ? tx('Edit score') : tx('Record score')}: ${names}`}
              data-score-action
              onClick={() => onScore(m)}
            >
              {done ? tx('Edit') : tx('Set score')}
            </Button>
          )}
          {canEdit && view.ready && renderMenu?.(m)}
        </Group>
      }
    >
      {(inline || m.comment || item) && (
        <>
          {item && (
            <UnsentScore
              item={item}
              match={m}
              onEdit={view.ready && !locked ? () => onScore(m) : undefined}
            />
          )}
          {inline && quick && (
            <QuickScore
              names={[m.team1.join(' & '), m.team2.join(' & ')]}
              total={pointsTarget(m, ctx, quick.totalPoints)}
              onSave={(payload) => quick.onSave(m, payload)}
              onMore={() => onScore(m)}
            />
          )}
          {m.comment && (
            <Text size="sm" c="dimmed" data-testid="match-comment">
              <IconMessage size={13} style={{ verticalAlign: '-2px' }} /> {m.comment}
            </Text>
          )}
        </>
      )}
    </MatchCard>
  );
});
