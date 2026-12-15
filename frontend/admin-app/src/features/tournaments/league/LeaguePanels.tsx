import { useState } from 'react';
import {
  Button,
  Group,
  Paper,
  Radio,
  SegmentedControl,
  Select,
  SimpleGrid,
  Stack,
  Text,
  TextInput,
  MultiSelect,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { IconCalendarTime, IconPlayerPause, IconRefresh } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../../i18n';
import { leagueApi } from '../../../api';
import type {
  LeagueFlag,
  LeagueResolution,
  LeagueRound,
  Match,
  TournamentStatus,
} from '../../../types';
import { FormActions, ResponsiveSheet, StatusBadge } from '../../../ui';
import { Notice } from '../../../ui/Notice';
import {
  fromLocalInput,
  leagueErrorText,
  roundStatusLabel,
  roundStatusTone,
  toLocalInput,
  windowText,
} from './model';

// The organizer's Mexicano League tools in the workspace: the round card (status, window, left-out
// players, "can't play" flags, deadline alert), and the dialogs it opens (window, close, regenerate).

function useLeagueMutation<V>(tid: string, run: (v: V) => Promise<unknown>, done?: string) {
  const client = useQueryClient();
  return useMutation<unknown, Error, V>({
    mutationFn: run,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['admin', 'tournament', tid] });
      void client.invalidateQueries({ queryKey: ['admin', 'tournaments'] });
      if (done) notifications.show({ message: tx(done), color: 'green' });
    },
  });
}

const ErrorNotice = ({ error }: { error: Error | null }) =>
  error ? <Notice tone="danger">{leagueErrorText(error.message)}</Notice> : null;

/** Unplayed matches of a round: no result and not already postponed. */
export const unplayedIn = (matches: Match[], round: number) =>
  matches.filter((m) => m.round_number === round && m.status !== 'completed' && !m.postponed);

const teams = (m: Match) => `${m.team1.join(' & ')} ${tx('vs')} ${m.team2.join(' & ')}`;

function FlagList({
  tid,
  round,
  flags,
  canClear,
}: {
  tid: string;
  round: number;
  flags: Record<string, LeagueFlag>;
  canClear: boolean;
}) {
  useLocale();
  const clear = useLeagueMutation(
    tid,
    (playerId: string) =>
      leagueApi.flag(tid, round, { player_id: playerId, available: true, note: '' }),
    'Flag cleared',
  );
  const entries = Object.entries(flags);
  if (!entries.length) return null;
  return (
    <Stack gap={4}>
      {entries.map(([pid, flag]) => (
        <Group key={pid} gap="xs" wrap="nowrap" justify="space-between">
          <Text size="sm">
            <b>{flag.name}</b>
            {flag.note && (
              <Text span c="dimmed">
                {' '}
                · {flag.note}
              </Text>
            )}
          </Text>
          {canClear && (
            <Button
              size="compact-xs"
              variant="subtle"
              color="gray"
              loading={clear.isPending && clear.variables === pid}
              onClick={() => clear.mutate(pid)}
            >
              {tx('Clear')}
            </Button>
          )}
        </Group>
      ))}
      <ErrorNotice error={clear.error} />
    </Stack>
  );
}

/** Organizer marks a player as unable to play the current or the next round. */
function FlagForm({
  tid,
  players,
  rounds,
}: {
  tid: string;
  players: { id: string; name: string }[];
  rounds: number[];
}) {
  useLocale();
  const [player, setPlayer] = useState<string | null>(null);
  const [round, setRound] = useState(String(rounds[0] ?? 1));
  const [note, setNote] = useState('');
  const flag = useLeagueMutation(
    tid,
    () => leagueApi.flag(tid, Number(round), { player_id: player!, available: false, note }),
    'Player marked as unavailable',
  );
  return (
    <Stack gap="xs">
      <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="xs">
        <Select
          aria-label={tx('Player')}
          placeholder={tx('Player')}
          searchable
          data={players.map((p) => ({ value: p.id, label: p.name }))}
          value={player}
          onChange={setPlayer}
        />
        <SegmentedControl
          aria-label={tx('Round')}
          value={round}
          onChange={setRound}
          data={rounds.map((n) => ({ value: String(n), label: tx('Round {round}', { round: n }) }))}
        />
        <TextInput
          aria-label={tx('Note (optional)')}
          placeholder={tx('Note (optional)')}
          maxLength={200}
          value={note}
          onChange={(e) => setNote(e.currentTarget.value)}
        />
      </SimpleGrid>
      <Group>
        <Button
          size="compact-md"
          variant="light"
          disabled={!player}
          loading={flag.isPending}
          onClick={() =>
            flag.mutate(undefined, {
              onSuccess: () => {
                setPlayer(null);
                setNote('');
              },
            })
          }
        >
          {tx("Mark as can't play")}
        </Button>
      </Group>
      <ErrorNotice error={flag.error} />
    </Stack>
  );
}

