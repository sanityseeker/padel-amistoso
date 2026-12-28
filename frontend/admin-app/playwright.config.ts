import { defineConfig, devices } from '@playwright/test';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

// Exported so specs can mint invite/reset tokens straight into the server's database.
process.env.AMISTOSO_E2E_DATA_DIR ??= mkdtempSync(join(tmpdir(), 'amistoso-admin-e2e-'));
const dataDir = process.env.AMISTOSO_E2E_DATA_DIR;
const demoDir = mkdtempSync(join(tmpdir(), 'amistoso-admin-e2e-demo-'));
const testPort = Number(process.env.AMISTOSO_E2E_PORT ?? 8011);
export const server = (port: number, dir: string, extra: Record<string, string> = {}) => ({
  command: `../../.venv/bin/python -m uvicorn backend.api:app --app-dir ../.. --host 127.0.0.1 --port ${port}`,
  url: `http://127.0.0.1:${port}/api/config`,
  reuseExistingServer: false,
  env: {
    AMISTOSO_DATA_DIR: dir,
    PADEL_DATA_DIR: dir,
    PADEL_ADMIN_PASSWORD: 'test-admin-2026',
    // Never send real mail from browser tests, whatever the developer's .env says.
    AMISTOSO_SMTP_HOST: '',
    AMISTOSO_DEMO_INSTANCE: '0',
    // Every test comes from 127.0.0.1: the production limit of 20 creations a minute would trip.
    AMISTOSO_CREATE_RATE_LIMIT: '1000',
    AMISTOSO_DOMAIN: '',
    PADEL_JWT_SECRET: 'isolated-browser-tests-signing-secret-2026',
    ALLOWED_ORIGINS: `http://127.0.0.1:${port}`,
    ...extra,
  },
});
const ci = !!process.env.CI;

// The app's components. CI runs each in a job of its own: a component added or renamed here must
// also change in the matrix of .github/workflows/ci.yml. A spec that matches none is in `admin`.
const components: Record<string, RegExp> = {
  pozo: /[\\/]pozo[^\\/]*\.spec\.ts$/,
  formats:
    /[\\/](create-formats|disputes|event-basics|history-export|league|league-setup|mexicano-setup|playoff-seeding|scoring|standings-phone|tournament-flow|withdrawals|workspace)\.spec\.ts$/,
  player: /[\\/](player[^\\/]*|profile-delete|account|ios-install)\.spec\.ts$/,
  // What all screens share: navigation, looks, language, phone layouts and unsent scores.
  shell:
    /[\\/](nav|theme|language|phone|phone-tables|touch-phone|switcher|chips|reachability|polish|ux-fixes|outbox)\.spec\.ts$/,
  // Pages that need no login.
  public: /[\\/](tv|club|events|register|notfound|guide|elo-calculator)\.spec\.ts$/,
};
const chrome = devices['Desktop Chrome'];

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  // CI machines are slow and uneven. A test that passes only the second time is listed as flaky.
  retries: ci ? 1 : 0,
  expect: { timeout: ci ? 15_000 : 5_000 },
  use: { baseURL: `http://127.0.0.1:${testPort}`, trace: 'retain-on-failure' },
  projects: [
    { name: 'admin', testIgnore: Object.values(components), use: { ...chrome } },
    ...Object.entries(components).map(([name, testMatch]) => ({
      name,
      testMatch,
      use: { ...chrome },
    })),
  ],
  // The second server is the demo instance (port 8012): it mints throwaway sandbox accounts.
  webServer: [
    server(testPort, dataDir),
    server(testPort + 1, demoDir, { AMISTOSO_DEMO_INSTANCE: '1' }),
  ],
});
