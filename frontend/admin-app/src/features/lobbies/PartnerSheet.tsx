import { useState } from 'react';
import { Button, Select, Stack, Text } from '@mantine/core';
import { write } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import type { Registrant } from '../../types';
import { FormActions, MutationError, ResponsiveSheet } from '../../ui';
import { useAdminMutation } from '../../useAdminMutation';

/** Pair a registrant (`partnerId`), or end their pair or choice (`null`). */
export function usePartnerMutation(lobbyId: string, onSuccess?: () => void) {
  return useAdminMutation({
    request: ({ playerId, partnerId }: { playerId: string; partnerId: string | null }) =>
      write(
        `/registrations/${lobbyId}/registrant/${playerId}/partner`,
        { partner_id: partnerId },
        'PUT',
      ),
    invalidate: [['admin', 'lobby', lobbyId]],
    onSuccess,
  });
}

// The organizer makes a pair; the two players are not asked.
export function PartnerSheet({
  lobbyId,
  player,
  registrants,
  onClose,
}: {
  lobbyId: string;
  player: Registrant;
  registrants: Registrant[];
  onClose: () => void;
}) {
  useLocale();
  const [partnerId, setPartnerId] = useState<string | null>(null);
  const save = usePartnerMutation(lobbyId, onClose);
  const chosen = registrants.find((r) => r.player_id === partnerId);
  // The pairs this choice breaks up: the player's own and the chosen player's.
  const ends = [player, chosen]
    .flatMap((r) => (r?.partner?.status === 'confirmed' ? [r.partner] : []))
    .filter((p) => p.player_id !== player.player_id && p.player_id !== partnerId);
  return (
    <ResponsiveSheet opened onClose={onClose} title={`${tx('Set partner')}: ${player.player_name}`}>
      <Stack gap="sm">
        <MutationError error={save.error} />
        <Select
          label={tx('Partner')}
          searchable
          data={registrants
            .filter((r) => r.player_id !== player.player_id)
            .map((r) => ({
              value: r.player_id,
              label:
                r.partner?.status === 'confirmed'
                  ? `${r.player_name} · ${tx('has a partner')}`
                  : r.player_name,
            }))}
          value={partnerId}
          onChange={setPartnerId}
        />
        {ends.map((p) => (
          <Text key={p.player_id} size="sm">
            {tx('This ends the pair with {name}.', { name: p.name })}
          </Text>
        ))}
        <FormActions onCancel={onClose}>
          <Button
            loading={save.isPending}
            disabled={!partnerId}
            onClick={() => save.mutate({ playerId: player.player_id, partnerId })}
          >
            {tx('Save partner')}
          </Button>
        </FormActions>
      </Stack>
    </ResponsiveSheet>
  );
}
