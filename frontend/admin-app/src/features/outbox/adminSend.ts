// The organizer's sender, the only outbox file that uses the organizer session. The token stays where
// it is: `api()` reads it at the moment of the request.
import { api, ApiError } from '../../api';
import { confirmed, withTimeout } from '../../network';
import { LoginNeeded, type Reply } from './login';
import type { OutboxItem } from './store';

const storedUsername = () => {
  try {
    return localStorage.getItem('padel-auth-username');
  } catch {
    return null;
  }
};

export async function sendAsAdmin(item: OutboxItem): Promise<Reply> {
  // Never send one organizer's score under another one's login.
  if (storedUsername() !== item.actor) throw new LoginNeeded();
  try {
    return confirmed(
      await withTimeout((signal) =>
        api<Reply>(item.path, { method: 'POST', body: JSON.stringify(item.body), signal }),
      ),
    );
  } catch (error) {
    if (!(error instanceof ApiError) || (error.status !== 401 && error.status !== 403)) throw error;
    // An expired login gets 403 from the score endpoints. Ask who we are: a 401 signs out.
    try {
      await withTimeout((signal) => api('/auth/me', { signal }));
    } catch (check) {
      if (check instanceof ApiError && check.status === 401) throw new LoginNeeded();
      throw check;
    }
    throw error;
  }
}
