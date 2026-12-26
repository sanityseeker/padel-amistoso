import { createContext, lazy, Suspense, useContext, useEffect, useRef, useState } from 'react';
import { Button, Group, Text } from '@mantine/core';
import { useId } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { IconWand } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import type { MexicanoOptions } from './MexicanoOptions';
import type { SetupContext, SetupValues } from './situations';

const SetupSheet = lazy(() => import('./SetupSheet'));

/** A dialog that holds this button stops closing on Esc while the sheet is open, so that Esc closes
 *  the sheet only. Mantine's dialogs all listen on the window. */
export const DialogEscapeLock = createContext<(locked: boolean) => void>(() => {});

export function FindSetup({
  value,
  onChange,
  context,
  fixedTeams,
  savedScores = false,
}: {
  value: MexicanoOptions;
  onChange: (next: MexicanoOptions) => void;
  context: SetupContext;
  fixedTeams: boolean;
  savedScores?: boolean;
}) {
  useLocale();
  const [opened, setOpened] = useState(false);
  const [mounted, setMounted] = useState(false);
  // The settings drawer traps the focus, so a button in the toast is out of the keyboard's reach
  // there: the drawer gets its Undo beside the opening button.
  const [undo, setUndo] = useState<SetupValues | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const toastId = useId();
  // Undo runs later: it must write into the form as it is then.
  const latest = useRef({ value, onChange, context });
  latest.current = { value, onChange, context };

  const lockEscape = useContext(DialogEscapeLock);
  useEffect(() => {
    lockEscape(opened);
    return () => lockEscape(false);
  }, [opened, lockEscape]);
  // Undo has nothing to write into once the form is gone.
  useEffect(
    () => () => {
      notifications.hide(toastId);
    },
    [toastId],
  );

  const close = () => {
    setOpened(false);
    // The dialog mounts lazily, already open, so Mantine has no trigger to return the focus to.
    window.setTimeout(() => button.current?.focus());
  };

  // The options first: the drawer keeps the rounds in the same state object.
  const write = ({ rounds, points, ...options }: SetupValues) => {
    const current = latest.current;
    current.onChange({ ...current.value, ...options });
    if (rounds !== undefined) current.context.onRounds?.(rounds);
    if (points !== undefined) current.context.onPoints?.(points);
  };

  const apply = (values: SetupValues) => {
    const current = { ...value, rounds: context.rounds, points: context.points };
    const before = Object.fromEntries(
      Object.keys(values).map((key) => [key, current[key as keyof typeof current]]),
    ) as SetupValues;
    write(values);
    close();
    notifications.hide(toastId);
    if (savedScores) setUndo(before);
    notifications.show({
      id: toastId,
      color: 'green',
      autoClose: 8000,
      message: savedScores ? (
        tx('Values changed')
      ) : (
        <Group justify="space-between" wrap="nowrap" gap="md">
          <Text size="sm">{tx('Values changed')}</Text>
          <Button
            type="button"
            size="compact-md"
            variant="default"
            onClick={() => {
              notifications.hide(toastId);
              write(before);
            }}
          >
            {tx('Undo')}
          </Button>
        </Group>
      ),
    });
  };

  return (
    <Group>
      <Button
        ref={button}
        type="button"
        variant="light"
        leftSection={<IconWand size={16} aria-hidden />}
        aria-haspopup="dialog"
        onClick={() => {
          setMounted(true);
          setOpened(true);
        }}
      >
        {tx('Find your setup')}
      </Button>
      {undo && (
        <Button
          type="button"
          variant="default"
          onClick={() => {
            notifications.hide(toastId);
            write(undo);
            setUndo(null);
            button.current?.focus();
          }}
        >
          {tx('Undo')}
        </Button>
      )}
      {mounted && (
        <Suspense fallback={null}>
          <SetupSheet
            opened={opened}
            onClose={close}
            onApply={apply}
            value={value}
            context={context}
            fixedTeams={fixedTeams}
            savedScores={savedScores}
          />
        </Suspense>
      )}
    </Group>
  );
}
