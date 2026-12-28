import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { adminHeaders, openTournament } from './helpers';

// The signals of the Pozo countdown: who hears them, and that each one sounds exactly once.

const PHONE = { width: 390, height: 844 };
const HD = { width: 1920, height: 1080 };
const NAMES = ['Ana', 'Beto', 'Carla', 'Diego', 'Elena', 'Fabio', 'Gala', 'Hugo'];
// Pitch and length, as the stub records them.
const TEST = '880/0.15';
const START = '660/0.5';
const MINUTE = '880/0.25';
const ZERO = '880/1.5';

/** A Web Audio that records the tones. Like a browser, it is silent until resumed. */
function stubAudio() {
  const tones: string[] = [];
  (window as unknown as { __tones: string[] }).__tones = tones;
  class Context {
    state = 'suspended';
    currentTime = 0;
    destination = {};
    onstatechange: (() => void) | null = null;
    async resume() {
      this.state = 'running';
      this.onstatechange?.();
    }
    createOscillator() {
      let from = 0;
      const node = {
        frequency: { value: 0 },
        connect() {},
        start(at: number) {
          from = at;
        },
        stop(at: number) {
          tones.push(`${node.frequency.value}/${Number((at - from).toFixed(2))}`);
        },
      };
      return node;
    }
    createGain() {
      const gain = { setValueAtTime() {}, linearRampToValueAtTime() {} };
      return { gain, connect() {} };
    }
  }
  Object.assign(window, { AudioContext: Context });
}

const tones = (page: Page) =>
  page.evaluate(() => (window as unknown as { __tones: string[] }).__tones);

