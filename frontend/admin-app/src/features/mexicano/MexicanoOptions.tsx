import {
  Group,
  Input,
  NumberInput,
  SegmentedControl,
  SimpleGrid,
  Slider,
  Stack,
  Switch,
  Text,
} from '@mantine/core';
import { useEffect, useId, useState } from 'react';
import { t as tx, useLocale } from '../../i18n';
import { InfoHeading } from '../../ui/InfoHeading';
import type { LeagueConfig } from '../../types';
import { FindSetup } from './FindSetup';
import { LeagueSetup } from './LeagueSetup';
import type { SetupContext } from './situations';

// Every Mexicano scoring and pairing knob. The create form sends them with the new tournament and the
// settings drawer sends them to PATCH /mex/settings; both use these fields, so the two cannot drift.
export interface MexicanoOptions {
  skill_gap: number | '';
  win_bonus: number;
  strength_weight: number;
  strength_min_matches: number;
  strength_win_factor: number;
  strength_draw_factor: number;
  strength_loss_factor: number;
  loss_discount: number;
  balance_tolerance: number;
  teammate_repeat_weight: number;
  opponent_repeat_weight: number;
  repeat_decay: number;
  partner_balance_weight: number;
}

export const MEXICANO_DEFAULTS: MexicanoOptions = {
  skill_gap: '',
  win_bonus: 0,
  strength_weight: 0,
  strength_min_matches: 4,
  strength_win_factor: 1,
  strength_draw_factor: 0.75,
  strength_loss_factor: 0.5,
  loss_discount: 1,
  balance_tolerance: 0.2,
  teammate_repeat_weight: 2,
  opponent_repeat_weight: 1,
  repeat_decay: 0.5,
  partner_balance_weight: 0,
};

type NumericKey = Exclude<keyof MexicanoOptions, 'skill_gap'>;
interface Field {
  key: NumericKey;
  label: string;
  hint: string;
  min: number;
  max?: number;
  step: number;
}
interface FieldGroup {
  title: string;
  fields: Field[];
}

const GROUPS: FieldGroup[] = [
  {
    title: 'Scoring',
    fields: [
      {
        key: 'win_bonus',
        label: 'Win bonus',
        hint: 'Extra points for the winner. With 5, winning 20–12 credits 25 points. 0 is off.',
        min: 0,
        step: 1,
      },
      {
        key: 'loss_discount',
        label: 'Loss discount',
        hint: 'Multiplier on the loser’s points. With 0.75, losing 12–20 credits 9 points. 1 is none.',
        min: 0,
        max: 1,
        step: 0.05,
      },
    ],
  },
  {
    title: 'Rival strength',
    fields: [
      {
        key: 'strength_weight',
        label: 'Rival strength',
        hint: 'Extra points for playing stronger opponents (0 to 1). Higher is a stronger effect.',
        min: 0,
        max: 1,
        step: 0.05,
      },
      {
        key: 'strength_min_matches',
        label: 'Matches before strength counts',
        hint: 'The bonus starts once all four players have played this many matches.',
        min: 0,
        step: 1,
      },
      {
        key: 'strength_win_factor',
        label: 'Strength factor: win',
        hint: 'Share of the strength bonus the winners get (0 to 1).',
        min: 0,
        max: 1,
        step: 0.05,
      },
      {
        key: 'strength_draw_factor',
        label: 'Strength factor: draw',
        hint: 'Share applied on a draw (0 to 1).',
        min: 0,
        max: 1,
        step: 0.05,
      },
      {
        key: 'strength_loss_factor',
        label: 'Strength factor: loss',
        hint: 'Share applied to the losing team (0 to 1).',
        min: 0,
        max: 1,
        step: 0.05,
      },
    ],
  },
  {
    title: 'Pairing',
    fields: [
      {
        key: 'balance_tolerance',
        label: 'Balance tolerance',
        hint: 'Imbalance the pairing may accept to avoid repeat matchups. 0.2 is 20% looser, 0 is strict.',
        min: 0,
        max: 2,
        step: 0.1,
      },
      {
        key: 'teammate_repeat_weight',
        label: 'Teammate repeat weight',
        hint: 'How strongly repeated partners are penalised. Higher means more varied pairings.',
        min: 0,
        step: 0.1,
      },
      {
        key: 'opponent_repeat_weight',
        label: 'Opponent repeat weight',
        hint: 'How strongly repeated opponents are penalised.',
        min: 0,
        step: 0.1,
      },
      {
        key: 'repeat_decay',
        label: 'Repeat decay',
        hint: 'Old repeats count less than recent ones. Higher fades them faster, 0 is off.',
        min: 0,
        step: 0.1,
      },
      {
        key: 'partner_balance_weight',
        label: 'Partner balance weight',
        hint: 'Penalises partners with very different skill levels. 0 is off.',
        min: 0,
        step: 0.1,
      },
    ],
  },
];

