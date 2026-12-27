import { useMemo } from 'react';
import { Group, Paper, Radio, SimpleGrid, Stack, Text } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import { api } from '../../api';
import { ErrorState, Loading } from '../../components';
import { t as tx, useLocale } from '../../i18n';
import type { LobbyDetail } from '../../types';
import { PageHeader, TopBarAction } from '../../ui';
import { useLayoutMode } from '../../shell/layout';
import { useDemoAccount } from '../../useDemoAccount';
import { InfoSectionButton } from '../info/EloInfo';
import { CreateLobby } from '../lobbies/CreateLobby';
import classes from './Create.module.css';
import { TournamentForm, type RepeatSettings } from './TournamentForm';
import type { FormatChoice } from './rules';

const FORMATS: { value: FormatChoice; label: string; hint: string }[] = [
  {
    value: 'group_playoff',
    label: 'Group + Play-off',
    hint: 'Round-robin groups, then a knockout bracket for the best.',
  },
  {
    value: 'mexicano',
    label: 'Mexicano + Play-offs',
    hint: 'New pairings every round from the standings, then optional play-offs.',
  },
  {
    value: 'league',
    label: 'Dynamic League',
    hint: 'One round per week or so, with full matches in sets. The standings decide the opponents.',
  },
  { value: 'playoff', label: 'Play-offs', hint: 'A knockout bracket from the first match.' },
  {
    value: 'pozo',
    label: 'Pozo (ladder)',
    hint: 'Short matches on a ladder of courts. Winners move up, losers move down.',
  },
  { value: 'lobby', label: 'Lobby', hint: 'A sign-up page; convert it into a tournament later.' },
];

// New tournament, new lobby, and (with ?from=<lobby>) convert a lobby or (with ?repeat=<tournament>)
// play an earlier tournament again. The format is a row of
// selectable tiles; the form under it adapts to the choice.
export function NewTournamentPage() {
  useLocale();
  const { mode } = useLayoutMode();
  const demo = useDemoAccount();
  const [params, setParams] = useSearchParams();
  const requested = params.get('type');
  const from = params.get('from');
  const repeat = from || demo ? null : params.get('repeat');
  const kind = FORMATS.some((f) => f.value === requested && !(demo && f.value === 'lobby'))
    ? (requested as FormatChoice)
    : 'group_playoff';
  const lobby = useQuery({
    queryKey: ['admin', 'lobby', from, 'detail'],
    queryFn: () => api<LobbyDetail>(`/registrations/${from}`),
    enabled: !!from,
  });
  // Read once: the form takes it as its initial state.
  const settings = useQuery({
    queryKey: ['admin', 'repeat-settings', repeat],
    queryFn: () => api<RepeatSettings>(`/tournaments/${repeat}/repeat-settings`),
    enabled: !!repeat,
    staleTime: Infinity,
    gcTime: 0,
  });
  // A demo sandbox cannot run sign-up lobbies (the server refuses them), so the tile is not offered.
  // A lobby cannot become a lobby, and the server cannot convert one into a Pozo yet.
  const offered = (value: FormatChoice) =>
    !(value === 'lobby' && (from || demo)) && !(value === 'pozo' && from);
  const formats = FORMATS.filter((f) => offered(f.value));
  const current = offered(kind) ? kind : 'group_playoff';
  const infoLabel = tx('About this format');
  const infoButton = useMemo(
    () => (
      <InfoSectionButton
        id="info-formats"
        label={infoLabel}
        size={mode === 'phone' ? 'touch' : undefined}
      />
    ),
    [infoLabel, mode],
  );
  return (
    <>
      <TopBarAction>{mode === 'phone' ? infoButton : null}</TopBarAction>
      <Stack gap="lg">
        <PageHeader
          compactActions
          actions={mode === 'phone' ? undefined : infoButton}
          title={from ? tx('Convert to tournament') : tx('New Tournament')}
          keepDescription
          description={
            from && lobby.data
              ? tx('Players come from «{name}».', { name: lobby.data.name })
              : // A lobby tile takes nothing over from the tournament.
                repeat && settings.data && current !== 'lobby'
                ? tx('Settings come from «{name}». Players are not copied.', {
                    name: settings.data.name,
                  })
                : undefined
          }
        />
        <Radio.Group
          value={current}
          onChange={(v) => {
            const next = new URLSearchParams(params);
            next.set('type', v);
            setParams(next, { replace: true });
          }}
          aria-label={tx('Format')}
        >
          {/* Six tiles in one row are too narrow to read. */}
          <SimpleGrid
            cols={{ base: 1, xs: 2, lg: formats.length > 5 ? 3 : formats.length }}
            spacing="sm"
          >
            {formats.map((f) => (
              <Radio.Card
                key={f.value}
                value={f.value}
                radius="lg"
                className={classes.tile}
                aria-label={tx(f.label)}
                p={0}
              >
                <Paper className={classes.tile} p="md" withBorder={false}>
                  <Group wrap="nowrap" align="flex-start" gap="sm">
                    <Radio.Indicator />
                    <Stack gap={4}>
                      <Text fw={700}>{tx(f.label)}</Text>
                      <Text size="xs" c="dimmed">
                        {tx(f.hint)}
                      </Text>
                    </Stack>
                  </Group>
                </Paper>
              </Radio.Card>
            ))}
          </SimpleGrid>
        </Radio.Group>
        {current === 'lobby' ? (
          <CreateLobby />
        ) : (from && lobby.isPending) || (repeat && settings.isPending) ? (
          <Loading />
        ) : repeat && settings.error ? (
          <ErrorState error={settings.error} retry={() => void settings.refetch()} />
        ) : (
          <TournamentForm
            key={`${current}-${from ?? ''}-${repeat ?? ''}`}
            kind={current === 'league' ? 'mexicano' : current}
            league={current === 'league'}
            lobby={from && lobby.data ? lobby.data : undefined}
            repeat={repeat && settings.data ? { id: repeat, settings: settings.data } : undefined}
          />
        )}
      </Stack>
    </>
  );
}
