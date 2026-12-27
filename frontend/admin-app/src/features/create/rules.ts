import { t as tx } from '../../i18n';
import { formatRoundLabel } from '../../roundLabel';
import type { LobbyDetail } from '../../types';

export type TournamentKind = 'group_playoff' | 'mexicano' | 'playoff' | 'pozo';
export type EntryMode = 'individual' | 'team';
export type Sport = 'padel' | 'tennis';
/** The formats offered in the form. `league` (Dynamic League) is the `mexicano` API type with
 *  `league: true`: rounds over weeks, full matches in sets, no courts. */
export type FormatChoice = TournamentKind | 'league' | 'lobby';

export interface Team {
  /** Stable React key. */
  id: number;
  members: string[];
  /** Optional display name; the label falls back to the members joined with " & ". */
  name: string;
}

export interface EntryRules {
  /** The Individual / Team switch is shown. */
  choice: boolean;
  /** Teams are composed one by one (the team builder) instead of typing one name per line. */
  builder: boolean;
  /** The `team_mode` flag sent to the API. */
  teamMode: boolean;
}

// Entry mode and the API's `team_mode` do not line up one to one; the legacy form fixed these rules and
// the backend validates them (a padel play-off needs team_mode; padel Mexicano needs 4 individuals unless
// team_mode). Tennis flips the Mexicano meaning: "Team" there is the dynamic 2 v 2 pairing.
//   Group + Play-off   padel: Team = fixed teams, Individual = dynamic pairs;  tennis: always team_mode.
//   Mexicano           padel: Team = fixed teams;  tennis: Individual = 1 v 1 (team_mode), Team = 2 v 2.
//   Play-offs          padel: always teams;  tennis: Individual = singles, Team = pairs.
//   Pozo               padel: as Mexicano;  tennis: Singles (team_mode, no roster) or Doubles, which
//                      follows the padel Mexicano rule.
export function entryRules(
  kind: TournamentKind,
  sport: Sport,
  entry: EntryMode,
  convert: boolean,
  /** A tennis Pozo played 1 v 1; no other format reads it. */
  singles = false,
): EntryRules {
  const team = entry === 'team';
  if (kind === 'group_playoff')
    return { choice: true, builder: team, teamMode: sport === 'tennis' ? true : team };
  if (kind === 'pozo')
    return singles
      ? { choice: false, builder: false, teamMode: true }
      : { choice: true, builder: team, teamMode: team };
  if (kind === 'mexicano') {
    if (sport === 'tennis')
      // The builder is for composing fixed teams; tennis "Team" is dynamic pairing of individuals.
      // A lobby conversion is the exception: it forms the teams from the registrants.
      return { choice: true, builder: convert && team, teamMode: convert ? true : !team };
    return { choice: true, builder: team, teamMode: team };
  }
  if (sport === 'tennis') return { choice: true, builder: team, teamMode: team };
  return { choice: false, builder: true, teamMode: true };
}

export const defaultEntry = (kind: TournamentKind, sport: Sport): EntryMode =>
  kind === 'playoff' && sport === 'padel' ? 'team' : 'individual';

/** The Individual / Team choice behind a stored `team_mode`; `null` when it does not tell them apart
 *  (tennis Group + Play-off is always `team_mode`). */
export function entryFromTeamMode(
  kind: TournamentKind,
  sport: Sport,
  teamMode: boolean,
): EntryMode | null {
  if (sport === 'tennis' && kind === 'group_playoff') return null;
  // Tennis Mexicano: "Individual" plays 1 v 1, which the server stores as `team_mode`.
  const team = sport === 'tennis' && kind === 'mexicano' ? !teamMode : teamMode;
  return team ? 'team' : 'individual';
}

/** A tennis Pozo played 1 v 1. `team_mode` is also true for fixed teams; only those have a roster. */
export const isSinglesPozo = (
  kind: TournamentKind,
  sport: Sport,
  teamMode: boolean,
  hasRoster: boolean,
) => kind === 'pozo' && sport === 'tennis' && teamMode && !hasRoster;

