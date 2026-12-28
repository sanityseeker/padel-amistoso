// What `/pozo/status` adds to a tournament status, and the pure rules of the organizer screens.
import { useEffect, useState } from 'react';
import { t as tx } from '../../i18n';
import type { Match, Score, Standing, TournamentStatus } from '../../types';

export type Move = 'up' | 'down' | 'stay' | 'new' | 'back';

export interface PlayerRound {
  position: number;
  from_position: number | null;
  /** `null` in round 1. */
  move: Move | null;
  partner_id: string | null;
  new_partner: boolean;
}

export interface PathStep {
  round: number;
  /** `null`: rested. */
  position: number | null;
  result: 'win' | 'loss' | 'rest' | null;
  partner: string | null;
  score: Score | null;
  walkover: boolean;
}

export interface LadderRow extends Standing {
  /** While a round is open the court played on, else the one the last result leads to. */
  position: number | null;
  /** That court's name; `null` while resting. */
  court: string | null;
  path: PathStep[];
}

/** One line of the result of a finished event: the entries that hold a place together. */
export interface FinalPlace {
  place: number;
  player_ids: string[];
  names: string[];
}

export interface PozoStatus extends TournamentStatus {
  /** Empty until the event is finished. */
  final_places: FinalPlace[];
  playoff_court_choices: number[];
  /** The play-off pairs (or fixed teams), best first. */
  playoff_teams: string[][];
  current_round: number;
  num_rounds: number;
  rounds_ended: boolean;
  can_undo_round: boolean;
  /** A corrected winner no longer matches the latest round, which has no result yet. */
  redraw_due: boolean;
  time_limit_minutes: number | null;
  started_at: number | null;
  time_left_seconds: number | null;
  end_due: boolean;
  unit: 'games' | 'points';
  team_mode: boolean;
  shuffle_every: number;
  first_round: 'random' | 'rating';
  /** Pairs made before the start. */
  starting_pairs: number;
  round_shuffled: boolean;
  next_round_shuffled: boolean;
  next_shuffle_round: number | null;
  round_players: Record<string, PlayerRound>;
  resting: string[];
  return_position: number | null;
  leaderboard: LadderRow[];
}

export const asPozo = (status: TournamentStatus) => status as PozoStatus;

/** A ladder match of `/pozo/matches`: 1 = top court. */
export type LadderMatch = Match & { position?: number };

export const MAX_ROUNDS = 100;

/** Names of the entries (players or teams) of a status, those who left included. */
export function entryNames(status: PozoStatus): Map<string, string> {
  return new Map(status.leaderboard.map((r) => [r.player_id, r.player]));
}

/** The entry a person plays as: their fixed team, else themselves. */
export function entryOf(roster: Record<string, string[]> | undefined, playerId: string): string {
  return Object.entries(roster ?? {}).find(([, ids]) => ids.includes(playerId))?.[0] ?? playerId;
}

/** Courts of the rounds played, oldest first; a rest is a dash. */
export const courtsText = (positions: (number | null | undefined)[]) =>
  positions.map((p) => p ?? '–').join(' › ');

/** Who rests in a round: the server's list for the current one, the paths for an earlier one. */
export function restingIn(status: PozoStatus, round: number): string[] {
  if (round === status.current_round) return status.resting;
  return status.leaderboard
    .filter((r) => r.path.some((step) => step.round === round && step.result === 'rest'))
    .map((r) => r.player_id);
}

/** Where the resting entries come back. The next round takes the courts as they are set now. */
export function returnCourt(status: PozoStatus): string {
  const position = status.return_position;
  return position ? (status.courts?.[position - 1]?.name ?? '') : '';
}

/**
 * Seconds of the total time that are left, counted on this device from the moment the status was
 * fetched. `null` without a limit or before the start.
 */
export function useTimeLeft(seconds: number | null | undefined, fetchedAt: number | undefined) {
  const deadline = seconds == null || !fetchedAt ? null : fetchedAt + seconds * 1000;
  const left = () =>
    deadline == null ? null : Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
  const [value, setValue] = useState(left);
  useEffect(() => {
    setValue(left());
    if (deadline == null) return;
    const interval = window.setInterval(() => setValue(left()), 1000);
    return () => window.clearInterval(interval);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deadline]);
  return value;
}

/** A server message in the reader's language; the one with a number is put together here. */
export function serverMessage(message: string): string {
  const open = /^(\d+) matches still to play$/.exec(message);
  return open ? tx('{n} matches still to play', { n: Number(open[1]) }) : tx(message);
}
