import { Button, Loader, Stack, Text } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, write } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import type { TournamentPrefix } from './query';
import { FormActions, InfoHeading, Notice, ResponsiveSheet } from '../../ui';
import { SeedList } from './SeedList';
import { orderBody, useSeedOrder, type PlayoffSeeding } from './seeding';

// "Edit seeding" after the play-offs started: reorder the entries until the first play-off result
// (GET / PUT /{prefix}/playoff-seeding). Saving rebuilds the bracket.
export function SeedingDialog({
  tid,
  prefix,
  editable,
  onClose,
}: {
  tid: string;
  prefix: TournamentPrefix;
  /** Live from the tournament status: a score can arrive while the dialog is open. */
  editable: boolean;
  onClose: () => void;
}) {
  useLocale();
  const client = useQueryClient();
  const seeding = useQuery({
    queryKey: ['admin', 'seeding', tid],
    queryFn: () => api<PlayoffSeeding>(`/tournaments/${tid}/${prefix}/playoff-seeding`),
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const order = useSeedOrder(seeding.data?.sides, seeding.data?.revision);
  const locked = !editable || !!seeding.data?.locked;
  const save = useMutation({
    mutationFn: () =>
      write(
        `/tournaments/${tid}/${prefix}/playoff-seeding`,
        { ...orderBody(order.sides ?? []), expected_revision: seeding.data?.revision },
        'PUT',
      ),
    onSuccess: () => {
      notifications.show({ message: tx('Seeding updated'), color: 'green' });
      onClose();
    },
    // Locked or changed by someone else: show what is current.
    onError: () => void seeding.refetch(),
    onSettled: () => void client.invalidateQueries({ queryKey: ['admin', 'tournament', tid] }),
  });
  return (
    <ResponsiveSheet opened onClose={onClose} title={tx('Edit seeding')} size="lg">
      <Stack>
        {save.error && <Notice tone="danger">{tx(save.error.message)}</Notice>}
        {locked ? (
          <Notice tone="warning">
            {tx('The seeding is locked: the play-offs already have a result or a withdrawal.')}
          </Notice>
        ) : (
          <InfoHeading title={tx('Open until the first play-off result')}>
            {prefix === 'po'
              ? tx('Saving creates new matches and assigns the courts again.')
              : tx(
                  'Saving creates new matches, assigns the courts again and notifies the players whose match changed.',
                )}
          </InfoHeading>
        )}
        {order.discarded && (
          <Notice tone="warning">
            {tx('The seeding was changed in the meantime, so your order was discarded.')}
          </Notice>
        )}
        {seeding.isPending ? (
          <Loader size="sm" />
        ) : seeding.error ? (
          <Notice tone="danger">{tx(seeding.error.message)}</Notice>
        ) : (
          order.sides?.map((side) => (
            <Stack key={side.side} gap="xs">
              {side.side !== 'main' && (
                <Text fw={600}>{side.side === 'oro' ? tx('Gold') : tx('Silver')}</Text>
              )}
              <SeedList
                side={side}
                disabled={locked || save.isPending}
                onChange={(entries) => order.set(side.side, entries)}
              />
            </Stack>
          ))
        )}
        <FormActions
          sticky
          onCancel={onClose}
          start={
            order.changed && !locked ? (
              <Button variant="subtle" onClick={order.reset}>
                {tx('Undo changes')}
              </Button>
            ) : undefined
          }
        >
          <Button
            disabled={locked || !order.changed}
            loading={save.isPending}
            onClick={() => save.mutate()}
          >
            {tx('Save')}
          </Button>
        </FormActions>
      </Stack>
    </ResponsiveSheet>
  );
}
