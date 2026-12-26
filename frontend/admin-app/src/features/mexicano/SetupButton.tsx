import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  Suspense,
  type ReactNode,
} from 'react';
import { Button, Group, Text } from '@mantine/core';
import { useId } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { IconWand } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';

/** A dialog that holds this button stops closing on Esc while the sheet is open, so that Esc closes
 *  the sheet only. Mantine's dialogs all listen on the window. */
export const DialogEscapeLock = createContext<(locked: boolean) => void>(() => {});

// "Find your setup": the button, the sheet it opens, and Undo. The caller owns the form and the
// sheet; values reach the form only through `write`.
export function SetupButton<V extends object>({
  read,
  write,
  savedScores = false,
  sheet,
}: {
  /** The form's values now. */
  read: () => V;
  write: (values: Partial<V>) => void;
  /** Opened from the settings of a running event. */
  savedScores?: boolean;
  sheet: (props: {
    opened: boolean;
    onClose: () => void;
    onApply: (values: Partial<V>) => void;
  }) => ReactNode;
}) {
  useLocale();
  const [opened, setOpened] = useState(false);
  const [mounted, setMounted] = useState(false);
  // The settings drawer traps the focus, so a button in the toast is out of the keyboard's reach
  // there: the drawer gets its Undo beside the opening button.
  const [undo, setUndo] = useState<Partial<V> | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const toastId = useId();
  // Undo runs later: it must write into the form as it is then.
  const latest = useRef({ read, write });
  latest.current = { read, write };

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

  const apply = (values: Partial<V>) => {
    const current = latest.current.read();
    const before = Object.fromEntries(
      Object.keys(values).map((key) => [key, current[key as keyof V]]),
    ) as Partial<V>;
    latest.current.write(values);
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
              latest.current.write(before);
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
            latest.current.write(undo);
            setUndo(null);
            button.current?.focus();
          }}
        >
          {tx('Undo')}
        </Button>
      )}
      {mounted && (
        <Suspense fallback={null}>{sheet({ opened, onClose: close, onApply: apply })}</Suspense>
      )}
    </Group>
  );
}
