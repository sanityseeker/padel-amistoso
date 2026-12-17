import { Stack, Text } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import {
  bracketMatches,
  doubleSequences,
  espejoSequences,
  nextPowerOfTwo,
  sequenceText,
  singleSequence,
} from '../../features/create/rules';

export type PlayoffFormat = 'single' | 'double' | 'espejo' | 'split';

/** Number of matches and the matches per round of the bracket being set up. */
export function PlayoffEstimate({
  format,
  entries,
  winners = 1,
  thirdPlace = false,
  silver,
}: {
  format: PlayoffFormat;
  /** Bracket entries (teams); for a split, the Gold bracket. */
  entries: number;
  winners?: number;
  thirdPlace?: boolean;
  /** Split only: the Silver bracket. */
  silver?: { entries: number; thirdPlace: boolean };
}) {
  useLocale();
  if (entries < 2 || (silver && silver.entries < 2)) return null;
  const brackets: [label: string, sequence: number[]][] = silver
    ? [
        [tx('Gold'), singleSequence(entries, 1, thirdPlace)],
        [tx('Silver'), singleSequence(silver.entries, 1, silver.thirdPlace)],
      ]
    : format === 'single' || format === 'split'
      ? [['', singleSequence(entries, winners, thirdPlace)]]
      : (() => {
          const seq =
            format === 'double' ? doubleSequences(entries) : espejoSequences(entries, thirdPlace);
          return [
            [tx('Winners bracket'), seq.wb],
            [tx('Losers bracket'), seq.lb],
          ];
        })();
  const matches = silver
    ? bracketMatches(entries, 'single', 1, thirdPlace) +
      bracketMatches(silver.entries, 'single', 1, silver.thirdPlace)
    : bracketMatches(entries, format === 'split' ? 'single' : format, winners, thirdPlace);
  const byes =
    nextPowerOfTwo(entries) -
    entries +
    (silver ? nextPowerOfTwo(silver.entries) - silver.entries : 0);
  return (
    <Stack gap={2} data-testid="playoff-estimate">
      <Text size="sm" fw={600}>
        {tx('{n} matches', { n: matches })}
        {silver && ` · ${tx('Gold')} ${entries} · ${tx('Silver')} ${silver.entries}`}
        {byes > 0 && ` · ${tx('Byes: {n}', { n: byes })}`}
      </Text>
      {brackets
        .filter(([, seq]) => seq.length)
        .map(([label, seq]) => (
          <Text key={label + seq.join()} size="xs" c="dimmed">
            {label ? `${label}: ` : ''}
            {sequenceText(seq)}
          </Text>
        ))}
    </Stack>
  );
}
