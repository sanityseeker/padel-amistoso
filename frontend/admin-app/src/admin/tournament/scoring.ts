import type {
  InputFormat,
  Match,
  MatchData,
  Score,
  SetDecider,
  Tournament,
  TournamentStatus,
  TvSettings,
  WorkspaceTournament,
} from '../../types';
import type { TournamentPrefix } from './query';

// Scoring contexts.
// `mex-league`: Mexicano League rounds, scored in sets only (`/mex/record-tennis`).
// `pozo`: ladder rounds, one score only.
export type Ctx =
  | 'gp-group'
  | 'gp-playoff'
  | 'mex'
  | 'mex-league'
  | 'mex-playoff'
  | 'po-playoff'
  | 'pozo'
  | 'pozo-playoff';

export interface TournamentPageData {
  type: Tournament['type'];
  /** When the server sent this, on the device's clock (countdowns start from it). */
  fetchedAt?: number;
  prefix: TournamentPrefix;
  /** The caller's rights on this tournament (booleans from the server, never the owner's name). */
  access: { canEdit: boolean; isOwnerOrAdmin: boolean };
  /** The list entry; null unless the caller may edit. */
  tournament: WorkspaceTournament | null;
  status: TournamentStatus;
  data: MatchData;
  settings: TvSettings;
  groupStage: boolean;
  path: string;
  ctx: Ctx;
  /** Group+Play-off after the group stage: the group standings and matches, read-only. */
  groups?: MatchData;
  /** Mexicano that ended without play-offs: the round history (`/mex/matches`), read-only. */
  rounds?: MatchData;
}

// `decider` on a sets payload is the third-set format the entry form ended in (a player may choose it).
export type ScorePayload =
  { kind: 'points'; score: Score } | { kind: 'sets'; sets: Score[]; decider?: SetDecider };

/** The entry formats a player can choose between: points, sets, or sets with a match tie-break. */
export type FormatKey = 'points' | 'sets' | 'sets_tb';
export const formatKeyOf = (mode: InputFormat, decider: SetDecider): FormatKey =>
  mode !== 'sets' ? 'points' : decider === 'match_tiebreak' ? 'sets_tb' : 'sets';
export type SetRow = [string, string];

export const DEFAULT_SETTINGS: TvSettings = {
  score_mode: {},
  set_decider: 'full_set',
  score_confirmation: 'immediate',
};

const ENDPOINTS: Record<Ctx, { points: string; sets: string | null }> = {
  'gp-group': { points: 'gp/record-group', sets: 'gp/record-group-tennis' },
  'gp-playoff': { points: 'gp/record-playoff', sets: 'gp/record-playoff-tennis' },
  mex: { points: 'mex/record', sets: null },
  'mex-league': { points: 'mex/record', sets: 'mex/record-tennis' },
  'mex-playoff': { points: 'mex/record-playoff', sets: 'mex/record-playoff-tennis' },
  'po-playoff': { points: 'po/record', sets: 'po/record-tennis' },
  pozo: { points: 'pozo/record', sets: null },
  'pozo-playoff': { points: 'pozo/record-playoff', sets: 'pozo/record-playoff-tennis' },
};

export const canScoreSets = (ctx: Ctx) => ENDPOINTS[ctx].sets !== null;
/** League matches take sets only; there is no points entry. */
export const setsOnly = (ctx: Ctx) => ctx === 'mex-league';

export function recordRequest(tid: string, ctx: Ctx, matchId: string, payload: ScorePayload) {
  const entry = ENDPOINTS[ctx];
  if (payload.kind === 'sets')
    return {
      path: `/tournaments/${tid}/${entry.sets}`,
      body: { match_id: matchId, sets: payload.sets },
    };
  return {
    path: `/tournaments/${tid}/${entry.points}`,
    body: { match_id: matchId, score1: payload.score[0], score2: payload.score[1] },
  };
}

