import { t as tx } from '../../i18n';
import type { LeagueConfig } from '../../types';

// The situations of "Find your setup" for a Dynamic League in singles or with fixed pairs. Every
// text is a literal tx() call, so scripts/check_react_i18n.py can see it.

export const LEAGUE_SITUATIONS = ['many', 'balanced', 'close', 'missing'] as const;
export type LeagueSituationId = (typeof LEAGUE_SITUATIONS)[number];

/** The two settings these situations own. */
export type LeagueKey = 'pairing_closeness' | 'min_participation_pct';

export const leagueKey = (id: LeagueSituationId): LeagueKey =>
  id === 'missing' ? 'min_participation_pct' : 'pairing_closeness';

/** Where each situation puts its slider. */
export const LEAGUE_STARTS: Record<LeagueSituationId, number> = {
  many: 0,
  balanced: 25,
  close: 75,
  missing: 50,
};

export function leagueSituationText(id: LeagueSituationId) {
  switch (id) {
    case 'many':
      return {
        title: tx('Meet many opponents'),
        text: tx('Opponents can have different levels.'),
      };
    case 'balanced':
      return {
        title: tx('Closer matches, few rematches'),
        text: tx('Some opponents can meet twice.'),
      };
    case 'close':
      return {
        title: tx('Close matches first'),
        text: tx('The same opponents meet more often.'),
      };
    case 'missing':
      return {
        title: tx('Some players miss rounds'),
        text: tx('Players with less than half of the matches rank last.'),
      };
  }
}

export const leagueSettingLabel = (key: LeagueKey) =>
  key === 'pairing_closeness'
    ? tx('Balance between new opponents and similar level')
    : tx('Minimum participation (%)');

/** The settings that would get another value. */
export function leagueChanges(
  values: Partial<Pick<LeagueConfig, LeagueKey>>,
  current: LeagueConfig,
  usual: LeagueConfig,
) {
  return (Object.keys(values) as LeagueKey[])
    .filter((key) => values[key] !== current[key])
    .map((key) => ({
      key,
      label: leagueSettingLabel(key),
      now: String(current[key]),
      next: String(values[key]),
      changedByUser: current[key] !== usual[key],
    }));
}

/** What the situation means for the organizer's own numbers; nothing without them. */
export function leagueFact(
  id: LeagueSituationId,
  value: number,
  { players, rounds, teams }: { players: number; rounds: number; teams: boolean },
): string | null {
  if (!rounds) return null;
  if (id === 'many' && players >= 2) {
    const all = players - 1;
    // With an odd number, each side rests in some rounds.
    const met = players % 2 ? Math.ceil((rounds * all) / players) : rounds;
    const n = Math.min(all, met);
    return teams
      ? tx('In {rounds} rounds, each team meets up to {n} of {all} opponents.', { rounds, n, all })
      : tx('In {rounds} rounds, each player meets up to {n} of {all} opponents.', {
          rounds,
          n,
          all,
        });
  }
  if (id === 'missing')
    return tx('If the most active player has {all} matches, the others need {n}.', {
      all: rounds,
      n: Math.ceil((rounds * value) / 100),
    });
  return null;
}
