import { queryOptions } from '@tanstack/react-query';
import { ApiError, api } from '../../api';
import type {
  MatchData,
  Tournament,
  TournamentStatus,
  TvSettings,
  WorkspaceTournament,
} from '../../types';
import { DEFAULT_SETTINGS, type Ctx, type TournamentPageData } from './scoring';

export type TournamentPrefix = 'mex' | 'gp' | 'po' | 'pozo';

const PREFIXES: Record<Tournament['type'], TournamentPrefix> = {
  mexicano: 'mex',
  group_playoff: 'gp',
  playoff: 'po',
  pozo: 'pozo',
};
/** `po` while the type is not known yet. */
export const prefixOf = (type: Tournament['type'] | undefined): TournamentPrefix =>
  type ? PREFIXES[type] : 'po';

/** Keeps a visited workspace warm so switching back never shows a spinner (15 minutes). */
export const WORKSPACE_GC_MS = 15 * 60_000;

/** `GET /tournaments/{id}/workspace`: the same pieces the per-phase endpoints return, in one call. */
interface WorkspaceResponse {
  type: Tournament['type'];
  prefix: TournamentPrefix;
  status: TournamentStatus;
  path: 'groups' | 'matches' | 'playoffs';
  group_stage: boolean;
  data: MatchData;
  groups: MatchData | null;
  rounds: MatchData | null;
  tv_settings: TvSettings | null;
  access: { can_edit: boolean; is_owner_or_admin: boolean };
  tournament: WorkspaceTournament | null;
}

const ctxOf = (
  prefix: TournamentPrefix,
  path: string,
  groupStage: boolean,
  league: boolean,
): Ctx => {
  const contexts: Record<TournamentPrefix, Ctx> = {
    mex: path !== 'matches' ? 'mex-playoff' : league ? 'mex-league' : 'mex',
    gp: groupStage ? 'gp-group' : 'gp-playoff',
    po: 'po-playoff',
    pozo: path === 'matches' ? 'pozo' : 'pozo-playoff',
  };
  return contexts[prefix];
};

// One definition of "everything the workspace shows", shared by the page, the dock's hover prefetch
// and the cache readers (aside, switcher) so all of them use the same cache entry.
export function workspaceQuery(id: string, enabled = true) {
  return queryOptions({
    queryKey: ['admin', 'tournament', id],
    enabled,
    gcTime: WORKSPACE_GC_MS,
    // A deleted or unknown tournament is final: show "not found" at once instead of retrying.
    retry: (failures, error) =>
      !(error instanceof ApiError && error.status === 404) && failures < 1,
    queryFn: async (): Promise<TournamentPageData> => {
      const r = await api<WorkspaceResponse>(`/tournaments/${id}/workspace`);
      return {
        fetchedAt: Date.now(),
        type: r.type,
        prefix: r.prefix,
        access: { canEdit: r.access.can_edit, isOwnerOrAdmin: r.access.is_owner_or_admin },
        tournament: r.tournament,
        status: r.status,
        data: r.data,
        settings: r.tv_settings ?? DEFAULT_SETTINGS,
        groupStage: r.group_stage,
        path: r.path,
        ctx: ctxOf(r.prefix, r.path, r.group_stage, r.status.mode === 'league'),
        groups: r.groups ?? undefined,
        rounds: r.rounds ?? undefined,
      };
    },
  });
}