export const clean = (value: string) => value.trim();
export const teamLabel = (team: Team) =>
  clean(team.name) || team.members.map(clean).filter(Boolean).join(' & ');
export const filledTeams = (teams: Team[]) =>
  teams.filter((team) => team.members.some((m) => clean(m)));
export const teamMembers = (team: Team) => team.members.map(clean).filter(Boolean);
export const uniquePlayers = (teams: Team[]) => [
  ...new Set(filledTeams(teams).flatMap((team) => teamMembers(team))),
];

let teamSeq = 0;
export const newTeam = (members: string[] = ['', '']): Team => ({
  id: ++teamSeq,
  members,
  name: '',
});

/** Each confirmed partner pair of a lobby once, as names, in sign-up order. Empty with the switch off. */
export function lobbyPairs(lobby: LobbyDetail): [string, string][] {
  if (!lobby.partner_signup) return [];
  const names = new Map(lobby.registrants.map((r) => [r.player_id, r.player_name]));
  const seen = new Set<string>();
  const out: [string, string][] = [];
  for (const r of lobby.registrants) {
    const partner = r.partner?.status === 'confirmed' ? r.partner.player_id : null;
    const name = partner ? names.get(partner) : undefined;
    if (!partner || !name || seen.has(r.player_id)) continue;
    seen.add(partner);
    out.push([r.player_name, name]);
  }
  return out;
}

/**
 * The teams of a lobby conversion after the selection went from `before` to `after`: deselected
 * players leave their slot, and a pair that is now fully selected becomes a team. A pair that was
 * already selected is left alone, so one the organizer split by hand stays split.
 */
export function syncTeams(
  teams: Team[],
  pairs: [string, string][],
  before: Set<string>,
  after: Set<string>,
): Team[] {
  const left = teams.map((team) => ({
    ...team,
    members: team.members.map((m) => (before.has(m) && !after.has(m) ? '' : m)),
  }));
  const taken = new Set(left.flatMap(teamMembers));
  const added = pairs
    .filter(
      (pair) =>
        pair.every((n) => after.has(n) && !taken.has(n)) && pair.some((n) => !before.has(n)),
    )
    .map((pair) => newTeam([...pair]));
  const filled = filledTeams([...left, ...added]);
  return filled.length ? filled : [newTeam(), newTeam()];
}

/** Deal `pool` into full teams, keeping the confirmed pairs together. Leftovers stay out. */
export function dealTeams(pool: string[], pairs: [string, string][], size: number): string[][] {
  const inPool = new Set(pool);
  const kept = size === 2 ? pairs.filter((pair) => pair.every((n) => inPool.has(n))) : [];
  const paired = new Set(kept.flat());
  const rest = pool.filter((n) => !paired.has(n));
  const out: string[][] = kept.map((pair) => [...pair]);
  for (let i = 0; i + size - 1 < rest.length; i += size) out.push(rest.slice(i, i + size));
  return out;
}

export const defaultGroupName = (index: number) => String.fromCharCode(65 + (index % 26));

/** Split into groups: snake-draft when strengths are known, otherwise shuffle and deal. */
export interface GroupDraw {
  name: string;
  players: string[];
}
/** Strengths are on the ELO scale; a player without one starts here (the backend's DEFAULT_RATING). */
export const DEFAULT_STRENGTH = 1000;

/** A fixed team's strength, as the backend seeds it: 0.4 × stronger + 0.6 × weaker for a pair. */
export function teamStrength(values: number[]): number {
  if (!values.length) return DEFAULT_STRENGTH;
  if (values.length === 2) {
    const [low, high] = [Math.min(...values), Math.max(...values)];
    return 0.4 * high + 0.6 * low;
  }
  return values.reduce((sum, v) => sum + v, 0) / values.length;
}

/**
 * How a new tournament is seeded: `elo` prefills each linked player's club or community rating (any
 * value can be edited), `manual` uses only the strengths typed in, `none` seeds nothing.
 */
export type Seeding = 'elo' | 'manual' | 'none';

