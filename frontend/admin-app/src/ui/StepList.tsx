import type { ReactNode } from 'react';
import { Box, Button, Group, Paper, Stack, Text, Title, VisuallyHidden } from '@mantine/core';
import { IconCircle, IconCircleCheckFilled } from '@tabler/icons-react';
import { t as tx, useLocale } from '../i18n';

export interface Step {
  id: string;
  label: string;
  done: boolean;
  optional?: boolean;
  /** The primary action. It shows only while this is the first open step. */
  action?: ReactNode;
}

// A short checklist of what happens next: done and open steps, with one action at a time.
export function StepList({
  title,
  steps,
  onDismiss,
  children,
}: {
  title: string;
  steps: Step[];
  onDismiss?: () => void;
  /** Secondary links under the list. */
  children?: ReactNode;
}) {
  useLocale();
  const current = steps.find((s) => !s.done)?.id;
  return (
    <Paper p="md" component="section" aria-label={title} data-testid="first-steps">
      <Stack gap="sm">
        <Group justify="space-between" gap="xs">
          <Title order={2} size="h4">
            {title}
          </Title>
          {onDismiss && (
            <Button variant="subtle" color="gray" size="compact-sm" onClick={onDismiss}>
              {tx('Hide first steps')}
            </Button>
          )}
        </Group>
        <Stack component="ol" gap="sm" m={0} p={0} style={{ listStyle: 'none' }}>
          {steps.map((step) => (
            <Group component="li" key={step.id} gap="sm" wrap="nowrap" align="flex-start">
              <Text c={step.done ? 'green' : 'dimmed'} lh={0} mt={2}>
                {step.done ? (
                  <IconCircleCheckFilled size={20} aria-hidden />
                ) : (
                  <IconCircle size={20} aria-hidden />
                )}
              </Text>
              <Box miw={0}>
                <Text fw={step.id === current ? 700 : 500} c={step.done ? 'dimmed' : undefined}>
                  <VisuallyHidden>{step.done ? tx('Done') : tx('To do')}: </VisuallyHidden>
                  {step.label}
                  {step.optional && (
                    <Text span size="sm" c="dimmed" fw={400}>
                      {' '}
                      · {tx('Optional')}
                    </Text>
                  )}
                </Text>
                {step.id === current && step.action && <Box mt={6}>{step.action}</Box>}
              </Box>
            </Group>
          ))}
        </Stack>
        {children}
      </Stack>
    </Paper>
  );
}
