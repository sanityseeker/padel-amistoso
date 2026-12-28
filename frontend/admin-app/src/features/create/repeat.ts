// "Repeat event", for a lobby and for a tournament: the date to suggest and the name that goes with it.
import { addDaysWall, toWallInput, wallDate, type EventDetails } from '../../eventTime';
import { eventDetailsValue, type EventDetailsValue } from '../../ui';
import { titleDate } from './rules';

/** The old date and time, a week later, as often as it takes to be ahead. Empty without a date. */
export function nextWeek(event: EventDetails): EventDetailsValue {
  const old = eventDetailsValue(event);
  if (!old.starts) return old;
  const now = toWallInput(new Date().toISOString(), old.timezone);
  let days = 7;
  while (addDaysWall(old.starts, days) <= now) days += 7;
  return {
    ...old,
    starts: addDaysWall(old.starts, days),
    ends: old.ends ? addDaysWall(old.ends, days) : '',
  };
}

/** A date written into the old name follows the new date. */
export function nameFor(event: EventDetails & { name: string }, starts: string): string {
  const before = wallDate(toWallInput(event.starts_at, event.timezone));
  const after = wallDate(starts);
  return before && after ? event.name.replace(titleDate(before), titleDate(after)) : event.name;
}