// `fixedTeams` hides the partner balance weight: it only matters when partners are paired every round.
// `league` keeps only the pairing knobs: a league scores 3/1/0 points per match, so the points
// modifiers (win bonus, loss discount, rival strength) do not apply.
// A league of fixed sides (1v1, fixed pairs) has no pairing weights either: its matching uses the
// skill gap and one balance (PairingBalance).
export function MexicanoOptionFields({
  value,
  onChange,
  fixedTeams = false,
  league = false,
  setup,
  savedScores,
}: {
  value: MexicanoOptions;
  onChange: (next: MexicanoOptions) => void;
  fixedTeams?: boolean;
  league?: boolean;
  /** Puts "Find your setup" on top. The create form places its own button outside the accordion. */
  setup?: SetupContext;
  /** These are the settings of a running event. */
  savedScores?: boolean;
}) {
  useLocale();
  const skillGapId = useId();
  return (
    <Stack gap="lg">
      {setup && !league && (
        <FindSetup
          value={value}
          onChange={onChange}
          context={setup}
          fixedTeams={fixedTeams}
          savedScores={savedScores}
        />
      )}
      {/* Fixed sides have their balance in a section of its own, with its own button. */}
      {setup && league && !fixedTeams && (
        <LeagueSetup
          options={value}
          onOptions={(values) => onChange({ ...value, ...values })}
          players={setup.players}
          rounds={setup.rounds}
          teams={false}
          fixedSides={false}
          running
        />
      )}
      <Stack gap={4}>
        {/* The heading labels the input. The info button has another name, so only one control is
            found by the label. */}
        <InfoHeading
          title={tx('Skill gap limit')}
          topic={tx('the soft limit')}
          htmlFor={skillGapId}
        >
          {league
            ? tx(
                'This limit is not strict. If too few players fit, the pairing exceeds it. A new opponent can also have priority.',
              )
            : tx('This limit is not strict. If too few players fit, the pairing exceeds it.')}
        </InfoHeading>
        <NumberInput
          id={skillGapId}
          description={
            league
              ? tx(
                  'Largest gap in league points per match (about 0 to 3) between players in one match. Empty means no limit.',
                )
              : tx(
                  'Largest points difference between players on one court. Empty mixes all levels.',
                )
          }
          min={0}
          allowDecimal={false}
          placeholder={tx('No limit')}
          value={value.skill_gap}
          onChange={(v) => onChange({ ...value, skill_gap: v === '' ? '' : Number(v) })}
        />
      </Stack>
      {GROUPS.filter((group) => !league || (group.title === 'Pairing' && !fixedTeams)).map(
        (group) => (
          <Stack key={group.title} gap="xs">
            <Text variant="eyebrow">{tx(group.title)}</Text>
            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md">
              {group.fields
                .filter((f) => !(fixedTeams && f.key === 'partner_balance_weight'))
                .map((f) => (
                  <NumberInput
                    key={f.key}
                    label={tx(f.label)}
                    description={tx(f.hint)}
                    min={f.min}
                    max={f.max}
                    step={f.step}
                    value={value[f.key]}
                    onChange={(v) => onChange({ ...value, [f.key]: v === '' ? 0 : Number(v) })}
                  />
                ))}
            </SimpleGrid>
          </Stack>
        ),
      )}
    </Stack>
  );
}

// ---- Mexicano League ----------------------------------------------------------------------------

/** League settings the create and convert forms send as `league_config` (LeagueConfig). */
export const LEAGUE_DEFAULTS: LeagueConfig = {
  win_points: 3,
  third_set_loss_points: 1,
  loss_points: 0,
  best_of: 3,
  games_per_set: 6,
  decider: 'full_set',
  min_participation_pct: 0,
  walkover_win_counts: false,
  pairing_game_diff_weight: 0.1,
  pairing_closeness: 0,
};

const BALANCE_STEP = 25;
const BALANCE_HINTS = [
  'Always a new opponent. A rematch happens only when no new opponent is left.',
  'Mostly new opponents. A rematch happens when it makes the matches much closer.',
  'Both count. An opponent from some rounds ago can return for a closer match.',
  'Mostly opponents of a similar level. A rematch in the next round is rare.',
  'Always the nearest level. The same match can happen in consecutive rounds.',
];

/** Leagues in singles or with fixed pairs: new opponents against opponents of a similar level.
 *  `onChange` fires when the handle is released, `onDrag` on every move. */
