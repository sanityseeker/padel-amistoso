import {
  expect,
  type APIRequestContext,
  type Browser,
  type Locator,
  type Page,
} from '@playwright/test';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { adminHeaders } from '../e2e/helpers';

const here = dirname(fileURLToPath(import.meta.url));
export const OUT = process.env.GUIDE_OUT ?? join(here, '../src/features/guide/shots');
export const LANGS = (process.env.GUIDE_LANGS ?? 'en,es,ru').split(',');

export const PHONE = { width: 390, height: 780 };
export const DESKTOP = { width: 1100, height: 760 };

// Invented names: no real person appears in a picture.
export const NAMES = ['Alex', 'Bruno', 'Carla', 'Diego', 'Elena', 'Fabio', 'Gala', 'Hugo'];
export const COURTS = ['Court 1', 'Court 2'];

export async function api(
  request: APIRequestContext,
  method: 'get' | 'post' | 'put' | 'patch',
  url: string,
  data?: unknown,
  headers?: Record<string, string>,
) {
  const res = await request[method](url, {
    data,
    headers: headers ?? (await adminHeaders(request)),
  });
  expect(res.ok(), `${method} ${url} ${res.status()} ${await res.text()}`).toBeTruthy();
  return res.json();
}

export interface Secret {
  name: string;
  passphrase: string;
}
export interface Match {
  id: string;
  team1_ids: string[];
  team2_ids: string[];
}

/** Draws a ring around the control that a step talks about. */
async function ring(target: Locator) {
  await target.evaluate((el) => {
    (el as HTMLElement).style.outline = '3px solid #f76707';
    (el as HTMLElement).style.outlineOffset = '2px';
  });
}

/** Ring positions by language and picture: the slides tap and zoom on them. */
const spots: Record<string, Record<string, number[]>> = {};

/** Adds this run's ring positions to those of the other spec file. */
export function saveSpots(lang: string) {
  const file = join(OUT, lang, 'spots.json');
  const before = existsSync(file) ? JSON.parse(readFileSync(file, 'utf8')) : {};
  writeFileSync(file, JSON.stringify({ ...before, ...spots[lang] }, null, 2) + '\n');
}

export async function shoot(
  browser: Browser,
  page: Page,
  lang: string,
  name: string,
  target?: Locator,
) {
  if (target) {
    // Lists re-render while their data arrives, which detaches the control for a moment.
    await page.waitForLoadState('networkidle').catch(() => undefined);
    await expect(async () => {
      await target.evaluate((el) => el.scrollIntoView({ block: 'center' }), undefined, {
        timeout: 2000,
      });
      await ring(target);
    }).toPass({ timeout: 15_000 });
  }
  await page.waitForLoadState('networkidle').catch(() => undefined);
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(400);
  if (target) {
    const box = (await target.boundingBox())!;
    const view = page.viewportSize()!;
    const pct = (value: number, size: number) => Math.round((value / size) * 1000) / 10;
    (spots[lang] ??= {})[name] = [
      pct(box.x, view.width),
      pct(box.y, view.height),
      pct(box.width, view.width),
      pct(box.height, view.height),
    ];
  }
  const png = await page.screenshot({ animations: 'disabled', caret: 'hide' });
  // The browser does the WebP encoding, so no image library is needed.
  const tool = await browser.newPage();
  const webp = await tool.evaluate(async (data) => {
    const img = new Image();
    img.src = `data:image/png;base64,${data}`;
    await img.decode();
    const scale = Math.min(1, 1650 / img.width);
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(img.width * scale);
    canvas.height = Math.round(img.height * scale);
    canvas.getContext('2d')!.drawImage(img, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/webp', 0.72).split(',')[1]!;
  }, png.toString('base64'));
  await tool.close();
  mkdirSync(join(OUT, lang), { recursive: true });
  writeFileSync(join(OUT, lang, `guide-${name}.webp`), Buffer.from(webp, 'base64'));
  if (target)
    await target.evaluate((el) => ((el as HTMLElement).style.outline = '')).catch(() => undefined);
}

export async function context(browser: Browser, lang: string, phone: boolean) {
  const ctx = await browser.newContext({
    viewport: phone ? PHONE : DESKTOP,
    deviceScaleFactor: 2,
    isMobile: phone,
    hasTouch: phone,
    colorScheme: 'light',
  });
  await ctx.addInitScript((l) => {
    localStorage.setItem('amistoso-lang', l);
    localStorage.setItem('amistoso-theme', 'light');
  }, lang);
  return ctx;
}
