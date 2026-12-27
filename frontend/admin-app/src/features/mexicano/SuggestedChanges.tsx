import { useState, type ReactNode } from 'react';
import { Badge, Button, Checkbox, Group, Stack, Text } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import { FormActions } from '../../ui';

/** One setting that would get another value, with texts ready to show. */
export interface ChangeRow {
  key: string;
  label: string;
  now: string;
  next: string;
  /** The organizer moved this away from the default. */
  changedByUser: boolean;
}

// The review step: nothing changes until "Use these values", and then only the ticked settings.
export function SuggestedChanges({
  rows,
  reset,
  note,
  onBack,
  onApply,
}: {
  rows: ChangeRow[];
  /** "Back to usual values": the organizer asked for every default, so every row starts ticked. */
  reset: boolean;
  /** Shown under the rows; gets the ticked keys. */
  note?: (ticked: Set<string>) => ReactNode;
  onBack: () => void;
  onApply: (keys: string[]) => void;
}) {
  useLocale();
  const [ticked, setTicked] = useState(
    () => new Set(rows.filter((row) => reset || !row.changedByUser).map((row) => row.key)),
  );
  const chosen = rows.filter((row) => ticked.has(row.key));
  if (!rows.length)
    return (
      <Stack gap="md">
        <Text size="sm">{tx('These values are already set.')}</Text>
        <FormActions onCancel={onBack} cancelLabel={tx('Back')} />
      </Stack>
    );
  return (
    <Stack gap="md">
      {rows.map((row) => (
        <Checkbox
          key={row.key}
          data-testid={`change-${row.key}`}
          checked={ticked.has(row.key)}
          onChange={(e) => {
            const next = new Set(ticked);
            if (e.currentTarget.checked) next.add(row.key);
            else next.delete(row.key);
            setTicked(next);
          }}
          label={
            <Group gap="xs" component="span">
              <Text span size="sm" fw={600}>
                {row.label}
              </Text>
              {row.changedByUser && (
                <Badge variant="light" color="yellow" size="sm">
                  {tx('You changed this')}
                </Badge>
              )}
            </Group>
          }
          description={tx('Now: {a}. New: {b}.', { a: row.now, b: row.next })}
        />
      ))}
      {note?.(new Set(chosen.map((row) => row.key)))}
      <FormActions onCancel={onBack} cancelLabel={tx('Back')} sticky>
        <Button
          type="button"
          disabled={!chosen.length}
          onClick={() => onApply(chosen.map((row) => row.key))}
        >
          {tx('Use these values')}
        </Button>
      </FormActions>
    </Stack>
  );
}