export function PairingBalance({
  value,
  onChange,
  onDrag,
  step = BALANCE_STEP,
  disabled,
}: {
  value: number;
  onChange: (value: number) => void;
  onDrag?: (value: number) => void;
  step?: number;
  disabled?: boolean;
}) {
  useLocale();
  const [shown, setShown] = useState(value);
  useEffect(() => setShown(value), [value]);
  const hint = tx(BALANCE_HINTS[Math.round(shown / BALANCE_STEP)]!);
  return (
    <Stack gap="xs" data-testid="pairing-balance">
      <Slider
        min={0}
        max={100}
        step={step}
        marks={BALANCE_HINTS.map((_, i) => ({ value: i * BALANCE_STEP }))}
        label={null}
        thumbLabel={tx('Balance between new opponents and similar level')}
        thumbValueText={hint}
        disabled={disabled}
        value={shown}
        onChange={(v) => {
          setShown(v);
          onDrag?.(v);
        }}
        onChangeEnd={onChange}
      />
      <Group justify="space-between" gap="sm" wrap="nowrap">
        <Text size="sm" fw={600}>
          {tx('New opponents')}
        </Text>
        <Text size="sm" fw={600} ta="right">
          {tx('Similar level')}
        </Text>
      </Group>
      <Text size="sm">{hint}</Text>
      <Text size="xs" c="dimmed">
        {tx('The level comes from the league results, and from the rating before the first match.')}
      </Text>
    </Stack>
  );
}

/** Shared by the create form and the settings drawer. */
export function WalkoverWinSwitch({
  checked,
  onChange,
  disabled,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <Switch
      label={tx('Count walkover wins in the standings')}
      description={tx(
        'Off: a walkover does not change the winner’s points, record or average. The side that did not play always gets a loss.',
      )}
      checked={checked}
      disabled={disabled}
      onChange={(e) => onChange(e.currentTarget.checked)}
    />
  );
}

// The match format and the standings points of a league: full matches in sets, 3/1/0 by default.
export function LeagueOptionFields({
  value,
  onChange,
  fixedSides,
}: {
  value: LeagueConfig;
  onChange: (next: LeagueConfig) => void;
  /** Singles or fixed pairs: the pairing balance applies. */
  fixedSides: boolean;
}) {
  useLocale();
  const set = (key: keyof LeagueConfig, v: number | string) =>
    onChange({ ...value, [key]: v === '' ? 0 : Number(v) });
  return (
    <Stack gap="md" data-testid="league-options">
      {fixedSides && (
        <>
          <Text variant="eyebrow">{tx('Opponents')}</Text>
          <PairingBalance
            value={value.pairing_closeness}
            onChange={(pairing_closeness) => onChange({ ...value, pairing_closeness })}
          />
        </>
      )}
      <Text variant="eyebrow">{tx('Match format')}</Text>
      <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md">
        <Input.Wrapper label={tx('Best of')}>
          <SegmentedControl
            fullWidth
            mt={4}
            aria-label={tx('Best of')}
            value={String(value.best_of)}
            onChange={(v) => onChange({ ...value, best_of: v === '1' ? 1 : 3 })}
            data={[
              { value: '1', label: tx('1 set') },
              { value: '3', label: tx('3 sets') },
            ]}
          />
        </Input.Wrapper>
        <NumberInput
          label={tx('Games per set')}
          min={1}
          max={9}
          allowDecimal={false}
          value={value.games_per_set}
          onChange={(v) => set('games_per_set', v)}
        />
      </SimpleGrid>
      <Input.Wrapper
        label={tx('Deciding set')}
        description={tx('A match tie-break is first to 10, win by 2.')}
      >
        <SegmentedControl
          fullWidth
          mt={4}
          aria-label={tx('Deciding set')}
          value={value.decider}
          onChange={(v) =>
            onChange({ ...value, decider: v === 'match_tiebreak' ? 'match_tiebreak' : 'full_set' })
          }
          data={[
            { value: 'full_set', label: tx('Full set') },
            { value: 'match_tiebreak', label: tx('Match tie-break') },
          ]}
        />
      </Input.Wrapper>
      <Text variant="eyebrow">{tx('Standings points')}</Text>
      <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="md">
        <NumberInput
          label={tx('Win')}
          min={0}
          allowDecimal={false}
          value={value.win_points}
          onChange={(v) => set('win_points', v)}
        />
        <NumberInput
          label={tx('Loss in the deciding set')}
          min={0}
          allowDecimal={false}
          value={value.third_set_loss_points}
          onChange={(v) => set('third_set_loss_points', v)}
        />
        <NumberInput
          label={tx('Loss')}
          min={0}
          allowDecimal={false}
          value={value.loss_points}
          onChange={(v) => set('loss_points', v)}
        />
      </SimpleGrid>
      <NumberInput
        label={tx('Minimum participation (%)')}
        description={tx(
          'Players with fewer matches than this share of the busiest player rank after the others. 0 is off.',
        )}
        min={0}
        max={100}
        allowDecimal={false}
        value={value.min_participation_pct}
        onChange={(v) => set('min_participation_pct', v)}
      />
      <WalkoverWinSwitch
        checked={value.walkover_win_counts}
        onChange={(walkover_win_counts) => onChange({ ...value, walkover_win_counts })}
      />
    </Stack>
  );
}
