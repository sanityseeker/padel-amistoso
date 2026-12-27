// "Draw round N again": the server offers it in the answer to a corrected result, nowhere else. The
// offer is kept here because that answer can come from a form, a menu or the offline outbox.
import { useSyncExternalStore } from 'react';
import { onOutboxReply } from '../outbox/send';

/** Tournament id to the id of the corrected match. */
const offers = new Map<string, string>();
const listeners = new Set<() => void>();

export function offerRedraw(tid: string, matchId: string | null) {
  if (matchId) offers.set(tid, matchId);
  else offers.delete(tid);
  listeners.forEach((listener) => listener());
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export const useRedrawOffer = (tid: string) =>
  useSyncExternalStore(subscribe, () => offers.get(tid) ?? null);

onOutboxReply((item, reply) => {
  if (reply.next_round_can_be_redrawn) offerRedraw(item.tid, item.matchId);
});
