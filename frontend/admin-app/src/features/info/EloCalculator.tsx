import { useState } from 'react';
import {
  Input,
  NumberInput,
  SegmentedControl,
  SimpleGrid,
  Stack,
  Text,
  Title,
} from '@mantine/core';
import { useDebouncedValue } from '@mantine/hooks';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import {
  parseSets,
  validatePoints,
  validateSets,
  type ScoreError,
  type SetRow,
} from '../../admin/tournament/scoring';
import { t as tx, useLocale } from '../../i18n';
import { InfoHeading, Notice, ScoreStepper, StatTile } from '../../ui';
import { errorText } from '../tournaments/ScoreEntry';
import classes from '../tournaments/ScoreEntry.module.css';
import { fetchEloExample, type EloExampleBody } from './eloExample';

export interface EloStart {
  rating: number;
  matches: number;
  sport: 'padel' | 'tennis';
}

type Format = EloExampleBody['score_format'];
type Value = number | string;

const EMPTY: SetRow = ['', ''];
const whole = (value: Value, max: number) =>
  typeof value === 'number' && Number.isInteger(value) && value >= 0 && value <= max;

/** The score as the request takes it, or why it cannot be rated yet. Nothing typed is no error. */
function readScore(
  format: Format,
  points: SetRow,
  sets: SetRow[],
): { score?: Pick<EloExampleBody, 'points' | 'sets'>; error?: ScoreError } {
  if (format === 'points') {
    if (points.every((box) => box === '')) return {};
    const error = validatePoints(points, 0);
    return error ? { error } : { score: { points: points.map(Number) } };
  }
  const bestOf = format === 'one_set' ? 1 : 3;
  const rows = sets.slice(0, bestOf);
  if (rows.every((row) => row.every((box) => box === ''))) return {};
  // A half-filled set must not count its empty box as 0.
  if (rows.some((row) => (row[0] === '') !== (row[1] === ''))) return { error: { code: 'empty' } };
  const parsed = parseSets(rows);
  // As the server reads it: a third set that reaches 10 is a match tie-break.
  const decider =
    parsed.length === 3 && Math.max(...parsed[2]!) >= 10 ? 'match_tiebreak' : 'full_set';
  const error = validateSets(parsed, decider, { bestOf, gamesPerSet: 6 });
  return error ? { error } : { score: { sets: parsed } };
}

