// Sends unsent scores: the first try while the form is open, and later ones in the background.
import { ApiError } from '../../api';
import type { ScorePayload } from '../../admin/tournament/scoring';
import type { Match } from '../../types';
import { sendAsAdmin } from './adminSend';
import { LoginNeeded, type Reply } from './login';
import { rememberToken, sendAsPlayer } from './playerSend';
import {
  busyOf,
  items,
  newId,
  remove,
  save,
  setBusy,
  update,
  type Expected,
  type OutboxItem,
  type Role,
} from './store';

export const MATCH_CHANGED = 'The match changed before this score was sent';
// Refusals that mean "somebody else was first": the person decides what happens to their score.
const CONFLICTS = [
  MATCH_CHANGED,
  'A score was already submitted for this match',
  'A score for this match is awaiting organiser review',
];

export type Outcome = 'sent' | 'queued' | 'conflict' | 'login';
export type Draft = Pick<
  OutboxItem,
  'role' | 'actor' | 'tid' | 'matchId' | 'names' | 'path' | 'payload' | 'decider'
> & { body: Record<string, unknown>; expected: Expected };

export const expectedOf = (match: Match): Expected => ({
  activity_at: match.last_activity_at ?? null,
  team1_ids: match.team1_ids ?? [],
  team2_ids: match.team2_ids ?? [],
});

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
export const sameTeams = (expected: Expected, match: Match) =>
  same(expected.team1_ids, match.team1_ids ?? []) &&
  same(expected.team2_ids, match.team2_ids ?? []);
/** The match on screen is no longer the one the score was entered for. */
export const matchChanged = (item: OutboxItem, match: Match) =>
  (match.last_activity_at ?? null) !== item.body.expected.activity_at ||
  !sameTeams(item.body.expected, match);

const sameScore = (payload: ScorePayload, match: Match) =>
  payload.kind === 'sets'
    ? same(payload.sets, match.sets)
    : !match.sets?.length && same(payload.score, match.score);

/** What the live match says about an unsent score: the server may have the same one already. */
export function reconcile(item: OutboxItem, match: Match): 'keep' | 'remove' | 'confirm' {
  if (!matchChanged(item, match)) return 'keep';
  if (!sameTeams(item.body.expected, match) || match.disputed || !sameScore(item.payload, match))
    return 'keep';
  if (match.status === 'completed' || item.role === 'player') return 'remove';
  // The organizer's score equals a player's one that waits for confirmation: sending confirms it.
  return match.scored_by && !match.score_confirmed && !item.resent ? 'confirm' : 'keep';
}

type ReplyListener = (item: OutboxItem, reply: Reply) => void;
const replyListeners = new Set<ReplyListener>();
/** Every answer of the server to a sent score, from a form or from the background. */
export function onOutboxReply(listener: ReplyListener) {
  replyListeners.add(listener);
  return () => void replyListeners.delete(listener);
}

async function deliver(item: OutboxItem): Promise<Reply> {
  const reply = await (item.role === 'admin' ? sendAsAdmin(item) : sendAsPlayer(item));
  replyListeners.forEach((listener) => listener(item, reply));
  return reply;
}

// Safe to send again: the submission id stops a second write.
const retriable = (error: unknown) =>
  error instanceof ApiError
    ? error.status === 408 || error.status === 429 || error.status >= 500
    : true;

const isConflict = (error: unknown) =>
  error instanceof ApiError && error.status === 409 && CONFLICTS.includes(error.message);

/** The try made from an open form. A refusal that the form can show is thrown. */
export async function submitScore(
  draft: Draft,
  token?: string,
): Promise<{ outcome: Outcome; review?: boolean }> {
  const { body, expected, ...rest } = draft;
  const id = newId();
  const item: OutboxItem = {
    ...rest,
    v: 1,
    id,
    body: { ...body, submission_id: id, expected },
    savedAt: Date.now(),
    attempts: 0,
    state: 'pending',
  };
  if (item.role === 'player' && token) rememberToken(item, token);
  // Busy before it is stored, so no background run picks it up. Stored before the request: a phone
  // may close the tab while it is on its way.
  setBusy(id, 'first');
  try {
    const kept = save(item);
    try {
      const reply = await deliver(item);
      remove(item);
      return { outcome: 'sent', review: reply.review };
    } catch (error) {
      if (!kept) throw error;
      if (error instanceof LoginNeeded) {
        update(item, { state: 'login' });
        return { outcome: 'login' };
      }
      if (retriable(error)) {
        update(item, { attempts: 1 });
        return { outcome: 'queued' };
      }
      if (item.role === 'admin' && isConflict(error)) {
        update(item, { state: 'conflict', attempts: 1 });
        return { outcome: 'conflict' };
      }
      remove(item);
      throw error;
    }
  } finally {
    setBusy(id, null);
  }
}

type Listener = (item: OutboxItem, outcome: 'sent' | 'conflict') => void;
const listeners = new Set<Listener>();
/** Background results (the first try answers its own caller). */
export function onOutboxResult(listener: Listener) {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

async function drain(role: Role, tid: string | undefined, retryLogin: boolean) {
  const tried = new Set<string>();
  for (;;) {
    const item = items(role).find(
      (i) =>
        (i.state === 'pending' || (retryLogin && i.state === 'login')) &&
        (!tid || i.tid === tid) &&
        !busyOf(i.id) &&
        !tried.has(i.id),
    );
    if (!item) return;
    tried.add(item.id);
    setBusy(item.id, 'again');
    try {
      await deliver(item);
      remove(item);
      listeners.forEach((listener) => listener(item, 'sent'));
    } catch (error) {
      if (error instanceof LoginNeeded) update(item, { state: 'login' });
      else if (retriable(error)) {
        update(item, { state: 'pending', attempts: item.attempts + 1 });
        // Still no connection: the rest waits for the next run.
        return;
      } else if (isConflict(error)) {
        update(item, { state: 'conflict' });
        listeners.forEach((listener) => listener(item, 'conflict'));
      } else update(item, { state: 'rejected', error: (error as Error).message });
    } finally {
      setBusy(item.id, null);
    }
  }
}

const running = new Set<Role>();
/** Sends what waits, oldest first, one at a time. */
export async function flush(role: Role, tid?: string, retryLogin = false) {
  if (running.has(role)) return;
  running.add(role);
  try {
    // One tab at a time where the browser can; without it, the server's replay check covers two.
    if (navigator.locks)
      await navigator.locks.request(
        'amistoso-score-outbox',
        { ifAvailable: true },
        async (lock) => {
          if (lock) await drain(role, tid, retryLogin);
        },
      );
    else await drain(role, tid, retryLogin);
  } finally {
    running.delete(role);
  }
}
