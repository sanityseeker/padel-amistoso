// The player's sender. It uses tournament tokens only, and always passes them explicitly. A token is
// held in memory for this page view and never stored with the score.
import { ApiError } from '../../api';
import { confirmed, withTimeout } from '../../network';
import { PLAYER_TOKEN, playerApi } from '../../player/api';
import type { Entry } from '../../player/types';
import { jwtStillValid, readTvSession } from '../tv/useTvPlayer';
import { LoginNeeded, type Reply } from './login';
import type { OutboxItem } from './store';

const tokens = new Map<string, string>();
const keyOf = (item: OutboxItem) => `${item.tid}:${item.actor}`;

export function rememberToken(item: OutboxItem, token: string) {
  tokens.set(keyOf(item), token);
}

const hubToken = () => {
  try {
    return localStorage.getItem(PLAYER_TOKEN);
  } catch {
    return null;
  }
};

const rejectedLogin = (error: unknown) =>
  error instanceof ApiError && (error.status === 401 || error.status === 403);

// A tournament token of the player who entered the score, other than the one just rejected.
async function playerToken(item: OutboxItem, rejected: string | null): Promise<string> {
  const known = tokens.get(keyOf(item));
  if (known && known !== rejected) return known;
  const tv = readTvSession(item.tid);
  if (tv?.playerId === item.actor && tv.jwt !== rejected) return tv.jwt;
  const hub = hubToken();
  if (!hub) throw new LoginNeeded();
  try {
    const space = await withTimeout((signal) =>
      playerApi<{ entries?: Entry[] }>(
        '/player-profile/space?elo_history_limit=1',
        undefined,
        'GET',
        hub,
        signal,
      ),
    );
    const entry = space.entries?.find(
      (e) =>
        e.entity_type === 'tournament' && e.entity_id === item.tid && e.player_id === item.actor,
    );
    if (!entry) throw new LoginNeeded();
    if (!entry.auto_login_token)
      throw new ApiError('This event no longer takes scores from players. Ask the organizer.', 410);
    const session = await withTimeout((signal) =>
      playerApi<{ access_token: string }>(
        `/tournaments/${item.tid}/player-auth`,
        { token: entry.auto_login_token },
        'POST',
        null,
        signal,
      ),
    );
    rememberToken(item, session.access_token);
    return session.access_token;
  } catch (error) {
    if (rejectedLogin(error)) throw new LoginNeeded();
    throw error;
  }
}

export async function sendAsPlayer(item: OutboxItem): Promise<Reply> {
  const post = async (token: string) =>
    confirmed(
      await withTimeout((signal) => playerApi<Reply>(item.path, item.body, 'POST', token, signal)),
    );
  const token = await playerToken(item, null);
  try {
    return await post(token);
  } catch (error) {
    if (!rejectedLogin(error)) throw error;
    // The token may have expired: one fresh token, one retry. /player-auth is rate limited.
    tokens.delete(keyOf(item));
    let fresh: string;
    try {
      fresh = await playerToken(item, token);
    } catch (next) {
      // No other login and the rejected one had not expired: the server means it.
      if (next instanceof LoginNeeded && jwtStillValid(token)) throw error;
      throw next;
    }
    return post(fresh);
  }
}
