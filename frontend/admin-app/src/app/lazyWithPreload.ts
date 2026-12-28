import { lazy, type ComponentType, type LazyExoticComponent } from 'react';

// React.lazy takes any component type; the props are checked where the route renders it.
type AnyComponent = ComponentType<any>;

export type PreloadableComponent<T extends AnyComponent> = LazyExoticComponent<T> & {
  /** Starts loading the route's chunk now (idle time, hover, focus, touch). Safe to call often. */
  preload: () => Promise<unknown>;
};

// Vite never asks again for a stylesheet that failed, so the next load of a page does.
const failedStyles = new Set<HTMLLinkElement>();
window.addEventListener(
  'error',
  ({ target }) => {
    if (target instanceof HTMLLinkElement && target.rel === 'stylesheet') failedStyles.add(target);
  },
  true,
);
function retryStyles() {
  for (const link of failedStyles) link.replaceWith(link.cloneNode());
  failedStyles.clear();
}

/** `React.lazy` with a `.preload()`. The import promise is shared with the lazy component, so a
 *  preloaded route renders without suspending. A failed preload is forgotten, so the next preload or
 *  render tries again. A failed render stays failed (`React.lazy` keeps it) until a reload. */
export function lazyWithPreload<T extends AnyComponent>(
  load: () => Promise<{ default: T }>,
): PreloadableComponent<T> {
  let pending: Promise<{ default: T }> | null = null;
  const start = () => {
    if (!pending) {
      retryStyles();
      pending = load().catch((error: unknown) => {
        pending = null;
        throw error;
      });
    }
    return pending;
  };
  const component = lazy(start) as PreloadableComponent<T>;
  component.preload = () => start().catch(() => undefined);
  return component;
}