// Input mode a form opens in: the match's own override, else the format of the stored score,
// else the stage default (tv_settings.score_mode).
export function inputFormat(match: Match, ctx: Ctx, settings: TvSettings): InputFormat {
  if (!canScoreSets(ctx)) return 'points';
  if (setsOnly(ctx)) return 'sets';
  return (
    match.format_override?.mode ??
    (match.sets?.length ? 'sets' : null) ??
    settings.score_mode[ctx] ??
    'points'
  );
}

export const matchDecider = (match: Match, settings: TvSettings): SetDecider =>
  match.effective_decider ?? settings.set_decider ?? 'full_set';

// Mexicano round scores must add up to this; 0 means there is no sum rule.
export const pointsTarget = (match: Match, ctx: Ctx, total = 0) =>
  ctx === 'mex'
    ? (match.effective_points_target ?? match.format_override?.points_target ?? total)
    : 0;

// The deciding set of a full-length match: the third of three.
export const isTiebreakSet = (index: number, count: number, decider: SetDecider) =>
  decider === 'match_tiebreak' && count === 3 && index === 2;

// "6-4 3-6 [10-8]": a match tie-break is bracketed, as in the backend's format_sets.
export function formatSets(sets: Score[], decider: SetDecider, sep = ' '): string {
  return sets
    .map((s, i) =>
      isTiebreakSet(i, sets.length, decider) ? `[${s[0]}-${s[1]}]` : `${s[0]}-${s[1]}`,
    )
    .join(sep);
}

export function formatScore(score: Score | null, sets: Score[] | null, decider: SetDecider) {
  if (sets?.length) return formatSets(sets, decider);
  return score ? `${score[0]}-${score[1]}` : '-';
}

// Rows with both boxes empty/zero are skipped, as in the legacy form.
export function parseSets(rows: SetRow[]): Score[] {
  return rows
    .map((r): Score => [Number(r[0]) || 0, Number(r[1]) || 0])
    .filter((s) => s[0] !== 0 || s[1] !== 0);
}

export type ScoreError =
  | { code: 'no-sets' }
  | { code: 'tied'; n: number }
  | { code: 'third' }
  | { code: 'winner' }
  | { code: 'tiebreak' }
  | { code: 'shape'; n: number }
  | { code: 'extra' }
  | { code: 'sum'; target: number }
  | { code: 'level' }
  | { code: 'empty' };

/** League match format: strict set shapes (6-4, 7-5, 7-6 for 6-game sets) in a best-of-1 or best-of-3 match. */
export interface MatchShape {
  bestOf: 1 | 3;
  gamesPerSet: number;
}

// Mirrors validate_set_scores and validate_decider_sets in the backend; the page words the errors.
// With `shape` (a league match) it mirrors validate_match_sets: every set finished, the match over.
export function validateSets(
  sets: Score[],
  decider: SetDecider,
  shape?: MatchShape,
): ScoreError | null {
  if (!sets.length) return { code: 'no-sets' };
  for (const [i, s] of sets.entries()) if (s[0] === s[1]) return { code: 'tied', n: i + 1 };
  if (shape) return validateMatchShape(sets, decider, shape);
  const won1 = sets.filter((s) => s[0] > s[1]).length;
  const won2 = sets.filter((s) => s[1] > s[0]).length;
  if (sets.length >= 3 && sets[0][0] > sets[0][1] === sets[1][0] > sets[1][1])
    return { code: 'third' };
  if (won1 === won2) return { code: 'winner' };
  if (decider === 'match_tiebreak' && sets.length === 3) {
    const hi = Math.max(...sets[2]);
    const lo = Math.min(...sets[2]);
    if (hi < 10 || hi - lo < 2) return { code: 'tiebreak' };
  }
  return null;
}

