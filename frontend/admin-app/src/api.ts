import { t, localeTag } from './i18n';
import { request } from './network';
import type {
  LeagueConfig,
  LeagueDraftResponse,
  LeagueRegenerateResponse,
  LeagueResolution,
  LeagueRound,
  Match,
  Tournament,
} from './types';
export const TOKEN_KEY = 'padel-auth-token';

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  const token = localStorage.getItem(TOKEN_KEY);
  if (token) headers.set('Authorization', `Bearer ${token}`);
  if (options.body) headers.set('Content-Type', 'application/json');
  const response = await request(`/api${path}`, { ...options, headers });
  const body = (await response.json().catch(() => null)) as unknown;
  if (!response.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    const message =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail.map((item: { msg: string }) => item.msg).join('. ')
          : `Request failed (${response.status})`;
    if (response.status === 401 && path !== '/auth/login')
      window.dispatchEvent(new Event('auth-expired'));
    throw new ApiError(message, response.status);
  }
  return body as T;
}

export function write<T>(path: string, body?: unknown, method = 'POST'): Promise<T> {
  return api<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) });
}

// A Record, so that a new tournament type without a name fails the type check.
const TYPE_NAMES: Record<Tournament['type'], string> = {
  mexicano: 'Mexicano',
  group_playoff: 'Group + Play-off',
  playoff: 'Direct Play-off',
  pozo: 'Pozo (ladder)',
};
/** Format name. A Dynamic League has the API type `mexicano` plus a `league` flag. */
export const formatType = (type: string, league = false) =>
  t(league ? 'Dynamic League' : (TYPE_NAMES[type as Tournament['type']] ?? type));
/** Name of the rounds before the play-offs of a Mexicano, a Dynamic League or a Pozo. */
export const roundsTitle = (league: boolean, type?: string | null) =>
  t(league ? 'League rounds' : type === 'pozo' ? 'Pozo rounds' : 'Mexicano rounds');
export const formatPhase = (phase: string) =>
  t(
    {
      groups: 'Group stage',
      mexicano: 'In progress',
      rounds: 'In progress',
      playoffs: 'Play-offs',
      finished: 'Finished',
      setup: 'Ready to start',
    }[phase] ?? phase,
  );
export const money = (cents: number, currency = 'EUR') =>
  new Intl.NumberFormat(localeTag(), {
    style: 'currency',
    currency,
  }).format(cents / 100);

// Multipart upload (club logo). The browser sets the multipart boundary, so no Content-Type here.
export async function upload<T>(path: string, form: FormData, method = 'PUT'): Promise<T> {
  const headers = new Headers();
  const token = localStorage.getItem(TOKEN_KEY);
  if (token) headers.set('Authorization', `Bearer ${token}`);
  const response = await request(`/api${path}`, { method, body: form, headers });
  const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  if (!response.ok) {
    if (response.status === 401) window.dispatchEvent(new Event('auth-expired'));
    throw new ApiError(
      typeof body?.detail === 'string' ? body.detail : `Request failed (${response.status})`,
      response.status,
    );
  }
  return body as T;
}

// Mexicano League organizer calls (admin JWT). Player flags go through `player/api.ts` with the
// tournament player token, never through here.
const mexBase = (tid: string) => `/tournaments/${tid}/mex`;
export interface RoundWindow {
  window_start?: number | null;
  deadline?: number | null;
}
export const leagueApi = {
  draft: (tid: string, body: RoundWindow & { option_id?: string | null }) =>
    write<LeagueDraftResponse>(`${mexBase(tid)}/rounds/draft`, body),
  setWindow: (tid: string, n: number, body: RoundWindow) =>
    write<{ round: LeagueRound }>(`${mexBase(tid)}/rounds/${n}/window`, body, 'PATCH'),
  publish: (tid: string, n: number) =>
    write<{ round: LeagueRound }>(`${mexBase(tid)}/rounds/${n}/publish`),
  close: (tid: string, n: number, resolutions: Record<string, LeagueResolution>) =>
    write<{ round: LeagueRound }>(`${mexBase(tid)}/rounds/${n}/close`, { resolutions }),
  settings: (
    tid: string,
    body: Partial<Pick<LeagueConfig, 'walkover_win_counts' | 'pairing_closeness'>>,
  ) => write<{ league_config: LeagueConfig }>(`${mexBase(tid)}/league-settings`, body, 'PATCH'),
  postpone: (tid: string, matchId: string, postponed: boolean) =>
    write<{ ok: boolean; match: Match }>(`${mexBase(tid)}/matches/${matchId}/postpone`, {
      postponed,
    }),
  regenerate: (tid: string, n: number, scope: 'full' | 'affected', extraIds: string[] = []) =>
    write<LeagueRegenerateResponse>(`${mexBase(tid)}/rounds/${n}/regenerate`, {
      scope,
      extra_ids: extraIds,
    }),
  flag: (tid: string, n: number, body: { player_id: string; available: boolean; note: string }) =>
    write<{ unavailable: boolean; affected_match_ids: string[] }>(
      `${mexBase(tid)}/rounds/${n}/flags`,
      body,
    ),
};