/** The round card above the match list. */
export function LeagueRoundPanel({
  tid,
  status,
  matches,
  round,
  onEditWindow,
  onClose,
  onRegenerate,
}: {
  tid: string;
  status: TournamentStatus;
  matches: Match[];
  /** The round the chips point at (the latest round when "All" is chosen). */
  round: LeagueRound | null;
  onEditWindow: (round: LeagueRound) => void;
  onClose: (round: LeagueRound) => void;
  onRegenerate: (round: LeagueRound) => void;
}) {
  useLocale();
  const latest = status.current_round_info ?? null;
  const flags = status.league_flags;
  const affected = status.affected_match_ids ?? [];
  const isLatest = !!round && round.round_number === latest?.round_number;
  const leftOut = round ? (status.sit_outs?.[round.round_number - 1] ?? []) : [];
  const unplayed = round ? unplayedIn(matches, round.round_number).length : 0;
  const flagRounds = flags
    ? [flags.current_round, flags.next_round].filter(
        (n) => n >= 1 && (n !== flags.current_round || latest?.status !== 'closed'),
      )
    : [];
  const window = round ? windowText(round) : null;
  return (
    <Paper p="sm" variant="row" data-testid="league-round-panel">
      <Stack gap="sm">
        {round ? (
          <Group justify="space-between" gap="xs">
            <Group gap="xs">
              <Text fw={700}>{tx('Round {round}', { round: round.round_number })}</Text>
              <StatusBadge tone={roundStatusTone(round.status)} data-testid="league-round-status">
                {roundStatusLabel(round.status)}
              </StatusBadge>
              <Text size="sm" c="dimmed" data-testid="league-round-window">
                <IconCalendarTime size={14} style={{ verticalAlign: '-2px' }} aria-hidden />{' '}
                {window ?? tx('No time window')}
              </Text>
            </Group>
            <Group gap="xs">
              {round.status !== 'closed' && (
                <Button size="compact-sm" variant="subtle" onClick={() => onEditWindow(round)}>
                  {tx('Edit window')}
                </Button>
              )}
              {isLatest && round.status !== 'closed' && (
                <Button
                  size="compact-sm"
                  variant="subtle"
                  leftSection={<IconRefresh size={14} />}
                  onClick={() => onRegenerate(round)}
                >
                  {tx('Regenerate')}
                </Button>
              )}
            </Group>
          </Group>
        ) : (
          <Text size="sm" c="dimmed">
            {tx('No round yet. Draft the first round to pair the players.')}
          </Text>
        )}
        {round?.status === 'draft' && (
          <Text size="sm" c="dimmed">
            {tx('Draft: players do not see this round until you publish it.')}
          </Text>
        )}
        {leftOut.length > 0 && (
          <Text size="sm" c="dimmed" data-testid="league-left-out">
            {tx('Left out: {names}', { names: leftOut.join(', ') })}
          </Text>
        )}
        {isLatest && status.deadline_passed && unplayed > 0 && round && (
          <Notice tone="warning" data-testid="league-deadline-passed">
            <Group justify="space-between" gap="xs">
              <span>
                {unplayed === 1
                  ? tx('The deadline has passed: 1 match not played.')
                  : tx('The deadline has passed: {n} matches not played.', { n: unplayed })}
              </span>
              <Button size="compact-sm" variant="light" onClick={() => onClose(round)}>
                {tx('Close round')}
              </Button>
            </Group>
          </Notice>
        )}
        {affected.length > 0 && latest && (
          <Notice tone="danger" data-testid="league-affected">
            <Group justify="space-between" gap="xs">
              <span>
                {affected.length === 1
                  ? tx("1 match has a player who can't play.")
                  : tx("{n} matches have a player who can't play.", { n: affected.length })}
              </span>
              <Button size="compact-sm" variant="light" onClick={() => onRegenerate(latest)}>
                {tx('Regenerate')}
              </Button>
            </Group>
          </Notice>
        )}
        {flags && (
          <Stack gap="xs" data-testid="league-flags">
            {Object.keys(flags.current).length > 0 && flags.current_round > 0 && (
              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {tx("Can't play round {n}", { n: flags.current_round })}
                </Text>
                <FlagList
                  tid={tid}
                  round={flags.current_round}
                  flags={flags.current}
                  canClear={latest?.status !== 'closed'}
                />
              </Stack>
            )}
            {Object.keys(flags.next).length > 0 && (
              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {tx("Can't play round {n}", { n: flags.next_round })}
                </Text>
                <FlagList tid={tid} round={flags.next_round} flags={flags.next} canClear />
              </Stack>
            )}
            {flagRounds.length > 0 && (
              <FlagForm tid={tid} players={status.players ?? []} rounds={flagRounds} />
            )}
          </Stack>
        )}
      </Stack>
    </Paper>
  );
}

