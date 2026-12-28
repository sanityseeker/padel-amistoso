import { ApiError } from '../api';
import { request } from '../network';
import type { Session } from './types';
import type { LeagueAvailability } from '../types';

export const PLAYER_TOKEN = 'padel-player-profile';
export const PLAYER_DATA = 'padel-player-profile-data';

// Profile JWTs and tournament-scoped player JWTs must never be replaced by
// an organizer's token, even when both accounts are logged in on this browser.
export async function playerApi<T>(
  path: string,
  body?: unknown,
  method = 'GET',
  token?: string | null,
  signal?: AbortSignal,
): Promise<T> {
  const headers: Record<string, string> = {};
  const credential = token === undefined ? localStorage.getItem(PLAYER_TOKEN) : token;
  if (credential) headers.Authorization = `Bearer ${credential}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await request(`/api${path}`, {
    signal,
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail: unknown = data?.detail;
    const message =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail.map((d: { msg: string }) => d.msg).join('. ')
          : `Request failed (${response.status})`;
    // A rejected default credential signs the player out, but only if it is still the stored one: a slow
    // 401 for a request sent before sign-in (or with an older token) must not wipe the session that
    // was started meanwhile.
    if (
      response.status === 401 &&
      token === undefined &&
      credential &&
      localStorage.getItem(PLAYER_TOKEN) === credential
    )
      window.dispatchEvent(new Event('player-auth-expired'));
    throw new ApiError(message, response.status);
  }
  return data as T;
}
export function saveSession(session: Session) {
  localStorage.setItem(PLAYER_TOKEN, session.access_token);
  localStorage.setItem(PLAYER_DATA, JSON.stringify(session.profile));
  localStorage.setItem('amistoso-last-page', 'player');
  window.dispatchEvent(new Event('player-session-changed'));
}
export function eventUrl(entry: {
  entity_type: string;
  entity_id: string;
  alias: string | null;
  auto_login_token: string | null;
}) {
  const slug = encodeURIComponent(entry.alias || entry.entity_id);
  if (entry.entity_type === 'registration')
    return `/register/${slug}${entry.auto_login_token ? `?token=${encodeURIComponent(entry.auto_login_token)}` : ''}`;
  return `/tv/${slug}${entry.auto_login_token ? `?player_token=${encodeURIComponent(entry.auto_login_token)}` : ''}`;
}

// Mexicano League "I can't play" flags. Only the tournament player token (POST /{tid}/player-auth)
// is accepted; the token is always passed explicitly, so no stored credential is ever read.
export const leaguePlayerApi = {
  availability: (tid: string, token: string) =>
    playerApi<LeagueAvailability>(
      `/tournaments/${tid}/mex/rounds/my-availability`,
      undefined,
      'GET',
      token,
    ),
  setUnavailable: (
    tid: string,
    round: number,
    token: string,
    body: { available: boolean; note: string },
  ) =>
    playerApi<{ round_number: number; unavailable: boolean; note: string }>(
      `/tournaments/${tid}/mex/rounds/${round}/unavailable`,
      body,
      'POST',
      token,
    ),
};
