import type { Entry } from '../../player/types';

/** Whether an event belongs to a Hub scope ("club:<id>" or "community:<id>"). */
export const inScope = (e: Entry, scope: string) =>
  (scope.startsWith('club:') ? `club:${e.club_id}` : `community:${e.community_id || 'open'}`) ===
  scope;

/** A tournament in progress. */
export const isLive = (e: Entry) =>
  e.entity_type === 'tournament' && e.status === 'active' && !e.entity_deleted;
