# CLAUDE.md

Guidance for Claude Code in this repository. This file is always in context, so keep it
short. The module details are in `.claude/rules/*.md`. Claude Code loads each of those files
automatically when it works on files that match the `paths:` in that file's frontmatter. When a
task touches a module before you open any of its files (for example, while you plan), read the
rule file yourself.

| Rule file | Loaded for |
| --- | --- |
| `.claude/rules/backend-api.md` | `backend/api/**`, `backend/auth/**`, `backend/config.py`: routes, state, DB, middleware, auth |
| `.claude/rules/tournament-engine.md` | `backend/tournaments/**`, `backend/models.py`, `backend/viz/**`: pure engine logic |
| `.claude/rules/ratings-elo.md` | ELO engine, club/community chains, rating scope, leaderboards, player cards |
| `.claude/rules/frontend.md` | `frontend/admin-app/**`: React SPA layout, theme, CSS budget, i18n, sessions |
| `.claude/rules/public-pages.md` | TV, sign-up, club landing and 404 pages (anonymous React screens) |
| `.claude/rules/spa-serving-pwa.md` | How FastAPI serves the SPA, subdomains, service worker, manifest |
| `.claude/rules/testing.md` | `tests/**`, `frontend/admin-app/e2e/**` |

## What this is

A FastAPI + React web app for padel/tennis tournaments (Group+Playoff, Mexicano, Direct
Playoffs), registration lobbies, a Player Hub with ELO ratings, clubs/communities, and
live TV/spectator views. It runs as a single process. Tournament state is in memory and is
written to SQLite (`data/padel.db`) after every mutation. `README.md` describes the
*behavior* correctly (Mexicano knobs, ELO formula, auth flows, env vars), but its "Project
structure" section is stale. Use the layout below.

## Commands

```bash
uv sync                                              # install deps (.venv)
uv run uvicorn backend.api:app --reload --port 8000  # dev server
uv run ruff check . [--fix]   /   uv run ruff format [--check] .
uv run pytest tests/ [-x] [-v]                       # TestClient, no server needed
uv run pytest tests/test_api.py::TestGroupPlayoffAPI::test_create -v
uv run pre-commit run --all-files
# frontend (frontend/admin-app): npm ci | npm run dev (5173, proxies API to 8000) | npm run build | npm run test:e2e
```

Releases: `uv run cz bump` (Conventional Commits: `feat:`, `fix:`, `feat!:`). See the README
section "Releasing a new version".

## Architecture map

- `backend/models.py`: shared dataclasses/enums. `backend/tournaments/`: pure engine logic
  with no HTTP code. `backend/api/`: FastAPI app, in-memory state, SQLite and the
  `routes_*.py` files for each feature. `backend/auth/`: admin JWT + bcrypt.
  `backend/viz/`: bracket diagrams. `backend/config.py`: env vars.
- `frontend/admin-app/`: one React + TypeScript + Vite + Mantine SPA. It serves `/admin`,
  `/player`, `/events`, `/tv`, `/register`, `/club`. `frontend/service-worker.js` +
  `manifest.json` make it a PWA.
- Two independent auth systems share one DB: organizer JWT accounts, and player
  passphrase/QR credentials for self-scoring.

## Invariants that apply everywhere

- **One process/worker per data directory.** State is process-local. To scale, run more
  instances with different `PADEL_DATA_DIR`s, not more uvicorn workers.
- **A new top-level SPA section or root-level file needs a FastAPI route** in
  `backend/api/__init__.py`. Without one it returns 404 (see `spa-serving-pwa.md`).
- **Every new UI string needs Spanish and Russian entries** (`locales/es.json`, `ru.json`).
- Never send an admin JWT with a player action. Anonymous pages never read `padel-auth-token`.
- Every page keeps the Ko-fi + GitHub `SupportFooter`.

## Conventions

- No emojis in padel/tennis-facing content unless explicitly requested.
- Grep for existing patterns/utilities before you add new ones. The codebase is large.
- `exploration.md` (repo root, untracked) holds notes from earlier investigations. Search it
  for findings on your area before you explore, and append new findings to it.
  `react-plan.md` (untracked) is the status document for the React migration.
- Python: `from __future__ import annotations`, type hints on signatures, `str | None`,
  pydantic models for structured data (never bare dicts/tuples).
