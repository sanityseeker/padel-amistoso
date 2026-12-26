import { useState } from 'react';
import { Badge, Button, Checkbox, Group, Stack, Text } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import { FormActions, Notice } from '../../ui';
import {
  formatValue,
  SCORING_KEYS,
  settingLabel,
  type Change,
  type SetupValues,
} from './situations';

// The review step: nothing changes until "Use these values", and then only the ticked settings.
export function SuggestedChanges({
  changes,
  reset,
  savedScores,
  onBack,
  onApply,
}: {
  changes: Change[];
  /** "Back to usual values": the organizer asked for every default, so every row starts ticked. */
  reset: boolean;
  /** The settings of a running event: saved scores are not counted again. */
  savedScores: boolean;
  onBack: () => void;
  onApply: (values: SetupValues) => void;
}) {
  useLocale();
  const [ticked, setTicked] = useState(
    () => new Set(changes.filter((c) => reset || !c.changedByUser).map((c) => c.key)),
  );
  const chosen = changes.filter((c) => ticked.has(c.key));
  if (!changes.length)
    return (
      <Stack gap="md">
        <Text size="sm">{tx('These values are already set.')}</Text>
        <FormActions onCancel={onBack} cancelLabel={tx('Back')} />
      </Stack>
    );
  return (
    <Stack gap="md">
      {changes.map((change) => (
        <Checkbox
          key={change.key}
          data-testid={`change-${change.key}`}
          checked={ticked.has(change.key)}
          onChange={(e) => {
            const next = new Set(ticked);
            if (e.currentTarget.checked) next.add(change.key);
            else next.delete(change.key);
            setTicked(next);
          }}
          label={
            <Group gap="xs" component="span">
              <Text span size="sm" fw={600}>
                {settingLabel(change.key)}
              </Text>
              {change.changedByUser && (
                <Badge variant="light" color="yellow" size="sm">
                  {tx('You changed this')}
                </Badge>
              )}
            </Group>
          }
          description={tx('Now: {a}. New: {b}.', {
            a: formatValue(change.current),
            b: formatValue(change.suggested),
          })}
        />
      ))}
      {savedScores && chosen.some((c) => SCORING_KEYS.has(c.key)) && (
        <Notice tone="info">{tx('Saved scores do not change.')}</Notice>
      )}
      <FormActions onCancel={onBack} cancelLabel={tx('Back')} sticky>
        <Button
          type="button"
          disabled={!chosen.length}
          onClick={() =>
            onApply(Object.fromEntries(chosen.map((c) => [c.key, c.suggested])) as SetupValues)
          }
        >
          {tx('Use these values')}
        </Button>
      </FormActions>
    </Stack>
  );
}
