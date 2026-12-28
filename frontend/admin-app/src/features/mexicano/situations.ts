import { localeTag, t as tx } from '../../i18n';
import { MEXICANO_DEFAULTS, type MexicanoOptions } from './MexicanoOptions';

// "Find your setup": a few situations an organizer recognises, each with starting values. Every text
// is a literal tx() call, so scripts/check_react_i18n.py can see it.

/** What the create form or the settings drawer knows about the event. */
export interface SetupContext {
  /** Entries: players, or teams when partners are fixed. */
  players: number;
  /** Courts to play on; null when matches get no court, so nothing limits them. */
  courts: number | null;
  /** Planned rounds; 0 while they are rolling. */
  rounds: number;
  points: number;
  /** Rounds already started. */
  playedRounds?: number;
  /** Present only where the caller has an input for the value. */
  onRounds?: (rounds: number) => void;
  onPoints?: (points: number) => void;
}

export const SITUATIONS = ['social', 'winning', 'tough', 'many', 'short'] as const;
export type SituationId = (typeof SITUATIONS)[number];

export type SettingKey = keyof MexicanoOptions | 'rounds' | 'points';
export type SetupValues = Partial<MexicanoOptions> & { rounds?: number; points?: number };

/** What the create form starts with, next to MEXICANO_DEFAULTS. */
export const EVENT_DEFAULTS = { rounds: 6, points: 32 };
/** The server's example evening is always played to this many points. */
export const EXAMPLE_POINTS = 32;
/** Above this many rounds, equal rests do not fit a short evening. */
export const LONGEST_REST_CYCLE = 12;

export type Knob = 'gap' | 'repeat' | 'bonus' | 'discount' | 'strength' | 'after' | SettingKey;
export type Knobs = Partial<Record<Knob, number>>;

/** Slider start values. `gap` is a share of the points per match. */
export const KNOB_DEFAULTS: Record<SituationId, Knobs> = {
  social: { gap: 1.5, repeat: 3 },
  winning: { bonus: 2, discount: 0.9 },
  tough: { strength: 0.5, after: 2 },
  many: {},
  // As many points in total as the usual 6 rounds of 32.
  short: { points: 24, rounds: 8 },
};

/** A situation needs the inputs it changes. */
export function availableSituations(context: SetupContext): SituationId[] {
  return SITUATIONS.filter((id) => {
    if (id === 'many') return !!context.onRounds;
    if (id === 'short') return !!context.onRounds && !!context.onPoints;
    return true;
  });
}

export function suggestedValues(
  id: SituationId,
  knobs: Knobs,
  { points, fixedTeams, rolling }: { points: number; fixedTeams: boolean; rolling: boolean },
): SetupValues {
  switch (id) {
    case 'social':
      return {
        skill_gap: Math.round(knobs.gap! * points),
        ...(fixedTeams ? {} : { teammate_repeat_weight: knobs.repeat! }),
      };
    case 'winning':
      return { win_bonus: knobs.bonus!, loss_discount: knobs.discount! };
    case 'tough':
      return { strength_weight: knobs.strength!, strength_min_matches: knobs.after! };
    case 'short':
      return { points: knobs.points!, ...(rolling ? {} : { rounds: knobs.rounds! }) };
    case 'many':
      return {};
  }
}

/** The card: the settings it changes, and what that does on the court. */
export function situationText(id: SituationId, fixedTeams: boolean, rolling: boolean) {
  switch (id) {
    case 'social':
      return fixedTeams
        ? {
            title: tx('Skill gap limit'),
            text: tx('Strong teams play strong teams, and beginners play beginners.'),
          }
        : {
            title: tx('Skill gap limit and teammate repeat weight'),
            text: tx('A beginner gets a very strong partner less often. Partners still change.'),
          };
    case 'winning':
      return {
        title: tx('Win bonus and loss discount'),
        text: tx('A player who wins often can rank above a player who loses by a few points.'),
      };
    case 'tough':
      return {
        title: tx('Rival strength'),
        text: tx('A player who gets the strongest opponents receives extra points for it.'),
      };
    case 'many':
      return {
        title: tx('Rounds'),
        text: tx('When there are too few courts for everyone, all rest the same number of times.'),
      };
    case 'short':
      return {
        title: rolling ? tx('Points per match') : tx('Points per match and rounds'),
        text: tx(
          'Shorter matches: players rotate faster and the event has more pairing combinations.',
        ),
      };
  }
}

/** Why the values help, and what they cost. */
export function tradeOff(
  id: SituationId,
  knobs: Knobs,
  fixedTeams: boolean,
): { reason?: string; cost?: string } {
  switch (id) {
    case 'social':
      return fixedTeams
        ? {
            reason: tx('Teams play teams of a similar level.'),
            cost: tx('The same teams can meet more often.'),
          }
        : {
            reason: tx('Fewer teams have a very strong player and a beginner.'),
            cost: tx('The same partners can play together more often.'),
          };
    case 'winning':
      return {
        reason: tx('Winners get {bonus} extra points. Losers keep {share}% of their points.', {
          bonus: knobs.bonus!,
          share: Math.round(knobs.discount! * 100),
        }),
      };
    case 'tough':
      return {
        reason: tx('Players get more points against stronger opponents.'),
      };
    case 'many':
      // The example says when the rests are equal.
      return {};
    case 'short':
      return {
        // The sentence is about 24 points: it goes away when the slider says otherwise.
        ...(knobs.points === 24 ? { reason: tx('A match takes about 15 minutes.') } : {}),
        cost: tx('Shorter matches change ratings less.'),
      };
  }
}

