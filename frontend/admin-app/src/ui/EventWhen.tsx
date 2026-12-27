import { Anchor, Group, Stack, Text } from '@mantine/core';
import { IconCalendarEvent, IconCalendarPlus, IconMapPin } from '@tabler/icons-react';
import type { ReactNode } from 'react';
import { formatEventWhen, type EventDetails } from '../eventTime';
import { t as tx, useLocale } from '../i18n';
import classes from './EventWhen.module.css';

// When and where an event is played, in the event's zone. Renders nothing without a date or a place.
export function EventWhen({
  details,
  calendarHref,
  size = 'sm',
}: {
  details: EventDetails;
  /** The event's `calendar.ics`; shown only with a date. */
  calendarHref?: string;
  size?: 'sm' | 'tv';
}) {
  useLocale();
  const when = formatEventWhen(details);
  if (!when && !details.location) return null;
  const tv = size === 'tv';
  const line = (icon: ReactNode, text: string) => (
    <Group gap={6} wrap="nowrap" align="center">
      {icon}
      <Text span size="sm" miw={0} className={`${classes.line} ${tv ? classes.tv : ''}`}>
        {text}
      </Text>
    </Group>
  );
  const icon = { size: tv ? '1.2em' : 16, style: { flexShrink: 0 }, 'aria-hidden': true } as const;
  return (
    <Stack gap={2} align={tv ? 'center' : undefined} data-testid="event-when">
      {when && line(<IconCalendarEvent {...icon} />, when)}
      {details.location && line(<IconMapPin {...icon} />, details.location)}
      {when && calendarHref && (
        // No `download`: iOS then opens its own calendar sheet.
        <Anchor href={calendarHref} size="sm">
          <Group component="span" gap={6} wrap="nowrap" display="inline-flex">
            <IconCalendarPlus {...icon} />
            {tx('Add to calendar')}
          </Group>
        </Anchor>
      )}
    </Stack>
  );
}