/** Set or clear a round's time window (PATCH /mex/rounds/{n}/window). */
export function RoundWindowDialog({
  tid,
  round,
  onClose,
}: {
  tid: string;
  round: LeagueRound;
  onClose: () => void;
}) {
  useLocale();
  const [start, setStart] = useState(toLocalInput(round.window_start));
  const [deadline, setDeadline] = useState(toLocalInput(round.deadline));
  const save = useLeagueMutation(
    tid,
    () =>
      leagueApi.setWindow(tid, round.round_number, {
        window_start: fromLocalInput(start),
        deadline: fromLocalInput(deadline),
      }),
    'Round window saved',
  );
  const s = fromLocalInput(start);
  const d = fromLocalInput(deadline);
  const invalid = s != null && d != null && d <= s;
  return (
    <ResponsiveSheet
      opened
      onClose={onClose}
      title={tx('Round {round} window', { round: round.round_number })}
    >
      <Stack>
        <ErrorNotice error={save.error} />
        <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
          <TextInput
            type="datetime-local"
            label={tx('Window start')}
            value={start}
            onChange={(e) => setStart(e.currentTarget.value)}
          />
          <TextInput
            type="datetime-local"
            label={tx('Deadline')}
            value={deadline}
            error={invalid ? tx('The deadline must be after the window start') : undefined}
            onChange={(e) => setDeadline(e.currentTarget.value)}
          />
        </SimpleGrid>
        <FormActions onCancel={onClose}>
          <Button
            disabled={invalid}
            loading={save.isPending}
            onClick={() => save.mutate(undefined, { onSuccess: onClose })}
          >
            {tx('Save')}
          </Button>
        </FormActions>
      </Stack>
    </ResponsiveSheet>
  );
}

type Choice = 'postpone' | 'walkover1' | 'walkover2' | 'annul';
const resolutionOf = (c: Choice): LeagueResolution =>
  c === 'walkover1'
    ? { action: 'walkover', winner_team: 1 }
    : c === 'walkover2'
      ? { action: 'walkover', winner_team: 2 }
      : { action: c };

/** Close a published round: every unplayed match is postponed, given as a walkover or annulled. */
export function CloseRoundDialog({
  tid,
  round,
  matches,
  onClose,
}: {
  tid: string;
  round: LeagueRound;
  matches: Match[];
  onClose: () => void;
}) {
  useLocale();
  const open = unplayedIn(matches, round.round_number);
  const [choices, setChoices] = useState<Record<string, Choice>>(() =>
    Object.fromEntries(open.map((m) => [m.id, 'postpone' as Choice])),
  );
  const close = useLeagueMutation(
    tid,
    () =>
      leagueApi.close(
        tid,
        round.round_number,
        Object.fromEntries(open.map((m) => [m.id, resolutionOf(choices[m.id] ?? 'postpone')])),
      ),
    'Round closed',
  );
  return (
    <ResponsiveSheet
      opened
      onClose={onClose}
      title={tx('Close round {round}?', { round: round.round_number })}
      size="lg"
    >
      <Stack data-testid="league-close-dialog">
        <ErrorNotice error={close.error} />
        {open.length ? (
          <Text size="sm" c="dimmed">
            {tx(
              'Decide what happens to each match that was not played. A postponed match stays open and can be scored later.',
            )}
          </Text>
        ) : (
          <Text size="sm" c="dimmed">
            {tx('Every match of this round is played or postponed.')}
          </Text>
        )}
        {open.map((m) => (
          <Paper key={m.id} p="sm" variant="row" data-testid="league-close-match">
            <Stack gap="xs">
              <Text size="sm" fw={600}>
                {teams(m)}
              </Text>
              <Radio.Group
                value={choices[m.id]}
                onChange={(v) => setChoices((c) => ({ ...c, [m.id]: v as Choice }))}
                aria-label={tx('Resolution for {match}', { match: teams(m) })}
              >
                <Group gap="md">
                  <Radio value="postpone" label={tx('Postpone')} />
                  <Radio
                    value="walkover1"
                    label={tx('Walkover to {team}', { team: m.team1.join(' & ') })}
                  />
                  <Radio
                    value="walkover2"
                    label={tx('Walkover to {team}', { team: m.team2.join(' & ') })}
                  />
                  <Radio value="annul" label={tx('Annul')} />
                </Group>
              </Radio.Group>
            </Stack>
          </Paper>
        ))}
        <FormActions sticky onCancel={onClose}>
          <Button
            loading={close.isPending}
            onClick={() => close.mutate(undefined, { onSuccess: onClose })}
          >
            {tx('Close round')}
          </Button>
        </FormActions>
      </Stack>
    </ResponsiveSheet>
  );
}

