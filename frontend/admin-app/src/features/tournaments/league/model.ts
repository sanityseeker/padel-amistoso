import { localeTag, t as tx } from '../../../i18n';
import type {
  LeagueConfig,
  LeagueRound,
  LeagueRoundStatus,
  SetDecider,
  TournamentStatus,
} from '../../../types';
import type { MatchShape } from '../../../admin/tournament/scoring';

// Mexicano League helpers shared by the workspace, the Player Hub and the TV page.

export const isLeague = (status: Pick<TournamentStatus, 'mode'> | null | undefined) =>
  status?.mode === 'league';

/** The strict set check of a league match (best of 1 or 3, games per set). */
export const leagueShape = (config: LeagueConfig | null | undefined): MatchShape | undefined =>
  config ? { bestOf: config.best_of, gamesPerSet: config.games_per_set } : undefined;

/** A pending league match inherits the league's decider, not `tv_settings.set_decider`: the
 *  settings copy every score form reads gets the league's value. */
export function withLeagueDecider<T extends { set_decider?: SetDecider }>(
  settings: T,
  config: LeagueConfig | null | undefined,
): T {
  return config ? { ...settings, set_decider: config.decider } : settings;
}

/** `<input type="datetime-local">` value for unix seconds, in local time. */
export function toLocalInput(seconds: number | null | undefined): string {
  if (!seconds) return '';
  const d = new Date(seconds * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** Unix seconds for a `datetime-local` value; null when empty. */
export function fromLocalInput(value: string): number | null {
  if (!value) return null;
  const ms = new Date(value).getTime();
  return Number.isFinite(ms) ? Math.round(ms / 1000) : null;
}

/** "Tue 15 Jan, 20:00"; the year only when it is not this year. */
export function formatWhen(seconds: number): string {
  const date = new Date(seconds * 1000);
  return date.toLocaleString(localeTag(), {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

/** "Mon 16 Dec, 18:00 – Sun 22 Dec, 22:00", "Until …", "From …", or null without a window. */
export function windowText(round: Pick<LeagueRound, 'window_start' | 'deadline'>): string | null {
  const { window_start: start, deadline } = round;
  if (start && deadline) return `${formatWhen(start)} – ${formatWhen(deadline)}`;
  if (deadline) return tx('Until {date}', { date: formatWhen(deadline) });
  if (start) return tx('From {date}', { date: formatWhen(start) });
  return null;
}

export const roundStatusLabel = (status: LeagueRoundStatus) =>
  status === 'draft' ? tx('Draft') : status === 'published' ? tx('Published') : tx('Closed');

export const roundStatusTone = (status: LeagueRoundStatus) =>
  status === 'draft' ? 'warning' : status === 'published' ? 'live' : 'neutral';

// Engine messages that carry numbers or ids. Fixed messages are catalog keys and go through tx().
const PATTERNS: [RegExp, string][] = [
  [
    /^Close round (\d+) before drafting the next round$/,
    'Close round {n} before drafting the next round',
  ],
  [
    /^Close round (\d+) before publishing round \d+$/,
    'Close round {n} before publishing the next round',
  ],
  [
    /^Close round (\d+) before ending the league rounds$/,
    'Close round {n} before ending the league rounds',
  ],
  [/^Round (\d+) is already \w+$/, 'Round {n} is no longer a draft'],
  [/^Round (\d+) must be published before it is closed/, 'Publish round {n} before you close it'],
  [
    /^Round (\d+) is not the current or the next round$/,
    'Round {n} is not the current or the next round',
  ],
  [/^Round (\d+) is closed$/, 'Round {n} is closed'],
  [/^Need at least (\d+) available players/, 'Need at least {n} available players'],
  [
    /^Resolve every unplayed match before closing/,
    'Resolve every unplayed match before closing the round',
  ],
  [/^(\d+-\d+) is not a valid finished set$/, '{n} is not a valid finished set'],
  [/^(\d+-\d+) is not a valid match tie-break$/, '{n} is not a valid match tie-break'],
  [/^Player \S+ is flagged unavailable$/, 'A chosen player is flagged unavailable'],
  [
    /^Player \S+ is already in a match that stays$/,
    'A chosen player is already in a match that stays',
  ],
];

/** Translated text of a league API error. */
export function leagueErrorText(message: string): string {
  for (const [pattern, key] of PATTERNS) {
    const m = pattern.exec(message);
    if (m) return tx(key, { n: m[1] });
  }
  return tx(message);
}

/** Why a league match cannot be scored yet: its round is still a draft. Null when it can be. */
export function leagueScoreLock(
  rounds: Pick<LeagueRound, 'round_number' | 'status'>[] | null | undefined,
): ((match: { round_number?: number | null }) => string | null) | undefined {
  const drafts = new Set(
    (rounds ?? []).filter((r) => r.status === 'draft').map((r) => r.round_number),
  );
  if (!drafts.size) return undefined;
  return (match) =>
    drafts.has(match.round_number ?? 0) ? tx('Publish the round before scoring its matches') : null;
}
