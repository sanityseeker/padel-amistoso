import { SegmentedControl, Stack } from '@mantine/core';
import { t as tx, useLocale } from '../../../i18n';
import type { Entry } from '../../../player/types';
import type { Sport } from '../stats';
import { ScopePicker } from './ScopePicker';

// The Hub's filters, at the top of every Hub page so a player sees what the page is narrowed to
// before reading it: the community or club (ratings, leaderboard and history) and, on pages that
// split by sport, padel, tennis or all. Both choices are kept across pages and visits.
export function HubFilters({
  scope,
  scopeOptions,
  liveEntries,
  onScope,
  sport,
  fallbackSport,
  sports,
  onSport,
  showSport,
  withAll,
}: {
  scope: string;
  scopeOptions: { value: string; label: string }[];
  liveEntries: Entry[];
  onScope: (scope: string) => void;
  /** The saved filter. */
  sport: Sport | 'all';
  /** Highlighted on a page without All (Ratings) while the saved filter is All. */
  fallbackSport: Sport;
  sports: Sport[];
  onSport: (sport: Sport | 'all') => void;
  showSport: boolean;
  /** Offer All as the first option (not on Ratings, which shows one sport at a time). */
  withAll: boolean;
}) {
  useLocale();
  const withScope = scopeOptions.length > 1;
  const withSport = showSport && sports.length > 1;
  if (!withScope && !withSport) return null;
  return (
    <Stack gap="sm" data-testid="hub-filters">
      {withScope && (
        <ScopePicker
          scope={scope}
          options={scopeOptions}
          onScope={onScope}
          liveEntries={liveEntries}
        />
      )}
      {withSport && (
        <SegmentedControl
          style={{ alignSelf: 'flex-end' }}
          value={sport === 'all' && !withAll ? fallbackSport : sport}
          onChange={(v) => onSport(v as Sport | 'all')}
          aria-label={tx('Sport')}
          data={[
            ...(withAll ? [{ value: 'all', label: tx('All') }] : []),
            { value: 'padel', label: tx('Padel') },
            { value: 'tennis', label: tx('Tennis') },
          ]}
        />
      )}
    </Stack>
  );
}
