import { localeTag } from './i18n';

// Date, time and place of an event. The server stores instants (UTC text ending in Z) plus the event's
// zone, and every date is shown in that zone, whatever the reader's zone is. Requests carry wall-clock
// text without an offset; the server converts, so there is no daylight-saving arithmetic here.

export interface EventDetails {
  starts_at?: string | null;
  ends_at?: string | null;
  timezone?: string | null;
  location?: string | null;
}

export const browserTimeZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';

/** `undefined` (the reader's zone) for a name that this browser's Intl does not know. */
function knownZone(zone: string | null | undefined): string | undefined {
  if (!zone) return undefined;
  try {
    new Intl.DateTimeFormat('en-GB', { timeZone: zone });
    return zone;
  } catch {
    return undefined;
  }
}

const parse = (iso: string | null | undefined): Date | null => {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
};

function wallParts(date: Date, zone: string | undefined): Record<string, string> {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: zone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date);
  return Object.fromEntries(parts.map((p) => [p.type, p.value]));
}

/** An instant as the `datetime-local` text of the zone: `2026-10-10T18:00`. Empty without one. */
export function toWallInput(iso: string | null | undefined, zone?: string | null): string {
  const date = parse(iso);
  if (!date) return '';
  const p = wallParts(date, knownZone(zone));
  return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`;
}

const wallAsUtc = (value: string): number => {
  const [day = '', time = '00:00'] = value.split('T');
  const [y, m, d] = day.split('-').map(Number);
  const [h, min] = time.split(':').map(Number);
  return Date.UTC(y!, m! - 1, d!, h!, min!);
};

/** Add calendar days to wall-clock text; no local clock is involved, so the time of day is kept. */
export function addDaysWall(value: string, days: number): string {
  const date = new Date(wallAsUtc(value));
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 16);
}

/** The calendar day of wall-clock text, as a local date (for `defaultTitle`). */
export function wallDate(value: string): Date | undefined {
  const [day = ''] = value.split('T');
  const [y, m, d] = day.split('-').map(Number);
  return y && m && d ? new Date(y, m - 1, d) : undefined;
}

const offsetOf = (date: Date, zone: string | undefined) =>
  wallAsUtc(toWallInput(date.toISOString(), zone ?? browserTimeZone()));

/** "Sat 10 October 2026, 18:00–21:00" (short: "Sat 10 Oct, 18:00"). Empty without a start. */
export function formatEventWhen(details: EventDetails, { short = false } = {}): string {
  const start = parse(details.starts_at);
  if (!start) return '';
  const zone = knownZone(details.timezone);
  const locale = localeTag();
  const thisYear = start.getFullYear() === new Date().getFullYear();
  const day = new Intl.DateTimeFormat(locale, {
    timeZone: zone,
    weekday: 'short',
    day: 'numeric',
    month: short ? 'short' : 'long',
    year: short && thisYear ? undefined : 'numeric',
  });
  const time = new Intl.DateTimeFormat(locale, {
    timeZone: zone,
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  });
  let text = `${day.format(start)}, ${time.format(start)}`;
  const end = short ? null : parse(details.ends_at);
  if (end)
    text +=
      day.format(end) === day.format(start)
        ? `–${time.format(end)}`
        : ` – ${day.format(end)}, ${time.format(end)}`;
  // Name the zone only for a reader whose clock shows another time.
  if (offsetOf(start, zone) !== offsetOf(start, undefined)) {
    const name = new Intl.DateTimeFormat(locale, { timeZone: zone, timeZoneName: 'short' })
      .formatToParts(start)
      .find((p) => p.type === 'timeZoneName')?.value;
    if (name) text += ` (${name})`;
  }
  return text;
}

export function isUpcoming(details: EventDetails, now: Date = new Date()): boolean {
  const start = parse(details.starts_at);
  return !!start && start > now;
}

/** Running and undated events keep their order; the ones still to start follow, soonest first. */
export function bySchedule(a: EventDetails, b: EventDetails): number {
  const later = Number(isUpcoming(a)) - Number(isUpcoming(b));
  if (later || !isUpcoming(a)) return later;
  return parse(a.starts_at)!.getTime() - parse(b.starts_at)!.getTime();
}
