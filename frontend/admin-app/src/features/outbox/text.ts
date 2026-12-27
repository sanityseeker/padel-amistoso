import { formatScore } from '../../admin/tournament/scoring';
import type { OutboxItem } from './store';

/** The score that waits on this device. */
export const unsentScore = ({ payload, decider }: OutboxItem) =>
  payload.kind === 'sets'
    ? formatScore(null, payload.sets, payload.decider ?? decider)
    : formatScore(payload.score, null, decider);
