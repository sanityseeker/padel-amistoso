import { lazy } from 'react';
import type { LeagueConfig } from '../../types';
import type { LeagueSetupValues } from './leagueSituations';
import { LEAGUE_DEFAULTS, MEXICANO_DEFAULTS, type MexicanoOptions } from './MexicanoOptions';
import { SetupButton } from './SetupButton';

const LeagueSetupSheet = lazy(() => import('./LeagueSetupSheet'));

/** "Find your setup" of a Dynamic League. */
export function LeagueSetup({
  league = LEAGUE_DEFAULTS,
  options = MEXICANO_DEFAULTS,
  onLeague,
  onOptions,
  players,
  rounds,
  teams,
  fixedSides,
  running = false,
}: {
  /** Give only the values that the cards of this league use. */
  league?: LeagueConfig;
  options?: MexicanoOptions;
  onLeague?: (values: Partial<LeagueConfig>) => void;
  onOptions?: (values: Partial<MexicanoOptions>) => void;
  /** Entries the organizer typed. */
  players: number;
  /** Planned rounds; 0 while they are rolling. */
  rounds: number;
  /** The entries are teams that the organizer composed. */
  teams: boolean;
  /** Singles or fixed pairs: the pairing balance applies, the pairing weights do not. */
  fixedSides: boolean;
  /** In the settings of a league that exists. */
  running?: boolean;
}) {
  const value: LeagueSetupValues = {
    pairing_closeness: league.pairing_closeness,
    min_participation_pct: league.min_participation_pct,
    skill_gap: options.skill_gap,
    teammate_repeat_weight: options.teammate_repeat_weight,
  };
  return (
    <SetupButton<LeagueSetupValues>
      read={() => value}
      write={({ skill_gap, teammate_repeat_weight, ...rest }) => {
        onLeague?.(rest);
        onOptions?.({
          ...(skill_gap !== undefined && { skill_gap }),
          ...(teammate_repeat_weight !== undefined && { teammate_repeat_weight }),
        });
      }}
      savedScores={running}
      sheet={(sheet) => (
        <LeagueSetupSheet
          {...sheet}
          value={value}
          players={players}
          rounds={rounds}
          teams={teams}
          fixedSides={fixedSides}
          running={running}
        />
      )}
    />
  );
}
