import {
  ActionIcon,
  Group,
  NativeSelect,
  NumberInput,
  Stack,
  Text,
  TextInput,
} from '@mantine/core';
import { IconPlus, IconX } from '@tabler/icons-react';
import type { ReactNode } from 'react';
import { t as tx, useLocale } from '../../i18n';
import { InfoHeading } from '../../ui';

export interface External {
  /** Sent as `placeholder_id`, so teams and the seeding can name the participant. */
  id: string;
  name: string;
  score: number;
  side: 'oro' | 'plata';
}
export const emptyExternal = (): External => ({ id: '', name: '', score: 0, side: 'oro' });
export const externalBody = (e: External) => ({
  name: e.name.trim(),
  score: e.score,
  placeholder_id: e.id,
});

const fold = (name: string) => name.trim().toLowerCase();
/** Why the name of `entry` cannot be used (it is empty or already taken), if so. */
export function externalNameError(
  entry: External,
  others: External[],
  taken: string[],
): string | null {
  const name = fold(entry.name);
  if (!name) return tx('Enter a name');
  const used = [...taken, ...others.filter((e) => e.id !== entry.id).map((e) => e.name)];
  return used.some((n) => fold(n) === name) ? tx('This name is already taken') : null;
}

let seq = 0;

// People who join the play-offs without playing the earlier rounds. Every row stays editable; the last
// row (`draft`) is the one being added, and the parent keeps it so it can tell when a name was typed
// but not added.
export function ExternalsEditor({
  value,
  onChange,
  draft,
  onDraft,
  taken,
  help,
  scoreLabel,
  sides = false,
}: {
  value: External[];
  onChange: (next: External[]) => void;
  draft: External;
  onDraft: (next: External) => void;
  /** Names of the players who are already in the tournament. */
  taken: string[];
  help: ReactNode;
  scoreLabel: string;
  /** Gold / Silver split: each participant joins one of the brackets. */
  sides?: boolean;
}) {
  useLocale();
  const draftError = draft.name.trim() ? externalNameError(draft, value, taken) : null;
  const add = () => {
    if (!draft.name.trim() || draftError) return;
    onChange([...value, { ...draft, name: draft.name.trim(), id: `ext_${Date.now()}_${++seq}` }]);
    onDraft({ ...emptyExternal(), side: draft.side });
  };
  const row = (
    e: External,
    set: (next: External) => void,
    labels: { name: string; score: string; side: string },
    error: string | null,
    action: ReactNode,
    onEnter?: () => void,
  ) => (
    <Group key={e.id || 'draft'} gap="xs" align="flex-start" wrap="nowrap">
      <TextInput
        flex={1}
        miw={0}
        maxLength={255}
        aria-label={labels.name}
        placeholder={tx('Name')}
        value={e.name}
        error={error}
        onChange={(ev) => set({ ...e, name: ev.currentTarget.value })}
        onKeyDown={(ev) => {
          if (ev.key !== 'Enter' || !onEnter) return;
          ev.preventDefault();
          onEnter();
        }}
      />
      <NumberInput
        w={84}
        flex="none"
        aria-label={labels.score}
        min={0}
        max={1_000_000}
        allowDecimal={false}
        value={e.score}
        onChange={(v) => set({ ...e, score: Number(v) || 0 })}
      />
      {sides && (
        <NativeSelect
          flex="none"
          aria-label={labels.side}
          value={e.side}
          onChange={(ev) => set({ ...e, side: ev.currentTarget.value as External['side'] })}
          data={[
            { value: 'oro', label: tx('Gold') },
            { value: 'plata', label: tx('Silver') },
          ]}
        />
      )}
      {action}
    </Group>
  );
  return (
    <Stack gap="xs" data-testid="externals">
      <InfoHeading title={tx('External participants')}>{help}</InfoHeading>
      <Group justify="space-between" wrap="nowrap" aria-hidden>
        <Text size="xs" c="dimmed">
          {tx('Name')}
        </Text>
        <Text size="xs" c="dimmed">
          {scoreLabel}
        </Text>
      </Group>
      {value.map((e, i) =>
        row(
          e,
          (next) => onChange(value.map((x) => (x.id === e.id ? next : x))),
          {
            name: `${tx('External participant name')} ${i + 1}`,
            score: `${scoreLabel}: ${e.name}`,
            side: `${tx('Bracket')}: ${e.name}`,
          },
          externalNameError(e, value, taken),
          <ActionIcon
            size={36}
            color="red"
            aria-label={tx('Remove {name}', { name: e.name })}
            onClick={() => onChange(value.filter((x) => x.id !== e.id))}
          >
            <IconX size={16} />
          </ActionIcon>,
        ),
      )}
      {row(
        draft,
        onDraft,
        { name: tx('External participant name'), score: tx('Seed score'), side: tx('Bracket') },
        draftError,
        <ActionIcon
          size={36}
          variant="light"
          color="court"
          aria-label={tx('Add participant')}
          disabled={!draft.name.trim() || !!draftError}
          onClick={add}
        >
          <IconPlus size={16} />
        </ActionIcon>,
        add,
      )}
    </Stack>
  );
}
