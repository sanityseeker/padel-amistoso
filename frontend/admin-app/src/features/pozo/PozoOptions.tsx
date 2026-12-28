import {
  Accordion,
  Input,
  NumberInput,
  SegmentedControl,
  SimpleGrid,
  Stack,
  Switch,
  Text,
} from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import { InfoHeading } from '../../ui/InfoHeading';
import { Notice } from '../../ui/Notice';
import { partnerRounds, type pozoSize } from '../create/rules';

/** The Pozo settings of the create form. An empty number field is `''`. */
export interface PozoSettings {
  rounds: number | string;
  rolling: boolean;
  shuffleEvery: number | string;
  /** How round 1 fills the courts; by rating the strongest start on the top court. */
  firstRound: 'random' | 'rating';
  unit: 'games' | 'points';
  /** Per match; empty = no timer. */
  minutes: number | string;
  /** For the whole event; empty = no limit. */
  totalMinutes: number | string;
}

export const POZO_DEFAULTS: PozoSettings = {
  rounds: 8,
  rolling: false,
  shuffleEvery: 1,
  firstRound: 'random',
  unit: 'games',
  minutes: 15,
  totalMinutes: '',
};

/** Time between two matches, for the estimate only. */
const CHANGEOVER_MINUTES = 5;
/** A longer list of rounds is cut to its start. */
const LISTED_ROUNDS = 6;

/** When partners change, as one line: the result of the interval, not an explanation. */
function partnersLine({ rounds, rolling, shuffleEvery }: PozoSettings, language: string): string {
  const every = Number(shuffleEvery) || 0;
  const last = rolling ? 1 + every * (LISTED_ROUNDS + 1) : Number(rounds) || 0;
  const changes = partnerRounds(every, last);
  if (!changes.length) return tx('Partners stay the same for the whole event.');
  if (every === 1) return tx('New partners in every round from round 2.');
  if (rolling || changes.length > LISTED_ROUNDS)
    return tx('New partners in rounds {rounds} and so on.', {
      rounds: changes.slice(0, 3).join(', '),
    });
  if (changes.length === 1) return tx('New partners in round {round}.', { round: changes[0] });
  return tx('New partners in rounds {rounds}.', {
    rounds: new Intl.ListFormat(language, { type: 'conjunction' }).format(changes.map(String)),
  });
}

function duration(total: number): string {
  const h = Math.floor(total / 60);
  const m = total % 60;
  if (!h) return tx('about {m} min', { m });
  return m ? tx('about {h} h {m} min', { h, m }) : tx('about {h} h', { h });
}

export function PozoOptionFields({
  value,
  onChange,
  fixedSides,
}: {
  value: PozoSettings;
  onChange: (next: PozoSettings) => void;
  /** Fixed teams or 1 v 1: there are no partners to change. */
  fixedSides: boolean;
}) {
  const language = useLocale();
  const set = (patch: Partial<PozoSettings>) => onChange({ ...value, ...patch });
  return (
    <Stack gap="sm">
      <InfoHeading title={tx('How a Pozo works')}>
        {[
          tx(
            'Winners move one court up and losers one down, but never past the top or bottom court.',
          ),
          tx(
            'When partners change, the two teams on a court exchange players, so partners of one round are opponents in the next.',
          ),
          tx('If not all players fit, some on the bottom court rest and come back there.'),
          tx('If a match is level when the time is up, one golden point decides it.'),
          tx('Your place is the court that your last result takes you to.'),
          tx(
            'Ladder matches count for the rating with a low weight, by the points played; play-off matches count in full.',
          ),
        ].map((sentence) => (
          <Text key={sentence} component="span" size="sm" display="block" mb={4}>
            {sentence}
          </Text>
        ))}
      </InfoHeading>
      <NumberInput
        label={tx('Rounds')}
        min={1}
        max={100}
        allowDecimal={false}
        required={!value.rolling}
        disabled={value.rolling}
        value={value.rounds}
        onChange={(rounds) => set({ rounds })}
      />
      <Switch
        label={tx('Rolling rounds')}
        description={tx('No fixed number: play rounds until you end them.')}
        checked={value.rolling}
        onChange={(e) => set({ rolling: e.currentTarget.checked })}
      />
      {!fixedSides && (
        <Stack gap={4}>
          <NumberInput
            label={tx('New partners every … rounds')}
            min={0}
            max={100}
            allowDecimal={false}
            allowNegative={false}
            required
            value={value.shuffleEvery}
            onChange={(shuffleEvery) => set({ shuffleEvery })}
          />
          <Text size="sm" data-testid="pozo-partners">
            {partnersLine(value, language)}
          </Text>
        </Stack>
      )}
      <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
        <Input.Wrapper label={tx('Score in')}>
          <SegmentedControl
            fullWidth
            mt={4}
            aria-label={tx('Score in')}
            value={value.unit}
            onChange={(unit) => set({ unit: unit === 'points' ? 'points' : 'games' })}
            data={[
              { value: 'games', label: tx('Games') },
              { value: 'points', label: tx('Points') },
            ]}
          />
        </Input.Wrapper>
        <NumberInput
          label={tx('Minutes per match')}
          placeholder={tx('No timer')}
          min={1}
          max={180}
          allowDecimal={false}
          allowNegative={false}
          value={value.minutes}
          onChange={(minutes) => set({ minutes })}
        />
      </SimpleGrid>
      <Accordion variant="contained" radius="lg">
        <Accordion.Item value="more">
          <Accordion.Control>{tx('More options')}</Accordion.Control>
          <Accordion.Panel>
            <NumberInput
              label={tx('Total time (minutes)')}
              placeholder={tx('No limit')}
              min={15}
              max={600}
              allowDecimal={false}
              allowNegative={false}
              value={value.totalMinutes}
              onChange={(totalMinutes) => set({ totalMinutes })}
            />
          </Accordion.Panel>
        </Accordion.Item>
      </Accordion>
    </Stack>
  );
}

/** Who plays each round and how long the event takes. */
export function PozoSummary({
  value,
  size,
  perEntry,
}: {
  value: PozoSettings;
  size: ReturnType<typeof pozoSize>;
  /** People in one entry. */
  perEntry: number;
}) {
  useLocale();
  const rounds = value.rolling ? 0 : Number(value.rounds) || 0;
  const byRounds =
    rounds && value.minutes !== '' ? rounds * (Number(value.minutes) + CHANGEOVER_MINUTES) : 0;
  const limit = Number(value.totalMinutes) || 0;
  // The first of the two that is reached offers the end.
  const minutes = byRounds && limit ? Math.min(byRounds, limit) : byRounds || limit;
  const resting = size.rest * perEntry;
  return (
    <Stack gap={4} data-testid="pozo-summary">
      {size.ready && (
        <Text size="sm">
          {tx('{play} play, {rest} rest each round', { play: size.play * perEntry, rest: resting })}
        </Text>
      )}
      {!!minutes && <Text size="sm">{duration(minutes)}</Text>}
      {size.ready && resting > 4 && (
        <Notice tone="warning">{tx('More than 4 players rest each round. Add a court.')}</Notice>
      )}
    </Stack>
  );
}
