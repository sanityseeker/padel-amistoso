import { t as tx } from '../../i18n';
import type { LeagueConfig } from '../../types';
import { LEAGUE_DEFAULTS, MEXICANO_DEFAULTS, type MexicanoOptions } from './MexicanoOptions';
import { formatValue } from './situations';

// The cards of "Find your setup" for a Dynamic League, one for each setting. Every text is a literal
// tx() call, so scripts/check_react_i18n.py can see it.

export type LeagueCard = 'balance' | 'gap' | 'repeat' | 'participation';

/** The settings the cards own: two of the league, two of the pairing options. */
export type LeagueSetupValues = Pick<LeagueConfig, 'pairing_closeness' | 'min_participation_pct'> &
  Pick<MexicanoOptions, 'skill_gap' | 'teammate_repeat_weight'>;
export type LeagueKey = keyof LeagueSetupValues;

export const LEAGUE_KEYS: Record<LeagueCard, LeagueKey> = {
  balance: 'pairing_closeness',
  gap: 'skill_gap',
  repeat: 'teammate_repeat_weight',
  participation: 'min_participation_pct',
};

/** Singles and fixed pairs have one balance; rotating partners are paired with the weights. The
 *  minimum participation cannot change once the league exists. */
export const leagueCards = (fixedSides: boolean, running: boolean): LeagueCard[] => [
  ...(fixedSides ? (['balance'] as const) : (['gap', 'repeat'] as const)),
  ...(running ? [] : (['participation'] as const)),
];

/** Where each card puts its slider. The gap is in league points per match (0 to 3). */
export const LEAGUE_STARTS: Record<LeagueCard, number> = {
  balance: 25,
  gap: 1,
  repeat: 3,
  participation: 50,
};

export const LEAGUE_USUAL: LeagueSetupValues = {
  pairing_closeness: LEAGUE_DEFAULTS.pairing_closeness,
  min_participation_pct: LEAGUE_DEFAULTS.min_participation_pct,
  skill_gap: MEXICANO_DEFAULTS.skill_gap,
  teammate_repeat_weight: MEXICANO_DEFAULTS.teammate_repeat_weight,
};

/** The card: the setting it changes, and what that does in the league. */
export function leagueCardText(id: LeagueCard) {
  switch (id) {
    case 'balance':
      return {
        title: tx('Balance between new opponents and similar level'),
        text: tx('Meet as many opponents as possible, or play closer matches with some rematches.'),
      };
    case 'gap':
      return {
        title: tx('Skill gap limit'),
        text: tx('Players share a court with players of a similar level.'),
      };
    case 'repeat':
      return {
        title: tx('Teammate repeat weight'),
        text: tx('Players get a new partner more often.'),
      };
    case 'participation':
      return {
        title: tx('Minimum participation (%)'),
        text: tx('A player who misses many rounds ranks after the players who play regularly.'),
      };
  }
}

const cardOf = (key: LeagueKey) =>
  (Object.keys(LEAGUE_KEYS) as LeagueCard[]).find((id) => LEAGUE_KEYS[id] === key)!;

/** The settings that would get another value. */
export function leagueChanges(values: Partial<LeagueSetupValues>, current: LeagueSetupValues) {
  return (Object.keys(values) as LeagueKey[])
    .filter((key) => values[key] !== current[key])
    .map((key) => ({
      key,
      label: leagueCardText(cardOf(key)).title,
      now: formatValue(current[key]),
      next: formatValue(values[key]!),
      changedByUser: current[key] !== LEAGUE_USUAL[key],
    }));
}

/** What the setting means for the organizer's own numbers; nothing without them. */
export function leagueFact(
  id: LeagueCard,
  value: number,
  { players, rounds, teams }: { players: number; rounds: number; teams: boolean },
): string | null {
  if (!rounds) return null;
  if (id === 'balance' && value === 0 && players >= 2) {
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
  if (id === 'participation')
    return tx('If the most active player has {all} matches, the others need {n}.', {
      all: rounds,
      n: Math.ceil((rounds * value) / 100),
    });
  return null;
}
