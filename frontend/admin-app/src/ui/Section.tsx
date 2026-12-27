import { createContext, useContext, type ReactNode } from 'react';
import { Group, Paper, Stack, Text, Title } from '@mantine/core';
import { InfoButton } from './InfoHeading';

/** Settings drawers can hide the help of every Section (the "Show help" switch). */
export const SectionHelp = createContext(true);

// A titled block inside a drawer or a page: heading, one line of help, the controls. `info` is a
// longer explanation behind an info button beside the heading.
export function Section({
  title,
  description,
  info,
  actions,
  children,
}: {
  title: string;
  description?: ReactNode;
  info?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const help = useContext(SectionHelp);
  return (
    <Paper p="md" variant="row">
      <Stack gap="sm">
        <Group justify="space-between" align="flex-start" wrap="nowrap">
          <Stack gap={2} miw={0}>
            <Group gap={4} wrap="nowrap">
              <Title order={3}>{title}</Title>
              {info && help && <InfoButton topic={title}>{info}</InfoButton>}
            </Group>
            {description && help && (
              <Text size="sm" c="dimmed">
                {description}
              </Text>
            )}
          </Stack>
          {actions}
        </Group>
        {children}
      </Stack>
    </Paper>
  );
}