/** Re-pair the latest round: every match (only before any score), or the matches with a flagged player. */
export function RegenerateDialog({
  tid,
  round,
  status,
  onClose,
}: {
  tid: string;
  round: LeagueRound;
  status: TournamentStatus;
  onClose: () => void;
}) {
  useLocale();
  const affected = status.affected_match_ids?.length ?? 0;
  const [scope, setScope] = useState<'full' | 'affected'>(affected ? 'affected' : 'full');
  const [extras, setExtras] = useState<string[]>([]);
  // Left-out players can fill the re-paired matches.
  const names = Object.fromEntries((status.players ?? []).map((p) => [p.id, p.name]));
  const flagged = new Set(Object.keys(round.unavailable ?? {}));
  const leftOut = (status.sit_outs?.[round.round_number - 1] ?? [])
    .map((name) => Object.keys(names).find((id) => names[id] === name))
    .filter((id): id is string => !!id && !flagged.has(id));
  const run = useLeagueMutation(
    tid,
    () => leagueApi.regenerate(tid, round.round_number, scope, scope === 'affected' ? extras : []),
    'Round regenerated',
  );
  return (
    <ResponsiveSheet
      opened
      onClose={onClose}
      title={tx('Regenerate round {round}?', { round: round.round_number })}
    >
      <Stack data-testid="league-regenerate-dialog">
        <ErrorNotice error={run.error} />
        <Radio.Group
          value={scope}
          onChange={(v) => setScope(v === 'affected' ? 'affected' : 'full')}
          aria-label={tx('What to re-pair')}
        >
          <Stack gap="sm">
            <Radio
              value="affected"
              disabled={!affected}
              label={tx("Only matches with a player who can't play")}
              description={tx(
                'Other matches stay as they are. Their players are paired again without the flagged players.',
              )}
            />
            <Radio
              value="full"
              label={tx('The whole round')}
              description={tx('Only possible while no match of the round has a score.')}
            />
          </Stack>
        </Radio.Group>
        {scope === 'affected' && leftOut.length > 0 && (
          <MultiSelect
            label={tx('Add left-out players')}
            data={leftOut.map((id) => ({ value: id, label: names[id] ?? id }))}
            value={extras}
            onChange={setExtras}
            clearable
          />
        )}
        {round.status === 'published' && (
          <Text size="sm" c="dimmed">
            {tx('Players of the new matches get a notification.')}
          </Text>
        )}
        <FormActions onCancel={onClose}>
          <Button
            loading={run.isPending}
            onClick={() => run.mutate(undefined, { onSuccess: onClose })}
          >
            {tx('Regenerate')}
          </Button>
        </FormActions>
      </Stack>
    </ResponsiveSheet>
  );
}

/** Postpone (or un-postpone) an unplayed match of a published round. */
export function PostponeButton({ tid, match }: { tid: string; match: Match }) {
  useLocale();
  const run = useLeagueMutation(
    tid,
    () => leagueApi.postpone(tid, match.id, !match.postponed),
    match.postponed ? 'Match back in its round' : 'Match postponed',
  );
  return (
    <Button
      size="touch"
      variant="subtle"
      color="gray"
      leftSection={<IconPlayerPause size={16} />}
      loading={run.isPending}
      data-testid="league-postpone"
      onClick={() =>
        run.mutate(undefined, {
          onError: (e) => notifications.show({ message: leagueErrorText(e.message), color: 'red' }),
        })
      }
    >
      {match.postponed ? tx('Undo postpone') : tx('Postpone')}
    </Button>
  );
}
