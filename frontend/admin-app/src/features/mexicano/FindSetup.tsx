import { lazy } from 'react';
import type { MexicanoOptions } from './MexicanoOptions';
import { SetupButton } from './SetupButton';
import type { SetupContext, SetupValues } from './situations';

const SetupSheet = lazy(() => import('./SetupSheet'));

export { DialogEscapeLock } from './SetupButton';

export function FindSetup({
  value,
  onChange,
  context,
  fixedTeams,
  savedScores = false,
}: {
  value: MexicanoOptions;
  onChange: (next: MexicanoOptions) => void;
  context: SetupContext;
  fixedTeams: boolean;
  savedScores?: boolean;
}) {
  return (
    <SetupButton<Required<SetupValues>>
      read={() => ({ ...value, rounds: context.rounds, points: context.points })}
      // The options first: the drawer keeps the rounds in the same state object.
      write={({ rounds, points, ...options }) => {
        onChange({ ...value, ...options });
        if (rounds !== undefined) context.onRounds?.(rounds);
        if (points !== undefined) context.onPoints?.(points);
      }}
      savedScores={savedScores}
      sheet={(sheet) => (
        <SetupSheet
          {...sheet}
          value={value}
          context={context}
          fixedTeams={fixedTeams}
          savedScores={savedScores}
        />
      )}
    />
  );
}