async function createPozo(request: APIRequestContext, label: string) {
  const headers = await adminHeaders(request);
  const name = `${label} ${Date.now()}-${Math.floor(Math.random() * 1000)}`;
  const created = await request.post('/api/tournaments/pozo', {
    headers,
    data: { name, player_names: NAMES, court_names: ['Court 1', 'Court 2'], num_rounds: 4 },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  const id = (await created.json()).id as string;
  const drawn = await request.post(`/api/tournaments/${id}/pozo/next-round`, {
    headers,
    data: { expected_round: 0 },
  });
  expect(drawn.ok(), await drawn.text()).toBeTruthy();
  return { id, name };
}

async function timer(request: APIRequestContext, id: string, action: string, minutes?: number) {
  const r = await request.post(`/api/tournaments/${id}/round-timer`, {
    headers: await adminHeaders(request),
    data: { action, minutes },
  });
  expect(r.ok(), await r.text()).toBeTruthy();
}

/** A countdown of two minutes, from the start. */
async function restart(request: APIRequestContext, id: string) {
  await timer(request, id, 'reset', 2);
  await timer(request, id, 'start');
}

const clock = (page: Page, state: string) =>
  expect(page.getByTestId('tv-round-timer')).toHaveAttribute('data-state', state);
/** Keep the countdown the page has: a read would count the server's time, not the page's. */
const offline = (page: Page) =>
  page.route('**/round-timer', (route) =>
    route.request().method() === 'GET' ? route.abort() : route.continue(),
  );
const online = (page: Page) => page.unroute('**/round-timer');
/** The connection comes back: the page reads the timer again. */
async function reconnect(page: Page) {
  // Listen first: the retry of a read that failed offline can come while the clock runs, and then
  // the page does not read again.
  const read = page.waitForResponse((r) => r.url().endsWith('/round-timer'));
  // A read younger than this is not repeated.
  await page.clock.runFor(11_000);
  await page.evaluate(() => {
    window.dispatchEvent(new Event('offline'));
    window.dispatchEvent(new Event('online'));
  });
  await read;
}

/** Move the page's clock to about *seconds* before the end. */
async function jumpTo(page: Page, request: APIRequestContext, id: string, seconds: number) {
  const body = await (await request.get(`/api/tournaments/${id}/round-timer`)).json();
  await page.clock.fastForward(Math.round((body.remaining_seconds - seconds) * 1000));
}

const button = (page: Page) => page.getByRole('button', { name: /Turn on sound|Sound on/ });

test('TV: off until tapped, one signal at the start, one minute before and at zero', async ({
  page,
  request,
}) => {
  await page.setViewportSize(HD);
  const { id } = await createPozo(request, 'Sound TV');
  await timer(request, id, 'reset', 2);
  await page.addInitScript(stubAudio);
  await page.clock.install();
  await page.goto(`/tv/${id}`);
  await clock(page, 'ready');
  await expect(button(page)).toHaveText('Turn on sound');
  await expect(button(page)).toHaveAttribute('aria-pressed', 'false');
  await restart(request, id);
  await clock(page, 'running');
  expect(await tones(page)).toEqual([]);

  await timer(request, id, 'reset');
  await clock(page, 'ready');
  await button(page).click();
  await expect(button(page)).toHaveText('Sound on');
  await expect(button(page)).toHaveAttribute('aria-pressed', 'true');
  await expect.poll(() => tones(page)).toEqual([TEST]);

  await timer(request, id, 'start');
  await expect.poll(() => tones(page)).toEqual([TEST, START]);
  // Neither a new read nor a pause and Continue starts it a second time.
  await reconnect(page);
  await timer(request, id, 'pause');
  await clock(page, 'paused');
  await timer(request, id, 'start');
  await clock(page, 'running');
  expect(await tones(page)).toEqual([TEST, START]);

  await offline(page);
  await jumpTo(page, request, id, 58);
  await expect.poll(() => tones(page)).toEqual([TEST, START, MINUTE]);
  await page.clock.runFor(2000);
  expect(await tones(page)).toEqual([TEST, START, MINUTE]);
  await page.clock.fastForward('00:59');
  await expect.poll(() => tones(page)).toEqual([TEST, START, MINUTE, ZERO]);
  await page.clock.runFor(3000);
  await online(page);
  await reconnect(page);
  expect(await tones(page)).toEqual([TEST, START, MINUTE, ZERO]);

  // The next countdown has its signals again.
  await restart(request, id);
  await expect.poll(() => tones(page)).toEqual([TEST, START, MINUTE, ZERO, START]);

  // After a reload the wish is remembered and the button stands out, but nothing sounds.
  await page.reload();
  await clock(page, 'running');
  await expect(button(page)).toHaveText('Turn on sound');
  await expect(button(page)).toHaveAttribute('aria-pressed', 'false');
  await expect(button(page)).toHaveAttribute('data-variant', 'filled');
  await restart(request, id);
  await clock(page, 'running');
  expect(await tones(page)).toEqual([]);
  await button(page).click();
  await expect.poll(() => tones(page)).toEqual([TEST]);
  // Switched off again, and it stays off.
  await button(page).click();
  await expect(button(page)).toHaveAttribute('data-variant', 'subtle');
  await restart(request, id);
  await clock(page, 'running');
  expect(await tones(page)).toEqual([TEST]);
});

test('TV: nothing for a pause, a reset or a page that wakes up after zero', async ({
  page,
  request,
}) => {
  await page.setViewportSize(HD);
  const { id } = await createPozo(request, 'Sound sleep');
  await timer(request, id, 'reset', 2);
  await page.addInitScript(stubAudio);
  await page.clock.install();
  await page.goto(`/tv/${id}`);
  await button(page).click();
  await timer(request, id, 'start');
  await expect.poll(() => tones(page)).toEqual([TEST, START]);
  await timer(request, id, 'pause');
  await clock(page, 'paused');
  await page.clock.fastForward('05:00');
  await timer(request, id, 'reset');
  await clock(page, 'ready');
  await page.clock.fastForward('05:00');
  expect(await tones(page)).toEqual([TEST, START]);

  await timer(request, id, 'start');
  await expect.poll(() => tones(page)).toEqual([TEST, START, START]);
  await offline(page);
  await page.clock.fastForward('10:00');
  await clock(page, 'running');
  await expect(page.getByTestId('golden-point')).toBeVisible();
  await page.clock.runFor(2000);
  expect(await tones(page)).toEqual([TEST, START, START]);
});

test('TV: no button without a timer or without Web Audio', async ({ page, request }) => {
  const { id } = await createPozo(request, 'No sound');
  await timer(request, id, 'off');
  await page.goto(`/tv/${id}`);
  await expect(page.getByTestId('tv-ladder')).toBeVisible();
  await expect(button(page)).toHaveCount(0);

  await timer(request, id, 'reset', 2);
  await expect(button(page)).toBeVisible();
  await page.addInitScript(() => {
    Object.assign(window, { AudioContext: undefined, webkitAudioContext: undefined });
  });
  await page.reload();
  await clock(page, 'ready');
  await expect(button(page)).toHaveCount(0);
});

test('organizer: a switch that is off by default and remembered on the phone', async ({
  page,
  request,
}) => {
  await page.setViewportSize(PHONE);
  const { id, name } = await createPozo(request, 'Sound organizer');
  await timer(request, id, 'reset', 2);
  await page.addInitScript(stubAudio);
  await page.clock.install();
  await openTournament(page, id, name);
  const panel = page.getByTestId('round-timer');
  const sound = panel.getByRole('button', { name: 'Sound', exact: true });
  await expect(sound).toHaveAttribute('aria-pressed', 'false');
  // One row, as without the switch (about 65 px): the courts stay where they were on a phone.
  expect((await panel.boundingBox())!.height).toBeLessThan(70);
  await page.screenshot({
    path: '/tmp/claude-1000/s/493567383363/scratchpad/snd-shots/panel-390.png',
  });

  await panel.getByRole('button', { name: 'Start' }).click();
  await expect(panel).toHaveAttribute('data-state', 'running');
  expect(await tones(page)).toEqual([]);

  await panel.getByRole('button', { name: 'Reset' }).click();
  await panel.getByRole('button', { name: 'Confirm: reset' }).click();
  await expect(panel).toHaveAttribute('data-state', 'ready');
  await sound.click();
  await expect(sound).toHaveAttribute('aria-pressed', 'true');
  await panel.getByRole('button', { name: 'Start' }).click();
  await expect.poll(() => tones(page)).toEqual([TEST, START]);
  // The signals do not depend on the tab that shows the clock.
  await page.getByRole('tab', { name: 'Standings' }).click();
  await expect(panel).toBeHidden();
  await offline(page);
  await jumpTo(page, request, id, 58);
  await expect.poll(() => tones(page)).toEqual([TEST, START, MINUTE]);
  await page.clock.fastForward('00:59');
  await expect.poll(() => tones(page)).toEqual([TEST, START, MINUTE, ZERO]);
  await online(page);

  // Remembered, and the tap on Start unlocks the sound again.
  await timer(request, id, 'reset');
  await page.reload();
  await page.getByRole('tab', { name: 'Courts' }).click();
  await expect(panel).toHaveAttribute('data-state', 'ready');
  await expect(sound).toHaveAttribute('aria-pressed', 'false');
  await panel.getByRole('button', { name: 'Start' }).click();
  await expect(sound).toHaveAttribute('aria-pressed', 'true');
  await expect.poll(() => tones(page)).toEqual([START]);
});
