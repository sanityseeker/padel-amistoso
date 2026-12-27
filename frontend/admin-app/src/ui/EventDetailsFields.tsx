import { useLayoutEffect, useRef } from 'react';
import { SimpleGrid, Stack, Text, TextInput } from '@mantine/core';
import { browserTimeZone, toWallInput, type EventDetails } from '../eventTime';
import { t as tx, useLocale } from '../i18n';

/** The form's state: wall-clock text in the event's zone. */
export interface EventDetailsValue {
  starts: string;
  ends: string;
  location: string;
  /** The stored zone; `null` = the organizer's browser zone. */
  timezone: string | null;
}

export function eventDetailsValue(details?: EventDetails | null): EventDetailsValue {
  const zone = details?.timezone ?? null;
  return {
    starts: toWallInput(details?.starts_at, zone),
    ends: toWallInput(details?.ends_at, zone),
    location: details?.location ?? '',
    timezone: zone,
  };
}

/** The message for a combination the server refuses, or `null`. */
export function eventDetailsError({ starts, ends }: EventDetailsValue): string | null {
  if (!ends) return null;
  if (!starts) return 'An end time needs a start time.';
  return ends <= starts ? 'The end must be after the start.' : null;
}

/** The request fields; an empty one is `null`, which clears it. */
export function eventDetailsBody(value: EventDetailsValue) {
  return {
    starts_at: value.starts || null,
    ends_at: value.ends || null,
    location: value.location.trim() || null,
    timezone: value.timezone || browserTimeZone(),
  };
}

// A jump to the refused "Ends" field must end clear of the header, and of the bars below the page.
const ENDS_SCROLL_MARGIN = {
  scrollMarginTop: 'calc(var(--app-shell-header-offset, 0px) + 3rem)',
  scrollMarginBottom:
    'calc(var(--app-tabs-height, 0px) + var(--app-action-bar-clearance, 0px) + 3rem)',
};

export function EventDetailsFields({
  value,
  onChange,
}: {
  value: EventDetailsValue;
  onChange: (value: EventDetailsValue) => void;
}) {
  useLocale();
  const set = (change: Partial<EventDetailsValue>) => onChange({ ...value, ...change });
  const error = eventDetailsError(value);
  const foreignZone = value.timezone && value.timezone !== browserTimeZone();
  // Native validity: a form with these fields does not submit, and the browser goes to the field.
  const message = error ? tx(error) : '';
  const endsRef = useRef<HTMLInputElement>(null);
  useLayoutEffect(() => endsRef.current?.setCustomValidity(message), [message]);
  return (
    <Stack gap="xs">
      <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
        <TextInput
          type="datetime-local"
          label={tx('Starts')}
          value={value.starts}
          onChange={(e) => set({ starts: e.currentTarget.value })}
        />
        <TextInput
          ref={endsRef}
          styles={{ input: ENDS_SCROLL_MARGIN }}
          type="datetime-local"
          label={tx('Ends')}
          value={value.ends}
          error={message || undefined}
          onChange={(e) => set({ ends: e.currentTarget.value })}
        />
      </SimpleGrid>
      {foreignZone && (
        <Text size="xs" c="dimmed">
          {tx('Times are in the {zone} time zone.', { zone: value.timezone! })}
        </Text>
      )}
      <TextInput
        label={tx('Location')}
        maxLength={200}
        value={value.location}
        onChange={(e) => set({ location: e.currentTarget.value })}
      />
    </Stack>
  );
}
