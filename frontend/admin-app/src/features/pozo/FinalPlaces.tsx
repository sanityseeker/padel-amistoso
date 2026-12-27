// The result of a finished Pozo: the play-off places first, then the ladder table.
import { Box, Group, Paper, SimpleGrid, Stack, Text, VisuallyHidden } from '@mantine/core';
import { IconTrophy } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import classes from './Ladder.module.css';
import type { PozoStatus } from './model';

export function FinalPlaces({
  status,
  highlightId,
  tv = false,
}: {
  status: PozoStatus;
  /** The signed-in entry's line is marked. */
  highlightId?: string;
  /** The spectator screen: larger type, two columns when there is room. */
  tv?: boolean;
}) {
  useLocale();
  const lines = status.final_places ?? [];
  if (!lines.length) return null;
  return (
    <Paper p="md" data-testid="final-places">
      <Stack gap="xs">
        <Text variant="eyebrow" component="h2" m={0}>
          {tx('Final places')}
        </Text>
        <SimpleGrid
          component="ol"
          cols={{
            base: 1,
            sm: tv || lines.length > 6 ? 2 : 1,
            lg: tv ? 3 : lines.length > 6 ? 3 : 1,
          }}
          spacing="lg"
          verticalSpacing={4}
          m={0}
          p={0}
        >
          {lines.map((line) => {
            const mine = !!highlightId && line.player_ids.includes(highlightId);
            const first = line.place === 1;
            return (
              <Box
                component="li"
                key={line.player_ids.join('+')}
                data-testid="final-place"
                data-self={mine ? '' : undefined}
                bg={mine ? 'var(--mantine-primary-color-light)' : undefined}
                style={{ listStyle: 'none' }}
              >
                <Group gap="sm" wrap="nowrap" align="center">
                  <Text
                    fw={700}
                    w="2ch"
                    ta="right"
                    fz={tv ? 'var(--fs-tv-md)' : undefined}
                    data-testid="final-place-number"
                  >
                    {line.place}
                  </Text>
                  <Text
                    fw={first ? 700 : 400}
                    fz={tv ? 'var(--fs-tv-md)' : undefined}
                    className={classes.card}
                    miw={0}
                  >
                    {line.names.join(' & ')}
                  </Text>
                  {first && (
                    <>
                      <IconTrophy size={18} aria-hidden style={{ flexShrink: 0 }} />
                      <VisuallyHidden>{tx('Champion')}</VisuallyHidden>
                    </>
                  )}
                </Group>
              </Box>
            );
          })}
        </SimpleGrid>
      </Stack>
    </Paper>
  );
}