export interface SliderSpec {
  knob: Knob;
  label: string;
  min: number;
  max: number;
  step: number;
  /** The value the organizer reads. */
  format: (value: number) => string;
}

export function sliders(id: SituationId, points: number, fixedTeams: boolean, rolling: boolean) {
  const list: SliderSpec[] = [];
  const add = (
    knob: Knob,
    label: string,
    min: number,
    max: number,
    step: number,
    format: (value: number) => string = formatNumber,
  ) => list.push({ knob, label, min, max, step, format });
  if (id === 'social') {
    add('gap', tx('Skill gap limit'), 0.75, 3, 0.25, (v) => formatNumber(Math.round(v * points)));
    if (!fixedTeams) add('repeat', tx('Teammate repeat weight'), 1, 5, 0.5);
  }
  if (id === 'winning') {
    add('bonus', tx('Win bonus'), 0, 8, 1);
    add('discount', tx('Loss discount'), 0.5, 1, 0.05);
  }
  if (id === 'tough') {
    add('strength', tx('Rival strength'), 0, 1, 0.05);
    add('after', tx('Matches before strength counts'), 0, 6, 1);
  }
  if (id === 'short') {
    add('points', tx('Points per match'), 16, 32, 4);
    if (!rolling) add('rounds', tx('Rounds'), 3, 12, 1);
  }
  return list;
}

export function settingLabel(key: SettingKey): string {
  switch (key) {
    case 'skill_gap':
      return tx('Skill gap limit');
    case 'win_bonus':
      return tx('Win bonus');
    case 'loss_discount':
      return tx('Loss discount');
    case 'strength_weight':
      return tx('Rival strength');
    case 'strength_min_matches':
      return tx('Matches before strength counts');
    case 'strength_win_factor':
      return tx('Strength factor: win');
    case 'strength_draw_factor':
      return tx('Strength factor: draw');
    case 'strength_loss_factor':
      return tx('Strength factor: loss');
    case 'balance_tolerance':
      return tx('Balance tolerance');
    case 'teammate_repeat_weight':
      return tx('Teammate repeat weight');
    case 'opponent_repeat_weight':
      return tx('Opponent repeat weight');
    case 'repeat_decay':
      return tx('Repeat decay');
    case 'partner_balance_weight':
      return tx('Partner balance weight');
    case 'rounds':
      return tx('Rounds');
    case 'points':
      return tx('Points per match');
  }
}

export function formatNumber(value: number): string {
  return value.toLocaleString(localeTag());
}

export function formatValue(value: number | ''): string {
  return value === '' ? tx('No limit') : formatNumber(value);
}

/** Changes that alter how a saved score counts. */
export const SCORING_KEYS: ReadonlySet<SettingKey> = new Set<SettingKey>([
  'win_bonus',
  'loss_discount',
  'strength_weight',
  'strength_min_matches',
  'strength_win_factor',
  'strength_draw_factor',
  'strength_loss_factor',
]);

export interface Change {
  key: SettingKey;
  current: number | '';
  suggested: number | '';
  /** The organizer moved this away from the default. */
  changedByUser: boolean;
}

/** The settings that would get another value. */
export function changesFor(
  values: SetupValues,
  options: MexicanoOptions,
  context: SetupContext,
): Change[] {
  const current = { ...options, rounds: context.rounds, points: context.points };
  const usual = { ...MEXICANO_DEFAULTS, ...EVENT_DEFAULTS };
  return (Object.keys(values) as SettingKey[])
    .filter((key) => values[key] !== current[key])
    .map((key) => ({
      key,
      current: current[key],
      suggested: values[key]!,
      changedByUser: current[key] !== usual[key],
    }));
}

const gcd = (a: number, b: number): number => (b ? gcd(b, a % b) : a);

/** Who has to rest, as the engine counts it (`_sit_out_count`): 4 players or 2 fixed teams a court. */
export function restPlan(context: SetupContext, fixedTeams: boolean) {
  const unit = fixedTeams ? 2 : 4;
  const { players, courts } = context;
  const missingPlayers = players < unit;
  const missingCourts = courts === 0;
  if (missingPlayers || missingCourts)
    return { kind: 'missing' as const, missingPlayers, missingCourts };
  const matches = Math.min(courts ?? Infinity, Math.floor(players / unit));
  const resting = players - matches * unit;
  if (!resting) return { kind: 'none' as const };
  // Rests are equal after every `cycle` rounds: the engine always rests those who rested least.
  const cycle = players / gcd(players, resting);
  if (cycle > LONGEST_REST_CYCLE) return { kind: 'uneven' as const, resting };
  // A running event cannot end before the rounds it has played.
  const rounds = cycle * Math.max(1, Math.ceil((context.playedRounds ?? 0) / cycle));
  return { kind: 'equal' as const, resting, cycle, rounds };
}

/** Times each entry rests in `rounds` rounds, as "1" or "1–2". */
export function restsEach(rounds: number, resting: number, players: number): string {
  const each = (rounds * resting) / players;
  const low = Math.floor(each);
  const high = Math.ceil(each);
  return low === high ? String(low) : `${low}–${high}`;
}