export function drawGroups(
  names: string[],
  groupNames: string[],
  strengths?: Record<string, number> | null,
): GroupDraw[] {
  const count = Math.max(1, groupNames.length);
  const rated = !!strengths && Object.keys(strengths).length > 0;
  const order = [...names];
  if (rated)
    order.sort((a, b) => (strengths![b] ?? DEFAULT_STRENGTH) - (strengths![a] ?? DEFAULT_STRENGTH));
  else
    for (let i = order.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [order[i], order[j]] = [order[j]!, order[i]!];
    }
  const buckets: string[][] = Array.from({ length: count }, () => []);
  if (rated) {
    let at = 0;
    let dir = 1;
    for (const player of order) {
      buckets[at]!.push(player);
      const next = at + dir;
      if (next >= count || next < 0) dir *= -1;
      else at = next;
    }
  } else order.forEach((player, i) => buckets[i % count]!.push(player));
  return buckets.map((players, i) => ({
    name: clean(groupNames[i] ?? '') || defaultGroupName(i),
    players,
  }));
}

/** Matches in a fixed-team group: everyone plays everyone once. */
export const groupMatches = (size: number) => Math.floor((size * (size - 1)) / 2);

/**
 * Matches in one round of a rotating-partner group (one 2v2 per four players). These groups have no
 * fixed total: the organizer generates rounds one at a time and can start the play-offs whenever.
 */
export const groupRoundMatches = (size: number) => Math.floor(size / 4);

/** Group sizes when `n` entries are dealt into `count` groups (sizes differ by at most one). */
export const groupSizes = (n: number, count: number) =>
  Array.from(
    { length: Math.max(1, count) },
    (_, i) => Math.floor(n / Math.max(1, count)) + (i < n % Math.max(1, count) ? 1 : 0),
  );

/** Matches of each fixed side in the group stage, as "3" or "2–3": everyone else in its group. */
export function matchesPerSide(sizes: number[]): string {
  const counts = (sizes.length ? sizes : [0]).map((size) => Math.max(0, size - 1));
  const low = Math.min(...counts);
  const high = Math.max(...counts);
  return low === high ? String(low) : `${low}–${high}`;
}

/** Players who rest in one round of rotating-partner groups: those left over after fours. */
export const restsPerRound = (sizes: number[]) => sizes.reduce((sum, size) => sum + (size % 4), 0);

/** Who plays a Pozo round, counted in entries (players, or teams in team mode). A court holds 4
 *  players or 2 teams, and a ladder needs 2 courts. */
export function pozoSize(entries: number, courts: number, teamMode: boolean) {
  const perCourt = teamMode ? 2 : 4;
  const used = Math.min(courts, Math.floor(entries / perCourt));
  return {
    min: 2 * perCourt,
    ready: used >= 2,
    play: used * perCourt,
    rest: entries - used * perCourt,
  };
}

/** The rounds that change partners, up to `last`: 1+every, 1+2*every, ... */
export function partnerRounds(every: number, last: number): number[] {
  const out: number[] = [];
  for (let round = 1 + every; every > 0 && round <= last; round += every) out.push(round);
  return out;
}

export const nextPowerOfTwo = (n: number) => 2 ** Math.ceil(Math.log2(Math.max(1, n)));

export type BracketFormat = 'single' | 'double' | 'espejo';

/** "Number of winners" choices for a single-elimination bracket of `n` teams. */
export function winnerOptions(n: number): { value: number; label: string }[] {
  if (n < 2) return [{ value: 1, label: tx('1 — Champion (Final)') }];
  const half = Math.max(1, nextPowerOfTwo(n) / 2);
  const out: { value: number; label: string }[] = [];
  for (let k = 1; k <= half; k *= 2)
    out.push({
      value: k,
      label:
        k === 1
          ? tx('1 — Champion (Final)')
          : k === 2
            ? tx('{n} — after Semi-Finals', { n: k })
            : k === 4
              ? tx('{n} — after Quarter-Finals', { n: k })
              : tx('{n} — after {stage}', { n: k, stage: formatRoundLabel(`Round of ${k * 2}`) }),
    });
  if (n >= 4) out.push({ value: 3, label: tx('3 — Semi-Finals + 3rd-place match') });
  return out.sort((a, b) => a.value - b.value);
}

