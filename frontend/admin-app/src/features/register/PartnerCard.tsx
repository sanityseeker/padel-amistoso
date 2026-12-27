import { useState } from 'react';
import {
  Autocomplete,
  Button,
  CopyButton,
  Group,
  Paper,
  Stack,
  Text,
  type AutocompleteProps,
} from '@mantine/core';
import { IconCheck, IconCopy } from '@tabler/icons-react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { t as tx, useLocale } from '../../i18n';
import { ConfirmAction, InfoHeading, Notice, StatusBadge, type StatusTone } from '../../ui';
import {
  call,
  lobbyPath,
  partnerNames,
  type Entry,
  type PartnerState,
  type PublicLobby,
} from './model';

/** A typed partner name; the listed names are suggestions, any other name is kept as typed. */
export function PartnerInput({
  names,
  ...props
}: Omit<AutocompleteProps, 'data'> & { names: string[] }) {
  // Mantine refuses duplicate options.
  return <Autocomplete maxLength={128} limit={8} data={[...new Set(names)]} {...props} />;
}

const partnerKey = (rid: string, playerId: string) => ['public', 'partner', rid, playerId];

/** The player's own choice and the requests for them, followed while the sign-up is open. */
export function usePartnerState(rid: string, lobby: PublicLobby, entry: Entry) {
  return useQuery({
    queryKey: partnerKey(rid, entry.player_id),
    queryFn: () =>
      call<PartnerState>(`${lobbyPath(rid)}/player-partner/status`, { token: entry.token }, 'POST'),
    enabled: !!lobby.partner_signup && !!entry.token,
    initialData: entry.partner ?? undefined,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    refetchInterval: () => (lobby.open && !document.hidden ? 60_000 : false),
    retry: false,
  });
}

const TONES: Record<NonNullable<PartnerState['partner']>['status'], StatusTone> = {
  pending: 'neutral',
  confirmed: 'success',
  declined: 'warning',
  left: 'warning',
};

function choiceLabel(choice: NonNullable<PartnerState['partner']>) {
  if (choice.status === 'confirmed') return tx('Confirmed');
  if (choice.status === 'declined') return tx('Did not confirm');
  if (choice.status === 'left') return tx('Is not your partner any more');
  return choice.registered ? tx('Waiting for confirmation') : tx('Not signed up yet');
}

