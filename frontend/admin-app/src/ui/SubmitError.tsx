import { useEffect, useRef } from 'react';
import { MutationError } from './MutationError';

/** The refusal of a submit, at the top of a form that is longer than the screen: it comes into view.
 *  Give it `key={mutation.submittedAt}`, so each attempt is scrolled to and read out again. Not for
 *  query errors: a background refetch must never move the page. */
export function SubmitError({ error }: { error: Error | null }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!error) return;
    const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    ref.current?.scrollIntoView({ block: 'nearest', behavior: still ? 'auto' : 'smooth' });
  }, [error]);
  return error ? (
    <div
      ref={ref}
      style={{
        scrollMarginTop: 'calc(var(--app-shell-header-offset, 0px) + var(--mantine-spacing-md))',
      }}
    >
      <MutationError error={error} />
    </div>
  ) : null;
}