/** Total matches of a play-off bracket of `n` teams (the same estimate the legacy form showed). */
export function bracketMatches(
  n: number,
  format: BracketFormat,
  winners: number,
  thirdPlace: boolean,
): number {
  if (n < 2) return 0;
  const third = thirdPlace && n >= 4 ? 1 : 0;
  if (format === 'double') return 2 * (n - 1);
  if (format === 'espejo') return n - 1 + Math.max(0, n - nextPowerOfTwo(n) / 2 - 1) + third;
  // Single elimination: fewer winners cut the last rounds (N - 1 matches; 3 winners drop only the final).
  const removed = winners === 3 ? 1 : Math.max(0, winners - 1);
  return n - 1 - removed + third;
}

/** Matches played at the same time, round by round, in a single-elimination bracket of `n` teams. */
export function singleSequence(n: number, winners = 1, thirdPlace = false): number[] {
  if (n < 2) return [];
  const p = nextPowerOfTwo(n);
  let seq: number[] = [];
  const first = n - p / 2;
  if (first > 0) seq.push(first);
  for (let r = p / 4; r >= 1; r = Math.floor(r / 2)) seq.push(r);
  const cut = winners === 3 ? 1 : Math.round(Math.log2(Math.max(1, winners)));
  if (cut > 0 && seq.length > cut) seq = seq.slice(0, seq.length - cut);
  if (thirdPlace && n >= 4) {
    if (winners === 3) seq.push(1);
    else seq[seq.length - 1] = (seq[seq.length - 1] ?? 0) + 1;
  }
  return seq;
}

/** Winners and losers bracket of a double-elimination bracket, as matches per round. */
export function doubleSequences(n: number): { wb: number[]; lb: number[] } {
  if (n < 2) return { wb: [1], lb: [] };
  const wb = singleSequence(n);
  const during: number[] = [];
  let teams = wb[0] ?? 0;
  for (let k = 1; k < wb.length; k++) {
    const matches = Math.floor(teams / 2);
    during.push(matches);
    teams = teams - matches + wb[k]!;
  }
  const after: number[] = [];
  while (teams > 1) {
    const matches = Math.floor(teams / 2);
    after.push(matches);
    teams -= matches;
  }
  return { wb, lb: [...during, ...after] };
}

/** Mirror (Espejo): all teams play a bracket, the first-round losers play a second one. */
export function espejoSequences(n: number, thirdPlace = false): { wb: number[]; lb: number[] } {
  const losers = n - nextPowerOfTwo(n) / 2;
  return {
    wb: singleSequence(n, 1, thirdPlace),
    lb: losers >= 2 ? singleSequence(losers) : [],
  };
}

/** "4/round" when every round is the same size, else "4 → 2 → 1". */
export const sequenceText = (seq: number[]) =>
  !seq.length ? '' : seq.every((v) => v === seq[0]) ? `${seq[0]}/round` : seq.join(' → ');

const KIND_LABELS: Record<TournamentKind | 'lobby', string> = {
  group_playoff: 'GP',
  mexicano: 'Mexicano',
  playoff: 'Playoffs',
  pozo: 'Pozo',
  lobby: 'Lobby',
};

/** The date as `defaultTitle` writes it. */
export const titleDate = (date: Date = new Date()) =>
  date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });

/** The suggested name of a new event: club, sport, format and the event's date, or today's when none is set. */
export function defaultTitle(
  kind: TournamentKind | 'lobby',
  sport: string,
  clubName?: string | null,
  entry?: EntryMode | 'singles' | 'doubles' | null,
  league = false,
  eventDate?: Date,
): string {
  const date = titleDate(eventDate);
  const labels = {
    team: 'Teams',
    individual: 'Individual',
    singles: 'Singles',
    doubles: 'Doubles',
  };
  const entryLabel = entry ? labels[entry] : null;
  const kindLabel = league ? 'Dynamic League' : KIND_LABELS[kind];
  return [clubName, sport === 'tennis' ? 'Tennis' : 'Padel', kindLabel, entryLabel, date]
    .filter(Boolean)
    .join(' · ');
}
