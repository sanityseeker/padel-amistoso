import { useEffect } from 'react';
import { useLocation } from 'react-router-dom';

// "Open event" in the banner may lead to the address that is already open. The link carries the match,
// and the page brings it on screen.
export const revealState = (matchId: string) => ({ showMatch: matchId });

/** `reveal` opens what hides the match; the scroll follows. */
export function useRevealMatch(ready: boolean, reveal: (matchId: string) => void) {
  const { key, state } = useLocation();
  useEffect(() => {
    const matchId = (state as Partial<ReturnType<typeof revealState>> | null)?.showMatch;
    if (!ready || !matchId) return;
    reveal(matchId);
    // After the view is back and a folded section has opened. No cleanup: `reveal` may change the address.
    window.setTimeout(
      () =>
        document
          .querySelector(`[data-match-id="${CSS.escape(matchId)}"]`)
          ?.scrollIntoView({ block: 'center' }),
      250,
    );
  }, [key, ready]); // eslint-disable-line react-hooks/exhaustive-deps
}
