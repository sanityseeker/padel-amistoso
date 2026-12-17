import { useState, type ReactNode } from 'react';
import { ActionIcon, Group, Popover, Text } from '@mantine/core';
import { IconInfoCircle } from '@tabler/icons-react';
import { t as tx, useLocale } from '../i18n';

// A small heading with an info button. Keep the screen to short labels and put the longer explanation
// here: it opens on click, so it works by touch and keyboard too.
export function InfoHeading({ title, children }: { title: string; children: ReactNode }) {
  useLocale();
  const [opened, setOpened] = useState(false);
  return (
    <Group gap={4} wrap="nowrap">
      <Text size="sm" fw={600}>
        {title}
      </Text>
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
            aria-label={tx('More about: {topic}', { topic: title })}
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
    </Group>
  );
}
