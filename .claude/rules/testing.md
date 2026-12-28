---
paths:
  - "tests/**"
  - "frontend/admin-app/e2e/**"
  - "frontend/admin-app/playwright.config.ts"
---

# Testing

- `tests/` uses FastAPI's `TestClient` against the real app. It needs no server process.
- Test files are named after the feature area, not always after the source module. For
  example, `test_score_actions.py`, `test_convert_registration.py` and
  `test_registration_recovery.py` each cover several `routes_*.py` files. Look at
  `tests/conftest.py` for shared fixtures before you add new ones.
- Frontend guards: `tests/test_react_frontend_guards.py` (CSS budget, token separation,
  shell rules), `tests/test_public_spa_routes.py` (SPA routes), `tests/test_static_assets.py`
  (compression, ETag/304, service-worker templating, manifest).
- Browser tests: `npm run test:e2e` in `frontend/admin-app`. Each run uses a separate
  temporary database on port 8011, plus a demo instance on 8012. Playwright tests open only
  the React (Mantine) pages. The Playwright projects are the app's components (`admin`, `pozo`,
  `formats`, `player`, `shell`, `public`); add `-- --project=pozo` to run one. CI runs each in its own job.
- Pozo: `test_pozo_*.py` and `e2e/pozo*.spec.ts`. A new event type needs a case in the tests that walk
  score, clear, history and rating rebuild; unknown types fail silently there.
- Coverage: `uv run pytest tests/ --cov=backend --cov-report=term-missing`.
