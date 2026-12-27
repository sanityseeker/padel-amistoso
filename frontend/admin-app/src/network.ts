/** The request did not reach the server, or no usable answer came back. */
export class NetworkError extends Error {
  constructor() {
    super('No connection. Check your network and try again.');
    this.name = 'NetworkError';
  }
}

/** `fetch` with one error type for a failed request. A caller's own abort is rethrown as it is. */
export async function request(url: string, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(url, init);
  } catch (error) {
    if (init?.signal?.aborted) throw error;
    throw new NetworkError();
  }
}

const TIMEOUT_MS = 15_000;

/** One request with a time limit; running out of time counts as no connection. */
export async function withTimeout<T>(run: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    return await run(controller.signal);
  } catch (error) {
    if (controller.signal.aborted) throw new NetworkError();
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

/** Success needs the server's own answer: a 200 page from a Wi-Fi login is not one. */
export function confirmed<T>(body: T): T {
  if ((body as { ok?: unknown } | null)?.ok !== true) throw new NetworkError();
  return body;
}

/** True when the server itself answers, not the browser cache or a Wi-Fi login page. */
export async function serverReachable(): Promise<boolean> {
  try {
    return await withTimeout(async (signal) => {
      const response = await request('/api/config', { cache: 'no-store', signal });
      return response.ok && 'demo_instance' in (await response.json());
    });
  } catch {
    return false;
  }
}
