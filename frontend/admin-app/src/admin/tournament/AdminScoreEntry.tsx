import { t as tx, useLocale } from '../../i18n';
import { useRef } from 'react';
import { formatRoundLabel } from '../../roundLabel';
import type { InputFormat, Match, TvSettings } from '../../types';
import { ResponsiveSheet } from '../../ui';
import { ScoreEntry, type ScoreRules } from '../../features/tournaments';
import { expectedOf } from '../../features/outbox/send';
import type { Expected } from '../../features/outbox/store';
import { useOutboxItem } from '../../features/outbox/useOutbox';
import { MatchFormat } from './MatchFormat';
import {
  canScoreSets,
  matchDecider,
  pointsTarget,
  scorePayloadOf,
  setsOnly,
  type Ctx,
  type MatchShape,
  type ScorePayload,
} from './scoring';
import { useReviewActions } from './useScoreActions';

export interface AdminScoreProps {
  tid: string;
  match: Match;
  ctx: Ctx;
  settings: TvSettings;
  totalPoints: number;
  /** `record` records or corrects a score; `resolve` overrides a disputed one. */
  purpose: 'record' | 'resolve';
  canClear: boolean;
  onClose: () => void;
  /** Phone: save, then open the next pending match. */
  onNext?: () => void;
  /** `expected` is the match as this form showed it. */
  onSubmit: (payload: ScorePayload, expected: Expected) => Promise<void> | void;
  /** Mexicano League: best-of and games per set, for the strict set check. */
  shape?: MatchShape;
}

function initialMode(p: AdminScoreProps): InputFormat {
  const { match, ctx, settings, purpose } = p;
  if (!canScoreSets(ctx)) return 'points';
  if (setsOnly(ctx)) return 'sets';
  if (purpose === 'resolve')
    return match.dispute_sets?.length || match.sets?.length ? 'sets' : 'points';
  return (
    match.format_override?.mode ??
    (match.sets?.length ? 'sets' : (settings.score_mode[ctx] ?? 'points'))
  );
}

export const scoreTitle = (purpose: 'record' | 'resolve', completed: boolean) =>
  purpose === 'resolve'
    ? tx('Override score')
    : completed
      ? tx('Edit score')
      : tx('Record match score');

// The organizer's ScoreEntry: wires a Match, its stage context and the per-match format override.
export function AdminScoreEntry(
  props: AdminScoreProps & { surface: 'sheet' | 'inline' | 'dialog' },
) {
  useLocale();
  const {
    tid,
    match,
    ctx,
    settings,
    totalPoints,
    purpose,
    canClear,
    onClose,
    onNext,
    onSubmit,
    surface,
    shape,
  } = props;
  const review = useReviewActions(tid);
  const resolve = purpose === 'resolve';
  // The match may change behind the open form; the score belongs to what was on screen.
  const seen = useRef<Expected | null>(expectedOf(match));
  // Editing an unsent score starts from that score.
  const unsent = useOutboxItem('admin', tid, match.id);
  const rules: ScoreRules = {
    modes: setsOnly(ctx) ? ['sets'] : canScoreSets(ctx) ? ['points', 'sets'] : ['points'],
    defaultMode: setsOnly(ctx) || settings.score_mode[ctx] === 'sets' ? 'sets' : 'points',
    total: pointsTarget(match, ctx, totalPoints),
    decider: matchDecider(match, settings),
    shape: setsOnly(ctx) ? shape : undefined,
    noLevel: ctx === 'pozo',
  };
  return (
    <ScoreEntry
      names={[match.team1.join(' & '), match.team2.join(' & ')]}
      meta={[formatRoundLabel(match.round_label), match.court].filter(Boolean).join(' · ')}
      rules={rules}
      // The score of a walkover is only a marker: a correction starts empty.
      initial={
        resolve || match.walkover
          ? null
          : (unsent?.payload ?? scorePayloadOf(match.score, match.sets))
      }
      initialMode={!resolve && unsent ? unsent.payload.kind : initialMode(props)}
      surface={surface}
      submitLabel={resolve ? tx('Resolve dispute') : tx('Save score')}
      onSubmit={(payload) => onSubmit(payload, seen.current ?? expectedOf(match))}
      onClose={onClose}
      onNext={resolve ? undefined : onNext}
      onClear={!resolve && canClear ? () => review.clear(match) : undefined}
      extra={
        // A Pozo ladder match has one format.
        resolve || ctx === 'pozo'
          ? undefined
          : ({ replacement, setMode }) => (
              <MatchFormat
                tid={tid}
                match={match}
                ctx={ctx}
                totalPoints={totalPoints}
                replacement={replacement}
                onApplied={(o) => {
                  // The organizer's own format change moves the match on: use the current one.
                  seen.current = null;
                  if (o?.mode) setMode(o.mode);
                }}
              />
            )
      }
    />
  );
}

// Phone: bottom sheet. Desktop: dialog (used for overrides and for scores opened from the review queue).
export function AdminScoreDialog(props: AdminScoreProps) {
  const sheet = <AdminScoreEntry {...props} surface="sheet" />;
  return (
    <ResponsiveSheet
      opened
      onClose={props.onClose}
      title={scoreTitle(props.purpose, props.match.status === 'completed')}
    >
      {sheet}
    </ResponsiveSheet>
  );
}
