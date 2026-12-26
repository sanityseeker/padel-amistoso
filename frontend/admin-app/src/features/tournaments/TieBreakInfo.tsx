import { t as tx, useLocale } from '../../i18n';
import type { TournamentStatus } from '../../types';
import { InfoHeading } from '../../ui/InfoHeading';

/** How level rows of a group or league table are ordered. `sets`: matches are scored in sets. */
export function TieBreakInfo({
  rule,
  sets,
}: {
  rule: TournamentStatus['tie_rule'];
  sets: boolean;
}) {
  useLocale();
  // `difference`: events from before the matches between level players counted.
  const old = rule === 'difference';
  return (
    <InfoHeading title={tx('Tie-breaks')}>
      {old
        ? sets
          ? tx('Players level in the table are ordered by the overall set and game difference.')
          : tx('Players level in the table are ordered by the overall point difference.')
        : sets
          ? tx(
              'Players level in the table are ordered by the matches between them. If that does not decide it, or they have not all met, the overall set and game difference decides.',
            )
          : tx(
              'Players level in the table are ordered by the matches between them. If that does not decide it, or they have not all met, the overall point difference decides.',
            )}
    </InfoHeading>
  );
}
