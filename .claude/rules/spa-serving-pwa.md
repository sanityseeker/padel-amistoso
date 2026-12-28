---
paths:
  - "backend/api/__init__.py"
  - "frontend/service-worker.js"
  - "frontend/manifest.json"
  - "frontend/admin-app/src/pwa/**"
  - "frontend/admin-app/vite.config.ts"
  - "frontend/admin-app/index.html"
  - "tests/test_static_assets.py"
  - "tests/test_public_spa_routes.py"
  - "docker/**"
---

# Serving the SPA, subdomains and the PWA

## FastAPI serving (`backend/api/__init__.py`)

- `_spa_response(request)` serves the built `index.html` with `no-cache` + ETag. The demo
  instance gets the `demo-instance` class on `<html>`. Hashed files are served under
  `/admin-assets/`. With no build, every SPA route serves a short "not built" notice
  (`_no_build_response`). Docker builds the SPA in a Node stage.
- Catch-alls: `/admin/{rest:path}`, `/player/{rest:path}`, `/events/{rest:path}`,
  `/tv/{rest:path}`, `/register/{rest:path}`, `/club/{rest:path}`, `/guide/{rest:path}`. **Any other prefix
  returns 404 until you add a route here.**
- Root PWA files (`/manifest.json`, `/service-worker.js`, icons, `/404.png`) each have a
  hardcoded route. There is no generic static mount. A new root-level file needs its own
  route, or it returns 404.
- `subdomain_router` middleware: `{club-slug}.{domain}` serves the club landing page (the
  slug is looked up in the `clubs` table). `admin.{domain}` redirects to the apex.
- `_serve_404_page` serves the shell with status 404.
- Link previews: the `/register`, `/tv` and club shells get `<head>` tags from
  `backend/api/link_preview.py` (the only event data the shell may carry; see `public-pages.md`). The
  ETag covers the final HTML, and the response varies on `Accept-Language`.

## Service worker (`frontend/service-worker.js`)

- The backend templates the worker. `CACHE_NAME` gets a hash of the built `index.html`.
  `/*__SPA_ASSETS__*/` becomes the list of hashed shell files from
  `dist/.vite/manifest.json`. The chart and Info chunks are not precached. They are cached
  the first time they are used.
- Static assets are cache-first. HTML is network-first.
- A new or renamed static file must go into `STATIC_ASSETS`/`SHELL`, and you must bump
  `CACHE_NAME`. Also bump `CACHE_NAME` when the worker itself changes. If you do not,
  clients with a stale cache do not see the change.
- `SPA_PREFIXES` lists the React sections (`/admin /player /events /tv /register /club /guide`).
  Keep it in sync with the FastAPI catch-alls.
- `src/pwa/install.ts` holds the `beforeinstallprompt` listener behind `useInstall()`.

Guards: `tests/test_static_assets.py` (compression, ETag/304, worker templating,
manifest), `tests/test_public_spa_routes.py`, `tests/test_react_frontend_guards.py`.
