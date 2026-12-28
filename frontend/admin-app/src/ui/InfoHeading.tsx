import { useState, type ReactNode } from 'react';
import { ActionIcon, Group, Popover, Text } from '@mantine/core';
import { IconInfoCircle } from '@tabler/icons-react';
import { t as tx, useLocale } from '../i18n';

// The info button of a heading. It opens on click, so it works by touch and keyboard too.
export function InfoButton({ topic, children }: { topic: string; children: ReactNode }) {
  useLocale();
  const [opened, setOpened] = useState(false);
  return (
    <Popover
      opened={opened}
      onChange={setOpened}
      width={300}
      position="bottom"
      withArrow
      shadow="md"
    >
      <Popover.Target>
        <ActionIcon
          size="sm"
          aria-label={tx('More about: {topic}', { topic })}
          onClick={() => setOpened((o) => !o)}
          onKeyDown={(e) => {
            if (e.key === 'Escape') setOpened(false);
          }}
          // Inside a dialog, Esc closes this explanation first and leaves the dialog open.
          data-mantine-stop-propagation={opened || undefined}
        >
          <IconInfoCircle size={16} />
        </ActionIcon>
      </Popover.Target>
      <Popover.Dropdown maw="calc(100vw - 32px)">
        <Text size="sm">{children}</Text>
      </Popover.Dropdown>
    </Popover>
  );
}

// A small heading with an info button. Keep the screen to short labels and put the longer explanation
// behind the button.
export function InfoHeading({
  title,
  children,
  htmlFor,
  topic = title,
}: {
  title: string;
  children: ReactNode;
  /** The heading is the visible label of this input. */
  htmlFor?: string;
  /** Names the info button, when it must differ from the title. */
  topic?: string;
}) {
  return (
    <Group gap={4} wrap="nowrap">
      <Text
        size="sm"
        fw={htmlFor ? 500 : 600}
        component={htmlFor ? 'label' : undefined}
        {...(htmlFor ? { htmlFor } : {})}
      >
        {title}
      </Text>
      <InfoButton topic={topic}>{children}</InfoButton>
    </Group>
  );
}