// What one match would do to a rating, with the formula that rates real matches. The player who asks
// is always side 1.
export function EloCalculator({ start }: { start?: EloStart }) {
  useLocale();
  const [doubles, setDoubles] = useState(start?.sport !== 'tennis');
  const [rating, setRating] = useState<Value>(start?.rating ?? 1000);
  const [partner, setPartner] = useState<Value>(1000);
  const [first, setFirst] = useState<Value>(1000);
  const [second, setSecond] = useState<Value>(1000);
  const [matches, setMatches] = useState<Value>(start?.matches ?? 0);
  const [format, setFormat] = useState<Format>('sets');
  const [points, setPoints] = useState<SetRow>(EMPTY);
  const [sets, setSets] = useState<SetRow[]>([EMPTY, EMPTY, EMPTY]);

  const { score, error } = readScore(format, points, sets);
  const ratings = doubles ? [rating, partner, first, second] : [rating, first];
  const complete = ratings.every((r) => whole(r, 4000)) && whole(matches, 10_000);
  const wanted =
    score && complete
      ? JSON.stringify({
          rating,
          matches_played: matches,
          partner_rating: doubles ? partner : null,
          opponent_ratings: doubles ? [first, second] : [first],
          score_format: format,
          ...score,
        })
      : null;
  const [body] = useDebouncedValue(wanted, 250);
  const example = useQuery({
    queryKey: ['public', 'explain-elo', body],
    queryFn: ({ signal }) => fetchEloExample(body!, signal),
    enabled: body !== null,
    placeholderData: keepPreviousData,
    retry: false,
  });
  // An incomplete or wrong score shows no result, even while the last one is still in memory.
  const result = wanted && body ? example.data : undefined;

  const field = (label: string, value: Value, onChange: (v: Value) => void, max = 4000) => (
    <NumberInput
      label={label}
      min={0}
      max={max}
      allowDecimal={false}
      allowNegative={false}
      value={value}
      onChange={onChange}
    />
  );
  const sides = [doubles ? tx('Your team') : tx('You'), doubles ? tx('Opponents') : tx('Opponent')];
  const box = (
    value: string,
    onChange: (v: string) => void,
    label: string,
    testId: string,
    max = 99,
  ) => (
    <ScoreStepper
      compact
      value={value}
      onChange={onChange}
      label={label}
      testId={testId}
      max={max}
    />
  );
  const rows = format === 'one_set' ? 1 : 3;
  const delta = result ? Math.round(result.delta) : 0;

  return (
    <Stack gap="sm" data-testid="elo-calculator">
      <Title order={3} size="h5">
        {tx('What would this match do to my rating?')}
      </Title>
      <SegmentedControl
        fullWidth
        aria-label={tx('Match type')}
        value={doubles ? 'doubles' : 'singles'}
        onChange={(v) => setDoubles(v === 'doubles')}
        data={[
          { value: 'singles', label: tx('Singles') },
          { value: 'doubles', label: tx('Doubles') },
        ]}
      />
      <SimpleGrid cols={{ base: 1, xs: 2 }} spacing="xs">
        {field(tx('Your rating'), rating, setRating)}
        {doubles && field(tx("Partner's rating"), partner, setPartner)}
        {field(doubles ? tx('Opponent 1 rating') : tx("Opponent's rating"), first, setFirst)}
        {doubles && field(tx('Opponent 2 rating'), second, setSecond)}
        {field(tx('Your rated matches'), matches, setMatches, 10_000)}
      </SimpleGrid>
      <Input.Wrapper label={tx('Match format')}>
        <SegmentedControl
          fullWidth
          mt={4}
          aria-label={tx('Match format')}
          value={format}
          onChange={(v) => setFormat(v as Format)}
          data={[
            { value: 'points', label: tx('Points') },
            { value: 'one_set', label: tx('1 set') },
            { value: 'sets', label: tx('3 sets') },
          ]}
        />
      </Input.Wrapper>
      {/* Its own row: a long word must not break in the narrow score columns. */}
      <SimpleGrid cols={2} className={classes.board}>
        {sides.map((side) => (
          <Text key={side} fw={600} size="sm" ta="center" className={classes.team}>
            {side}
          </Text>
        ))}
      </SimpleGrid>
      <div className={`${classes.board} ${classes.setsGrid}`}>
        {format === 'points'
          ? [
              <div key="1">
                {box(
                  points[0],
                  (v) => setPoints((p) => [v, p[1]]),
                  sides[0]!,
                  'elo-points-1',
                  1000,
                )}
              </div>,
              <Text key="l" size="xs" c="dimmed" className={classes.setLabel}>
                {tx('Points')}
              </Text>,
              <div key="2">
                {box(
                  points[1],
                  (v) => setPoints((p) => [p[0], v]),
                  sides[1]!,
                  'elo-points-2',
                  1000,
                )}
              </div>,
            ]
          : sets.slice(0, rows).flatMap((row, i) => {
              // A third set that reaches 10 is rated as a match tie-break.
              const label =
                i === 2 && Math.max(...row.map(Number)) >= 10
                  ? tx('Tie-break')
                  : `${tx('Set')} ${i + 1}`;
              const set = (side: 0 | 1) => (v: string) =>
                setSets((all) =>
                  all.map((r, at): SetRow => (at === i ? (side ? [r[0], v] : [v, r[1]]) : r)),
                );
              return [
                <div key={`${i}-1`}>
                  {box(row[0], set(0), `${label}: ${sides[0]}`, `elo-set-${i + 1}-1`)}
                </div>,
                <Text key={`${i}-l`} size="xs" c="dimmed" className={classes.setLabel}>
                  {label}
                </Text>,
                <div key={`${i}-2`}>
                  {box(row[1], set(1), `${label}: ${sides[1]}`, `elo-set-${i + 1}-2`)}
                </div>,
              ];
            })}
      </div>
      {error && (
        <Text size="sm" c="dimmed" role="status">
          {errorText(error)}
        </Text>
      )}
      {wanted && example.isError && (
        <Notice tone="warning">
          {tx('The calculator is not available. Try again in a moment.')}
        </Notice>
      )}
      <div role="status" aria-busy={example.isFetching}>
        {result && (
          <SimpleGrid cols={2} spacing="sm">
            <StatTile
              testId="elo-change"
              label={tx('Change')}
              value={`${delta > 0 ? '+' : ''}${delta}`}
            />
            <StatTile
              testId="elo-new"
              label={tx('New rating')}
              value={Math.round(result.rating_after)}
            />
          </SimpleGrid>
        )}
      </div>
      <InfoHeading title={tx('What changes the result')}>
        {tx(
          'Your first 20 rated matches change the rating most. Points matches change it less than sets. A Mexicano match with fewer than 32 points changes it less than shown here. If an opponent has few rated matches, an experienced player’s rating changes less.',
        )}
      </InfoHeading>
    </Stack>
  );
}
