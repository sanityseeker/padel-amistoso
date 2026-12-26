import { lazy } from 'react';
import type { LeagueConfig } from '../../types';
import { SetupButton } from './SetupButton';

const LeagueSetupSheet = lazy(() => import('./LeagueSetupSheet'));

/** "Find your setup" of a Dynamic League in singles or with fixed pairs. */
export function LeagueSetup({
  value,
  onChange,
  players,
  rounds,
  teams,
}: {
  value: LeagueConfig;
  onChange: (values: Partial<LeagueConfig>) => void;
  /** Entries the organizer typed. */
  players: number;
  /** Planned rounds; 0 while they are rolling. */
  rounds: number;
  /** The entries are teams that the organizer composed. */
  teams: boolean;
}) {
  return (
    <SetupButton<LeagueConfig>
      read={() => value}
      write={onChange}
      sheet={(sheet) => (
        <LeagueSetupSheet
          {...sheet}
          value={value}
          players={players}
          rounds={rounds}
          teams={teams}
        />
      )}
    />
  );
}
