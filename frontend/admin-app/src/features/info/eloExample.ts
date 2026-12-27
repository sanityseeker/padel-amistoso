// POST /api/explain/elo is anonymous arithmetic. It is called with a plain fetch, never `api()` or
// `playerApi()`, so that no admin or player token leaves the browser with it.

export interface EloExampleBody {
  rating: number;
  matches_played: number;
  partner_rating: number | null;
  opponent_ratings: number[];
  score_format: 'points' | 'one_set' | 'sets';
  points?: number[];
  sets?: number[][];
}

export interface EloExample {
  delta: number;
  rating_after: number;
}

export async function fetchEloExample(body: string, signal: AbortSignal): Promise<EloExample> {
  const response = await fetch('/api/explain/elo', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body,
    signal,
  });
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return (await response.json()) as EloExample;
}