function validateMatchShape(
  sets: Score[],
  decider: SetDecider,
  { bestOf, gamesPerSet: g }: MatchShape,
): ScoreError | null {
  const need = Math.floor(bestOf / 2) + 1;
  if (sets.length > bestOf) return { code: 'extra' };
  let won1 = 0;
  let won2 = 0;
  for (const [i, s] of sets.entries()) {
    if (Math.max(won1, won2) >= need) return { code: 'third' };
    const hi = Math.max(...s);
    const lo = Math.min(...s);
    if (decider === 'match_tiebreak' && sets.length === bestOf && i === bestOf - 1) {
      if (hi < 10 || hi - lo < 2 || (hi > 10 && hi - lo !== 2)) return { code: 'tiebreak' };
    } else if (!((hi === g && lo <= g - 2) || (hi === g + 1 && (lo === g - 1 || lo === g))))
      return { code: 'shape', n: i + 1 };
    if (s[0] > s[1]) won1 += 1;
    else won2 += 1;
  }
  return Math.max(won1, won2) < need ? { code: 'winner' } : null;
}

/** `noLevel`: a Pozo ladder match cannot end level. */
export function validatePoints(boxes: SetRow, target: number, noLevel = false): ScoreError | null {
  if (boxes[0] === '' || boxes[1] === '') return { code: 'empty' };
  if (noLevel && Number(boxes[0]) === Number(boxes[1])) return { code: 'level' };
  if (target > 0 && Number(boxes[0]) + Number(boxes[1]) !== target) return { code: 'sum', target };
  return null;
}

// Every match list inside the page query, so one function can patch a match everywhere it appears.
export function mapMatches(data: MatchData, fn: (m: Match) => Match): MatchData {
  const out: MatchData = { ...data };
  for (const key of ['current_matches', 'all_matches', 'pending'] as const)
    if (data[key]) out[key] = data[key].map(fn);
  if (Array.isArray(data.matches)) out.matches = data.matches.map(fn);
  else if (data.matches)
    out.matches = Object.fromEntries(
      Object.entries(data.matches).map(([k, list]) => [k, list.map(fn)]),
    );
  return out;
}

export function allMatches(data: MatchData): Match[] {
  const raw = data.all_matches || data.matches || [];
  return Array.isArray(raw) ? raw : Object.values(raw).flat();
}

export type ReviewKind = 'dispute' | 'pending' | 'format';
export interface ReviewItem {
  match: Match;
  kind: ReviewKind;
}

// Review-queue rules, including parked off-format scores.
export function reviewItems(matches: Match[], settings: TvSettings): ReviewItem[] {
  const items: ReviewItem[] = [];
  for (const match of matches) {
    if (match.disputed) items.push({ match, kind: 'dispute' });
    else if (match.format_review) items.push({ match, kind: 'format' });
    else if (
      settings.score_confirmation !== 'immediate' &&
      match.status !== 'completed' &&
      match.score &&
      match.scored_by &&
      !match.score_confirmed
    )
      items.push({ match, kind: 'pending' });
  }
  return items;
}

export const scorePayloadOf = (
  score: Score | null | undefined,
  sets: Score[] | null | undefined,
): ScorePayload | null =>
  sets?.length ? { kind: 'sets', sets } : score ? { kind: 'points', score } : null;

// What the list shows while a save is in flight; the server's totals replace it on refetch.
export function optimisticMatch(match: Match, payload: ScorePayload): Match {
  const score: Score =
    payload.kind === 'points'
      ? payload.score
      : [payload.sets.reduce((n, s) => n + s[0], 0), payload.sets.reduce((n, s) => n + s[1], 0)];
  return {
    ...match,
    status: 'completed',
    score,
    sets: payload.kind === 'sets' ? payload.sets : null,
    walkover: false,
    scored_by: null,
    score_confirmed: true,
    disputed: false,
    dispute_score: null,
    dispute_sets: null,
    format_review: false,
  };
}

/** True when the page shows a finished Mexicano's round history instead of a bracket. */
export const historyOnly = (page: TournamentPageData) =>
  !!page.rounds && !allMatches(page.data).length;

/** The matches the workspace lists and counts: the bracket's, or the round history of a Mexicano
    that never had one. Group matches of a Group+Play-off are deliberately not part of it. */
export const pageMatches = (page: TournamentPageData): Match[] =>
  historyOnly(page) && page.rounds ? allMatches(page.rounds) : allMatches(page.data);