export function PartnerCard({
  rid,
  lobby,
  entry,
  state,
}: {
  rid: string;
  lobby: PublicLobby;
  entry: Entry;
  state: PartnerState;
}) {
  useLocale();
  const client = useQueryClient();
  const [typed, setTyped] = useState('');
  const [changing, setChanging] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const choice = state.partner;
  const paired = choice?.status === 'confirmed';
  const canChange = lobby.open && !lobby.archived;
  const picking = canChange && !paired && (!choice || choice.status !== 'pending' || changing);
  // The choice carries no id, so match by name: every player of that name has a partner. An own row
  // that is paired too means that this choice is older than the list (they have just confirmed).
  const players = lobby.registrants ?? [];
  const namesakes = players.filter(
    (p) => p.player_id !== entry.player_id && p.player_name === choice?.name,
  );
  const taken =
    choice?.status === 'pending' &&
    choice.registered &&
    !players.some((p) => p.player_id === entry.player_id && p.paired) &&
    namesakes.length > 0 &&
    namesakes.every((p) => p.paired);

  const act = async (action: string, method: string, body: Record<string, unknown> = {}) => {
    setBusy(true);
    setError('');
    const queryKey = partnerKey(rid, entry.player_id);
    try {
      const next = await call<PartnerState>(
        `${lobbyPath(rid)}/player-partner${action}`,
        { token: entry.token, ...body },
        method,
      );
      // A poll that started before this action must not overwrite its answer.
      await client.cancelQueries({ queryKey });
      client.setQueryData(queryKey, next);
      // Who has a partner may have changed: the suggestions follow.
      void client.invalidateQueries({ queryKey: ['public', 'registration', rid] });
      setTyped('');
      setChanging(false);
      setRemoving(false);
    } catch (e) {
      setError(tx((e as Error).message) || tx('Something went wrong. Please try again.'));
      setRemoving(false);
      void client.invalidateQueries({ queryKey });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Paper p="md" data-testid="partner-card">
      <Stack gap="sm">
        <InfoHeading title={tx('Partner')}>
          {tx(
            'You can play without a partner. A pair counts only when both players agree. Each player pays their own fee.',
          )}
        </InfoHeading>
        {state.requests.map((request) => (
          <Group
            key={request.player_id}
            justify="space-between"
            gap="xs"
            data-testid="partner-request"
          >
            <Text size="sm" fw={600}>
              {tx('{name} wants to play with you', { name: request.player_name })}
            </Text>
            {canChange && (
              <Group gap="xs">
                {!paired && (
                  <Button
                    loading={busy}
                    onClick={() =>
                      void act('/answer', 'POST', { player_id: request.player_id, accept: true })
                    }
                  >
                    {tx('Confirm')}
                  </Button>
                )}
                <Button
                  variant="default"
                  disabled={busy}
                  onClick={() =>
                    void act('/answer', 'POST', { player_id: request.player_id, accept: false })
                  }
                >
                  {tx('Decline')}
                </Button>
              </Group>
            )}
          </Group>
        ))}
        {choice && (
          <Group gap="xs" data-testid="partner-choice">
            <Text fw={700}>{choice.name}</Text>
            <StatusBadge tone={taken ? 'warning' : TONES[choice.status]}>
              {taken ? tx('Has a partner') : choiceLabel(choice)}
            </StatusBadge>
          </Group>
        )}
        {choice?.status === 'pending' && !choice.registered && canChange && (
          <>
            {lobby.full ? (
              <Text size="sm" c="dimmed">
                {tx('The sign-up is full. Ask the organizer.')}
              </Text>
            ) : (
              // Without the entry token: this link goes to another person.
              <CopyButton value={`${window.location.origin}/register/${encodeURIComponent(rid)}`}>
                {({ copied, copy }) => (
                  <Button
                    variant="light"
                    w="fit-content"
                    onClick={copy}
                    leftSection={copied ? <IconCheck size={16} /> : <IconCopy size={16} />}
                  >
                    {copied ? tx('Copied') : tx('Copy sign-up link')}
                  </Button>
                )}
              </CopyButton>
            )}
          </>
        )}
        {picking && (
          <Group
            gap="xs"
            align="flex-end"
            component="form"
            onSubmit={(e: React.FormEvent) => {
              e.preventDefault();
              if (typed.trim()) void act('', 'PUT', { partner_name: typed.trim() });
            }}
          >
            <PartnerInput
              flex={1}
              miw={180}
              label={tx("Partner's name")}
              value={typed}
              onChange={setTyped}
              names={partnerNames(lobby, entry.player_id)}
            />
            <Button type="submit" loading={busy} disabled={!typed.trim()}>
              {tx('Save partner')}
            </Button>
          </Group>
        )}
        {canChange && choice?.status === 'pending' && !changing && (
          <Group gap="xs">
            <Button variant="default" onClick={() => setChanging(true)}>
              {tx('Change partner')}
            </Button>
            {/* No confirm step: nobody has agreed yet, and the name can be typed again. */}
            <Button
              variant="subtle"
              color="red"
              loading={busy}
              onClick={() => void act('/remove', 'POST')}
            >
              {tx('Remove partner')}
            </Button>
          </Group>
        )}
        {canChange && paired && (
          <Button variant="subtle" color="red" w="fit-content" onClick={() => setRemoving(true)}>
            {tx('Remove partner')}
          </Button>
        )}
        <ConfirmAction
          opened={removing}
          title={tx('Remove partner')}
          description={tx('You and {name} stay signed up.', { name: choice?.name ?? '' })}
          confirmLabel={tx('Remove partner')}
          color="red"
          loading={busy}
          onConfirm={() => void act('/remove', 'POST')}
          onClose={() => setRemoving(false)}
        />
        {error && (
          <Notice tone="danger" role="alert">
            {error}
          </Notice>
        )}
      </Stack>
    </Paper>
  );
}
