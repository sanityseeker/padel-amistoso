import { defineConfig } from '@playwright/test';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { server } from './playwright.config';

// Retakes the screenshots of the in-app guide (`npm run guide:shots`). Always a fresh, empty data
// directory: the script creates its own sample event, and real data must never appear in a picture.
const port = Number(process.env.AMISTOSO_GUIDE_PORT ?? 8013);
const dir = mkdtempSync(join(tmpdir(), 'amistoso-guide-'));

export default defineConfig({
  testDir: './guide-shots',
  workers: 1,
  timeout: 300_000,
  outputDir: join(dir, 'results'),
  use: { baseURL: `http://127.0.0.1:${port}`, actionTimeout: 15_000 },
  webServer: [server(port, dir)],
});
