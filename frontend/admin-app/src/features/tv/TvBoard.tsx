import { roundsTitle } from '../../api';
import { FinalPlaces } from '../pozo/FinalPlaces';
import { LadderStandings } from '../pozo/LadderStandings';
import { asPozo, entryOf } from '../pozo/model';
import { TvLadder } from '../pozo/TvLadder';
import { useCallback, useState } from 'react';
import { StatusBadge } from '../../ui/StatusBadge';
import {
  ActionIcon,
  Box,
  Collapse,
  Group,
  Paper,
  Popover,
  Stack,
  Table,
  Text,
  Title,
  UnstyledButton,
} from '@mantine/core';
import { IconChevronRight, IconInfoCircle, IconTrophy } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { formatRoundLabel, queueRoundLabel } from '../../roundLabel';
import type { Match, Standing, TournamentStatus } from '../../types';
import type { PlayerMatch } from '../../player/types';
import { canScoreSets, type Ctx } from '../../admin/tournament/scoring';
import { MatchActions } from '../player/MatchActions';
import { usesCourts, type ScoringData } from '../player/eventData';
import {
  groupHighlight,
  hasDraws,
  MatchCard,
  StandingsTable,
  toMatchView,
  toStandingRows,
} from '../tournaments';
import { BracketImage } from './BracketImage';
import { isLeague, leagueShape, windowText } from '../tournaments/league/model';
import { ctxOf, isTbd, sortTbdLast, type Breakdown, type TvLive, type TvMeta } from './model';
import type { useTvPlayer } from './useTvPlayer';
import { Section, type OpenState } from './TvSection';
import type { CardStage } from '../playercard';
import classes from './Tv.module.css';
import { EmptyState } from '../../ui/EmptyState';
import { Notice } from '../../ui/Notice';

type Player = ReturnType<typeof useTvPlayer>;

const ENDPOINT: Record<Ctx, string> = {
  'gp-group': 'gp/record-group',
  'gp-playoff': 'gp/record-playoff',
  mex: 'mex/record',
  // Sets go to `${endpoint}-tennis`: /mex/record-tennis.
  'mex-league': 'mex/record',
  'mex-playoff': 'mex/record-playoff',
  'po-playoff': 'po/record',
  pozo: 'pozo/record',
  'pozo-playoff': 'pozo/record-playoff',
};

// ---- Column legend --------------------------------------------------------------------------------------

type LegendRow = [key: string, abbrev: string, full: string, context?: string];

// `sets`: the table counts games (PF/PA read as games won/lost) and ranks by game difference, so the
// legend names the same columns the table shows. `draws`: the phone record column reads W–L–D.
// `columns`: the column keys the table shows at its width (StandingsTable `onColumns`); the legend
// lists only those, so a phone's W–L record is not explained next to W and L it does not show.
function Legend({
  kind,
  sets = false,
  draws = false,
  columns,
  tieRule,
}: {
  kind: 'standings' | 'leaderboard' | 'league' | 'double';
  sets?: boolean;
  draws?: boolean;
  columns?: string[];
  /** Groups and leagues; `difference` keeps the order of events from before head-to-head. */
  tieRule?: TournamentStatus['tie_rule'];
}) {
  useLocale();
  const record: LegendRow[] = [
    ['played', 'P', 'Matches played'],
    ['wins', 'W', 'Matches won'],
    ['losses', 'L', 'Matches lost'],
    draws ? ['record', 'W–L–D', 'Wins, losses and draws'] : ['record', 'W–L', 'Wins and losses'],
  ];
  const scoring: LegendRow[] = sets
    ? [
        ['setsWon', 'SW', 'Sets won'],
        ['setsLost', 'SL', 'Sets lost'],
        ['setsDiff', 'SD', 'Set difference'],
        ['pf', 'PF', 'Points for', 'games'],
        ['pa', 'PA', 'Points against', 'games'],
        ['diff', 'GD', 'Game difference'],
      ]
    : [
        ['pf', 'PF', 'Points for'],
        ['pa', 'PA', 'Points against'],
        ['diff', 'PD', 'Point difference'],
      ];
  const all: LegendRow[] =
    kind === 'standings'
      ? [...record, ...scoring]
      : kind === 'league'
        ? [
            ['leaguePoints', 'Pts', 'League points'],
            ...record,
            ['ppm', 'Pts/M', 'League points per match'],
            ['setDiff', 'SD', 'Set difference'],
            ['gameDiff', 'GD', 'Game difference'],
            ['absences', 'Abs', 'Rounds flagged as unavailable'],
          ]
        : [
            ['points', 'Pts', 'Total points'],
            ...record,
            ['avg', 'Avg', 'Average points per match'],
            ['buchholz', 'Bh', 'Buchholz tie-break'],
          ];
  const rows = columns ? all.filter(([key]) => columns.includes(key)) : all;
  return (
    <Popover width={320} position="bottom-end" shadow="md" withinPortal>
      <Popover.Target>
        <ActionIcon
          aria-label={kind === 'double' ? tx('About double elimination') : tx('Column legend')}
          size="lg"
        >
          <IconInfoCircle size={20} />
        </ActionIcon>
      </Popover.Target>
      <Popover.Dropdown>
        {kind === 'double' ? (
          <Stack gap={4}>
            <Text fw={700}>{tx('Double Elimination')}</Text>
            <Text size="sm">
              {tx('Everyone gets a second chance: you need to lose twice to be knocked out.')}
            </Text>
            <Text size="sm">
              {tx(
                'Lost a match? You move to the Losers Bracket and still have a shot at the final.',
              )}
            </Text>
            <Text size="xs" c="dimmed">
              <Text span c="orange" fw={700}>
                {tx('Orange')}
              </Text>
              {` = ${tx('Winners Bracket')} · `}
              <Text span c="red" fw={700}>
                {tx('Red')}
              </Text>
              {` = ${tx('Losers Bracket')}`}
            </Text>
          </Stack>
        ) : (
          <Stack gap="xs">
            <Table withRowBorders={false} verticalSpacing={2}>
              <Table.Tbody>
                {rows.map(([key, abbrev, full, context]) => (
                  <Table.Tr key={key}>
                    <Table.Td fw={700}>{tx(abbrev, { context })}</Table.Td>
                    {/* `abbr` descriptions start with the abbreviation's letter; most keys have none. */}
                    <Table.Td>{tx(full, { context: context ?? 'abbr' })}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
            <Text size="xs" c="dimmed">
              <b>{tx('Tiebreaker order')}</b>
              <br />
              {kind === 'standings'
                ? tieRule === 'difference'
                  ? tx('1. Wins  2. Sets diff (sets scoring)  3. Point diff  4. Points for')
                  : tx(
                      '1. Wins  2. Fewer losses  3. Matches between level players  4. Sets diff (sets scoring)  5. Point diff  6. Points for',
                    )
                : kind === 'league'
                  ? tieRule === 'difference'
                    ? tx(
                        '1. League points (per match when match counts differ)  2. Set difference  3. Game difference',
                      )
                    : tx(
                        '1. League points (per match when match counts differ)  2. Matches between level players  3. Set difference  4. Game difference',
                      )
                  : tx('1. Total points  2. Buchholz (opponent strength)')}
            </Text>
          </Stack>
        )}
      </Popover.Dropdown>
    </Popover>
  );
}

// ---- Matches --------------------------------------------------------------------------------------------

const trl = formatRoundLabel;

/** Round title naming the Espejo bracket: "Semi-Final (Gold)". Both brackets reuse the round names. */
function roundTitle(m: Pick<Match, 'bracket_side'>, base: string, split: boolean) {
  const round = trl(base);
  const side = m.bracket_side;
  if (!side || !round) return round;
  return `${round} (${
    split
      ? tx(side === 'losers' ? 'Silver' : 'Gold')
      : tx(side === 'losers' ? 'Losers Bracket' : 'Winners Bracket')
  })`;
}

interface Scope {
  tid: string;
  live: TvLive;
  player: Player;
  split: boolean;
  scoring: (ctx: Ctx) => ScoringData;
  onCard: (id: string, stage?: CardStage) => void;
}

function TvMatch({
  m,
  ctx,
  scope,
  pending = false,
  court = false,
  groupedRound = false,
  base,
  breakdown,
  playerMap,
}: {
  m: Match;
  ctx: Ctx;
  scope: Scope;
  pending?: boolean;
  court?: boolean;
  groupedRound?: boolean;
  base?: string;
  breakdown?: Record<string, Breakdown>;
  playerMap?: Record<string, string>;
}) {
  useLocale();
  const { live, player } = scope;
  const view = {
    ...toMatchView(m, live.settings, ctx),
    roundLabel: groupedRound ? null : roundTitle(m, base ?? m.round_label, scope.split) || null,
  };
  const data = scope.scoring(ctx);
  const ids = [...(m.team1_ids ?? []), ...(m.team2_ids ?? [])];
  const playing = !!player.session && data.expand(ids).includes(player.session.playerId);
  const mine = playing && !isTbd(m);
  const footer =
    mine && !m.walkover && player.session ? (
      <MatchActions
        match={m as PlayerMatch}
        entry={{ entity_id: scope.tid, player_id: player.session.playerId }}
        data={data}
        token={player.token}
      />
    ) : undefined;
  return (
    <MatchCard
      match={view}
      density="tv"
      testId="tv-match"
      hideScores={pending}
      showCourt={!court && live.status.assign_courts !== false}
      courts={usesCourts(live.status)}
      queueLabels
      yours={playing && pending && !court}
      onPlayer={(id) => scope.onCard(id)}
      footer={
        <>
          {footer}
          {m.comment && (
            <Text size="sm" c="dimmed" mt={4} data-testid="match-comment">
              {m.comment}
            </Text>
          )}
          {breakdown && Object.keys(breakdown).length > 0 && (
            <ScoreBreakdown
              data={breakdown}
              playerMap={playerMap ?? {}}
              weight={live.status.strength_weight ?? 0}
            />
          )}
        </>
      }
    />
  );
}

function ScoreBreakdown({
  data,
  playerMap,
  weight,
}: {
  data: Record<string, Breakdown>;
  playerMap: Record<string, string>;
  weight: number;
}) {
  useLocale();
  const [open, setOpen] = useState(false);
  return (
    <Box mt="xs">
      <UnstyledButton mih={28} onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <Text size="sm" c="court" fw={600}>
          {tx('Score breakdown')}
        </Text>
      </UnstyledButton>
      <Collapse expanded={open}>
        <Table.ScrollContainer minWidth={0}>
          <Table verticalSpacing={4} fz="sm">
            <Table.Thead>
              <Table.Tr>
                {[
                  'Player',
                  'Raw',
                  'Rel. str.',
                  'Weight',
                  'Multiplier',
                  'Loss disc ×',
                  'Win bonus',
                  'Final',
                ].map((h) => (
                  <Table.Th key={h}>{tx(h)}</Table.Th>
                ))}
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {Object.entries(data).map(([pid, d]) => {
                const rs = d.relative_strength || 0;
                return (
                  <Table.Tr key={pid}>
                    <Table.Td>{playerMap[pid] || pid}</Table.Td>
                    <Table.Td>{d.raw}</Table.Td>
                    <Table.Td>{rs > 0 ? rs.toFixed(3) : '—'}</Table.Td>
                    <Table.Td>{weight > 0 ? `×${weight}` : '—'}</Table.Td>
                    <Table.Td>
                      {d.strength_mult !== 1 ? `×${d.strength_mult.toFixed(2)}` : '—'}
                    </Table.Td>
                    <Table.Td>{d.loss_disc !== 1 ? `×${d.loss_disc.toFixed(2)}` : '—'}</Table.Td>
                    <Table.Td>{d.win_bonus > 0 ? `+${d.win_bonus}` : '—'}</Table.Td>
                    <Table.Td fw={700}>{d.final}</Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
      </Collapse>
    </Box>
  );
}

/** Matches grouped by the round title they show, in first-seen order, with undecided matches last. */
function byRound(matches: Match[], split: boolean, insideGroup = false) {
  const groups = new Map<string, Match[]>();
  for (const m of matches) {
    const groupRound = insideGroup ? /^Group .+ R(\d+)$/.exec(m.round_label) : null;
    const key = groupRound
      ? tx('Round {round}', { round: groupRound[1] })
      : roundTitle(m, m.round_label, split);
    groups.set(key, [...(groups.get(key) ?? []), m]);
  }
  for (const [key, list] of groups) groups.set(key, sortTbdLast(list));
  return groups;
}

/** Round title of a match that waits without a court: no round number, only names without order. */
function queueTitle(m: Pick<Match, 'bracket_side' | 'round_label'>, split: boolean) {
  const label = queueRoundLabel(m.round_label);
  if (!label) return '';
  const side = m.bracket_side;
  if (!side) return label;
  return `${label} (${
    split
      ? tx(side === 'losers' ? 'Silver' : 'Gold')
      : tx(side === 'losers' ? 'Losers Bracket' : 'Winners Bracket')
  })`;
}

/**
 * Pending matches in court queue order (on court first, then the queue by slot, undecided matches
 * last). A match on court keeps its round title; one still waiting has no round number.
 */
function byQueue(matches: Match[], split: boolean, insideGroup = false) {
  const queue = [...matches].sort(
    (a, b) =>
      Number(isTbd(a)) - Number(isTbd(b)) ||
      Number(!!b.court) - Number(!!a.court) ||
      (a.slot_number ?? Infinity) - (b.slot_number ?? Infinity),
  );
  const groups = new Map<string, Match[]>();
  for (const m of queue) {
    const groupRound = insideGroup ? /^Group .+ R(\d+)$/.exec(m.round_label) : null;
    const key = m.court
      ? groupRound
        ? tx('Round {round}', { round: groupRound[1] })
        : roundTitle(m, m.round_label, split)
      : insideGroup
        ? ''
        : queueTitle(m, split);
    groups.set(key, [...(groups.get(key) ?? []), m]);
  }
  return groups;
}

function PendingList({
  matches,
  ctx,
  scope,
  grouped,
  state,
  queue = false,
}: {
  matches: Match[];
  ctx: Ctx;
  scope: Scope;
  grouped: Record<string, Match[]> | null;
  state: OpenState;
  /** The event runs a court queue: order by queue and number only what is on court. */
  queue?: boolean;
}) {
  const rounds = (list: Match[], inside = false) =>
    queue ? byQueue(list, scope.split, inside) : byRound(list, scope.split, inside);
  const block = (rounds: Map<string, Match[]>) =>
    [...rounds].map(([title, list]) => (
      <Stack key={title} gap="xs">
        {title && (
          <Text variant="eyebrow" className={classes.small}>
            {title}
          </Text>
        )}
        <div className={classes.courts}>
          {list.map((m) => (
            <TvMatch key={m.id} m={m} ctx={ctx} scope={scope} pending groupedRound />
          ))}
        </div>
      </Stack>
    ));
  if (grouped)
    return (
      <Stack gap="md">
        {Object.entries(grouped).map(([name, list]) => {
          const id = `pending-group-${name}`;
          const open = state.isOpen(id);
          return (
            <Box key={name}>
              <UnstyledButton mih={28} aria-expanded={open} onClick={() => state.toggle(id)}>
                <Group gap="xs">
                  <IconChevronRight
                    size={18}
                    style={{ transform: open ? 'rotate(90deg)' : undefined }}
                    aria-hidden
                  />
                  <Text fw={700} className={classes.text}>
                    {name}
                  </Text>
                </Group>
              </UnstyledButton>
              <Collapse expanded={open}>
                <Stack gap="md" pt="xs">
                  {block(
                    new Map([...rounds(list, true)].map(([k, v]) => [k, v] as [string, Match[]])),
                  )}
                </Stack>
              </Collapse>
            </Box>
          );
        })}
      </Stack>
    );
  return <Stack gap="md">{block(rounds(matches))}</Stack>;
}

/** Each court shows only its next match (the lowest slot number). */
function currentByCourt(matches: Match[]) {
  const current = new Map<string, Match>();
  for (const m of matches) {
    if (!m.court) continue;
    const slot = m.slot_number ?? 0;
    const have = current.get(m.court);
    if (!have || slot < (have.slot_number ?? 0)) current.set(m.court, m);
  }
  return current;
}

/**
 * The signed-in player's own scheduled matches, for when the organizer keeps the full pending list
 * off. A match already on a court card is not repeated.
 */
function YourMatches({
  matches,
  onCourt,
  ctx,
  scope,
  state,
}: {
  matches: Match[];
  onCourt: Match[];
  ctx: Ctx;
  scope: Scope;
  state: OpenState;
}) {
  useLocale();
  const sid = scope.player.session?.playerId;
  if (!sid) return null;
  const { expand } = scope.scoring(ctx);
  const shown = new Set(onCourt.map((m) => m.id));
  const mine = matches.filter(
    (m) =>
      !shown.has(m.id) && expand([...(m.team1_ids ?? []), ...(m.team2_ids ?? [])]).includes(sid),
  );
  if (mine.length === 0) return null;
  return (
    <Section id="your-matches" title={tx('Your matches')} state={state}>
      <PendingList
        matches={mine}
        ctx={ctx}
        scope={scope}
        grouped={null}
        state={state}
        queue={usesCourts(scope.live.status)}
      />
    </Section>
  );
}

function Courts({
  title,
  matches,
  ctx,
  scope,
  assignCourts,
  showPending,
  grouped,
  state,
}: {
  title: string;
  matches: Match[];
  ctx: Ctx;
  scope: Scope;
  assignCourts: boolean;
  showPending: boolean;
  grouped: Record<string, Match[]> | null;
  state: OpenState;
}) {
  useLocale();
  if (!assignCourts && !showPending) return null;
  const pending = (
    <Section id="pending" title={tx('Pending matches')} state={state}>
      {matches.length === 0 ? (
        <Text c="dimmed">{tx('No pending court assignments')}</Text>
      ) : (
        <PendingList
          matches={matches}
          ctx={ctx}
          scope={scope}
          grouped={grouped}
          state={state}
          queue={usesCourts(scope.live.status)}
        />
      )}
    </Section>
  );
  if (!assignCourts) return pending;
  const current = currentByCourt(matches);
  const names = [...current.keys()].sort((a, b) =>
    a.localeCompare(b, undefined, { numeric: true }),
  );
  const sid = scope.player.session?.playerId;
  return (
    <>
      <Section id="courts" title={title} state={state}>
        {names.length === 0 ? (
          <Text c="dimmed">{tx('No pending court assignments')}</Text>
        ) : (
          <div className={classes.courts} data-testid="tv-courts">
            {names.map((name) => {
              const m = current.get(name)!;
              const yours =
                !!sid &&
                !isTbd(m) &&
                scope
                  .scoring(ctx)
                  .expand([...(m.team1_ids ?? []), ...(m.team2_ids ?? [])])
                  .includes(sid);
              return (
                <Paper
                  key={name}
                  p="sm"
                  className={classes.court}
                  data-yours={yours ? '' : undefined}
                  data-testid="tv-court"
                >
                  <Group justify="space-between" mb="xs">
                    <Text className={classes.courtName}>{name}</Text>
                    {yours && (
                      <StatusBadge tone="info" size="lg">
                        {tx('Your match')}
                      </StatusBadge>
                    )}
                  </Group>
                  <TvMatch m={m} ctx={ctx} scope={scope} pending court />
                </Paper>
              );
            })}
          </div>
        )}
      </Section>
      {showPending && pending}
    </>
  );
}

function PastMatches({
  id,
  title,
  matches,
  ctx,
  scope,
  state,
  mexicano,
}: {
  id: string;
  title: string;
  matches: Match[];
  ctx: Ctx;
  scope: Scope;
  state: OpenState;
  mexicano?: boolean;
}) {
  useLocale();
  if (!matches.length) return null;
  // Rounds newest first; a round is named by its label (or its number) and, for Espejo, its side.
  const rounds = new Map<string, Match[]>();
  for (const m of matches) {
    const base = m.round_label || `Round ${m.round_number ?? 0}`;
    const key = m.bracket_side ? `${m.bracket_side}|${base}` : base;
    rounds.set(key, [...(rounds.get(key) ?? []), m]);
  }
  const keys = [...rounds.keys()].reverse();
  const { settings } = scope.live;
  const playerMap = Object.fromEntries(
    (scope.live.status.players ?? []).map((p) => [p.id, p.name]),
  );
  return (
    <Section id={id} title={title} state={state}>
      <Stack gap="md">
        {keys.map((key, index) => {
          const list = rounds.get(key)!;
          const sep = key.indexOf('|');
          const heading = sep > 0 ? roundTitle(list[0], key.slice(sep + 1), scope.split) : trl(key);
          const rid = `${id}-${key}`;
          const open = state.isOpen(rid, index === 0);
          return (
            <Box key={key}>
              <UnstyledButton
                mih={28}
                aria-expanded={open}
                onClick={() => state.toggle(rid, index === 0)}
              >
                <Group gap="xs">
                  <IconChevronRight
                    size={18}
                    style={{ transform: open ? 'rotate(90deg)' : undefined }}
                    aria-hidden
                  />
                  <Text fw={700} className={classes.text}>
                    {heading} — {list.length} {list.length > 1 ? tx('matches') : tx('match')}
                  </Text>
                </Group>
              </UnstyledButton>
              <Collapse expanded={open}>
                <div className={classes.courts} style={{ paddingTop: 8 }}>
                  {list.map((m) => (
                    <TvMatch
                      key={m.id}
                      m={m}
                      ctx={ctx}
                      scope={scope}
                      base={m.round_label || `Round ${m.round_number ?? 0}`}
                      breakdown={
                        mexicano && settings.show_score_breakdown
                          ? scope.live.rounds?.breakdowns?.[m.id]
                          : undefined
                      }
                      playerMap={playerMap}
                    />
                  ))}
                </div>
              </Collapse>
            </Box>
          );
        })}
      </Stack>
    </Section>
  );
}

// ---- Standings ------------------------------------------------------------------------------------------

/** The columns a standings table shows, for its legend; every table in a section has the same width. */
function useShownColumns() {
  const [columns, setColumns] = useState<string[]>();
  const onColumns = useCallback(
    (keys: string[]) => setColumns((cur) => (cur && cur.join(' ') === keys.join(' ') ? cur : keys)),
    [],
  );
  return [columns, onColumns] as const;
}

function standingsRows(rows: Standing[]) {
  return toStandingRows(rows);
}

function GroupStandings({
  live,
  meta,
  scope,
  state,
  highlight,
  title,
}: {
  live: TvLive;
  meta: TvMeta;
  scope: Scope;
  state: OpenState;
  highlight?: string;
  /** Heading; "Group stage" once the play-offs have started and the table is history. */
  title?: string;
}) {
  useLocale();
  const status = live.status;
  const teams = Object.keys(status.team_roster ?? {}).length > 0;
  const groups = Object.entries(live.groups?.standings ?? {});
  const all = groups.flatMap(([, rows]) => standingsRows(rows));
  const setsMode = live.settings.score_mode?.['gp-group'] === 'sets';
  // The same test StandingsTable uses to switch to set columns.
  const sets = setsMode || all.some((r) => (r.setsWon ?? 0) > 0 || (r.setsLost ?? 0) > 0);
  const [columns, onColumns] = useShownColumns();
  return (
    <Section
      id="standings"
      title={title ?? tx('Group standings')}
      state={state}
      info={
        <Legend
          kind="standings"
          sets={sets}
          draws={hasDraws(all)}
          columns={columns}
          tieRule={status.tie_rule}
        />
      }
    >
      <div className={classes.groups}>
        {groups.map(([name, rows]) => (
          <Stack key={name} gap="xs">
            <Title order={3} className={classes.text}>
              {tx('Group {value}', { value: name })}
            </Title>
            <StandingsTable
              rows={standingsRows(rows)}
              preset="group"
              density="tv"
              sets={setsMode}
              highlightPlaces={groupHighlight(live.settings, name)}
              highlightId={highlight}
              nameLabel={teams ? tx('Team') : undefined}
              eloLabel={meta && status.elo_scope === 'club' ? tx('Club ELO') : undefined}
              onSelect={(row) => scope.onCard(row.id, 'group')}
              onColumns={onColumns}
            />
            {(status.withdrawals ?? [])
              .filter((w) => w.kind === 'annul' && w.group === name)
              .map((w) => (
                <Text key={w.entry_key} size="sm" c="dimmed">
                  {tx('{names} withdrew; their results in this group were annulled.', {
                    names: w.name,
                  })}
                </Text>
              ))}
          </Stack>
        ))}
      </div>
    </Section>
  );
}

function Leaderboard({
  live,
  scope,
  state,
  highlight,
}: {
  live: TvLive;
  scope: Scope;
  state: OpenState;
  highlight?: string;
}) {
  useLocale();
  const status = live.status;
  const teams = Object.keys(status.team_roster ?? {}).length > 0;
  const rows = standingsRows(status.leaderboard ?? []);
  const [columns, onColumns] = useShownColumns();
  const league = isLeague(status);
  return (
    <Section
      id="standings"
      title={tx('Leaderboard')}
      state={state}
      info={
        <Legend
          kind={league ? 'league' : 'leaderboard'}
          draws={hasDraws(rows)}
          columns={columns}
          tieRule={status.tie_rule}
        />
      }
    >
      <StandingsTable
        rows={rows}
        preset={league ? 'league' : 'mexicano'}
        density="tv"
        highlightId={highlight}
        nameLabel={teams ? tx('Team') : undefined}
        eloLabel={status.elo_scope === 'club' ? tx('Club ELO') : undefined}
        onSelect={(row) => scope.onCard(row.id, 'rounds')}
        onColumns={onColumns}
      />
    </Section>
  );
}

// ---- Champions ------------------------------------------------------------------------------------------

function Champions({ live }: { live: TvLive }) {
  useLocale();
  const s = live.status;
  const espejo = s.espejo === true;
  const superFinal = espejo && s.espejo_super_final === true;
  const champion = s.champion || (espejo && !superFinal ? s.winners_champion : null);
  const consolation = espejo && !superFinal ? s.losers_champion : null;
  if (Array.isArray(s.winners) && s.winners.length > 1)
    return (
      <Notice icon={<IconTrophy />} title={tx('Winners')} data-testid="tv-champion">
        <Text className={classes.banner}>{s.winners.map((w) => w.join(' & ')).join(' · ')}</Text>
      </Notice>
    );
  return (
    <>
      {champion && (
        <Notice icon={<IconTrophy />} title={tx('Champion')} data-testid="tv-champion">
          <Text className={classes.banner} fw={700}>
            {champion.join(' & ')}
          </Text>
        </Notice>
      )}
      {consolation && (
        <Notice
          tone="neutral"
          icon={<IconTrophy />}
          title={tx(s.espejo_split ? 'Silver bracket winner' : 'Consolation winner')}
        >
          <Text className={classes.banner} fw={700}>
            {consolation.join(' & ')}
          </Text>
        </Notice>
      )}
      {live.kind === 'pozo' && <FinalPlaces status={asPozo(s)} tv />}
    </>
  );
}

// ---- The board ------------------------------------------------------------------------------------------

export interface TvSectionInfo {
  key: string;
  label: string;
}

/** The sections a tournament shows right now, for the presentation cycle. */
export function sectionKeys(live: TvLive): TvSectionInfo[] {
  const s = live.settings;
  const phase = live.status.phase || '';
  const out: TvSectionInfo[] = [];
  const hasCourts = live.status.assign_courts !== false;
  const hidden = s.hide_schedule === true;
  // Mexicano and Pozo: rounds first, play-offs only if the organizer starts them.
  const rounds = live.kind === 'mexicano' || live.kind === 'pozo';
  // A league round has no courts: its section is the round itself (window and open matches).
  if (!hidden && isLeague(live.status) && phase === 'mexicano' && live.status.current_round)
    out.push({ key: 'courts', label: tx('Current round') });
  // A hidden schedule has no courts, no group tables and no bracket; only played matches remain.
  const hideGroups = hidden && live.kind === 'group_playoff';
  if (!hidden && ((hasCourts && s.show_courts !== false) || s.show_pending_matches === true))
    out.push({ key: 'courts', label: tx('Court assignments') });
  if (
    !hideGroups &&
    s.show_standings &&
    live.kind !== 'playoff' &&
    live.kind !== 'group_playoff' &&
    phase !== 'playoffs' &&
    phase !== 'finished'
  )
    out.push({ key: 'standings', label: tx('Standings') });
  if (!hideGroups && s.show_standings && live.kind === 'group_playoff' && phase === 'groups')
    out.push({ key: 'standings', label: tx('Standings') });
  if (
    !hidden &&
    s.show_bracket &&
    !rounds &&
    (phase === 'playoffs' || phase === 'finished' || live.kind === 'playoff')
  )
    out.push({ key: 'bracket', label: tx('Play off bracket') });
  // A Mexicano that ended without play-offs has no bracket to show.
  if (
    !hidden &&
    s.show_bracket &&
    rounds &&
    (phase === 'playoffs' || phase === 'finished') &&
    live.playoffs.matches.length > 0
  )
    out.push({ key: 'bracket', label: tx('Play off bracket') });
  // The group tables stay once the play-offs have started, after the bracket.
  if (
    !hideGroups &&
    s.show_standings &&
    live.kind === 'group_playoff' &&
    (phase === 'playoffs' || phase === 'finished')
  )
    out.push({ key: 'standings', label: tx('Group stage') });
  if ((phase === 'playoffs' || phase === 'finished') && s.show_standings && rounds)
    out.push({ key: 'standings', label: tx('Standings') });
  if (s.show_past_matches) out.push({ key: 'past', label: tx('Past matches') });
  return [...new Map(out.map((o) => [o.key, o])).values()];
}

export function TvBoard({
  tid,
  meta,
  live,
  player,
  onCard,
  only,
  state,
}: {
  tid: string;
  /** Open/closed state of the sections, shared with the page's own sections. */
  state: OpenState;
  meta: TvMeta;
  live: TvLive;
  player: Player;
  onCard: (id: string, stage?: CardStage) => void;
  /** Presentation mode shows one section at a time. */
  only?: string;
}) {
  useLocale();
  const { settings, status, playoffs } = live;
  const hidden = settings.hide_schedule === true;
  const phase = status.phase || '';
  const playoffPhase = phase === 'playoffs' || phase === 'finished';
  const split = status.espejo_split === true;
  const roster = status.team_roster ?? {};
  const league = isLeague(status);
  const scoring = (ctx: Ctx): ScoringData => ({
    tv: {
      allow_player_scoring: settings.allow_player_scoring !== false,
      score_mode: settings.score_mode ?? {},
      // A pending league match inherits the league's third-set format.
      set_decider:
        (ctx === 'mex-league' ? status.league_config?.decider : settings.set_decider) ?? 'full_set',
      score_confirmation: settings.score_confirmation ?? 'immediate',
      correction_window_seconds: settings.correction_window_seconds ?? 0,
    },
    expand: (ids) => ids.flatMap((x) => [x, ...(roster[x] || [])]),
    endpoint: ENDPOINT[ctx],
    context: ctx,
    setsAvailable: canScoreSets(ctx),
    shape: ctx === 'mex-league' ? leagueShape(status.league_config) : undefined,
    historyIds: new Set<string>(),
  });
  const scope: Scope = { tid, live, player, split, scoring, onCard };
  const hasCourts = status.assign_courts !== false;
  const showCourts = hasCourts && settings.show_courts !== false;
  const sid = player.session?.playerId;
  const show = (key: string) => !only || only === key;

  let pendingMatches: Match[] = [];
  let grouped: Record<string, Match[]> | null = null;
  const courtTitle = tx('Court assignments');
  const kind = live.kind;
  const ctx = ctxOf(kind, playoffPhase, league);
  if (kind === 'group_playoff') {
    const all = Object.entries(live.groups?.matches ?? {});
    pendingMatches = playoffPhase
      ? sortTbdLast(playoffs.pending.filter((m) => m.status !== 'completed'))
      : sortTbdLast(all.flatMap(([, list]) => list).filter((m) => m.status !== 'completed'));
    if (!playoffPhase) {
      const by: Record<string, Match[]> = {};
      for (const [name, list] of all) {
        const open = sortTbdLast(list.filter((m) => m.status !== 'completed'));
        if (open.length) by[name] = open;
      }
      grouped = Object.keys(by).length ? by : null;
    }
  } else if (kind === 'playoff') {
    pendingMatches = sortTbdLast(playoffs.pending.filter((m) => m.status !== 'completed'));
  } else {
    // A league round stays open for days; its postponed matches from earlier rounds are still to play.
    const postponed = !playoffPhase && league ? (live.rounds?.postponed ?? []) : [];
    const current = live.rounds?.current_matches ?? [];
    pendingMatches = sortTbdLast(
      (playoffPhase
        ? playoffs.pending
        : [...current, ...postponed.filter((p) => !current.some((m) => m.id === p.id))]
      ).filter((m) => m.status !== 'completed'),
    );
  }
  const leagueRound =
    league && !playoffPhase && !hidden && status.current_round_info
      ? status.current_round_info
      : null;

  const rounds = kind === 'mexicano' || kind === 'pozo';
  const hasBracket = !rounds || playoffs.matches.length > 0;
  const ladder = kind === 'pozo' && !playoffPhase;
  const showLadder = ladder && (showCourts || settings.show_pending_matches === true);
  const pozo = kind === 'pozo' ? asPozo(status) : null;
  const myEntry = sid ? entryOf(status.team_roster, sid) : undefined;
  const bracket = !hidden &&
    settings.show_bracket &&
    (kind === 'playoff' || (playoffPhase && hasBracket)) && (
      <Section
        id="bracket"
        title={tx('Play off bracket')}
        state={state}
        info={status.double_elimination && !status.espejo ? <Legend kind="double" /> : undefined}
      >
        <BracketImage
          tid={tid}
          kind={kind}
          settings={settings}
          playoffs={playoffs}
          doubleElimination={status.double_elimination === true && status.espejo !== true}
          espejo={status.espejo === true}
          split={split}
        />
      </Section>
    );
  const playoffPast = playoffs.matches.filter((m) => m.status === 'completed');
  const playoffCtx = ctxOf(kind, true);
  const past = (id: string, title: string, list: Match[], c: Ctx, mexicano?: boolean) =>
    settings.show_past_matches && (
      <PastMatches
        id={id}
        title={title}
        matches={list.filter((m) => m.status === 'completed')}
        ctx={c}
        scope={scope}
        state={state}
        mexicano={mexicano}
      />
    );
  const standings =
    settings.show_standings &&
    !(hidden && kind === 'group_playoff') &&
    (kind === 'group_playoff' ? (
      <GroupStandings
        live={live}
        meta={meta}
        scope={scope}
        state={state}
        highlight={sid}
        title={playoffPhase ? tx('Group stage') : undefined}
      />
    ) : kind === 'mexicano' ? (
      <Leaderboard live={live} scope={scope} state={state} highlight={sid} />
    ) : pozo ? (
      <Section id="standings" title={tx('Standings')} state={state}>
        <LadderStandings
          status={pozo}
          highlightId={myEntry}
          onSelect={(id) => onCard(id, 'rounds')}
          tv
        />
      </Section>
    ) : null);

  return (
    <Stack gap="lg">
      {hidden && !only && (
        <EmptyState title={tx('The organizer has not published the schedule yet.')} />
      )}
      {leagueRound && show('courts') && (
        <Section
          id="league-round"
          title={tx('Round {round}', { round: leagueRound.round_number })}
          state={state}
        >
          <Stack gap="sm">
            <Text className={classes.text} data-testid="tv-league-window">
              {windowText(leagueRound) ?? tx('No time window')}
              {status.deadline_passed ? ` · ${tx('Deadline passed')}` : ''}
            </Text>
            {pendingMatches.length === 0 ? (
              <Text c="dimmed">{tx('Every match of this round has a result.')}</Text>
            ) : (
              <PendingList
                matches={pendingMatches}
                ctx={ctx}
                scope={scope}
                grouped={null}
                state={state}
              />
            )}
          </Stack>
        </Section>
      )}
      {!hidden && showLadder && pozo && show('courts') && (
        <Section id="courts" title={courtTitle} state={state}>
          <TvLadder
            tid={tid}
            status={pozo}
            // Every match of the round, so results stay on screen until the next draw.
            matches={live.rounds?.current_matches ?? []}
            settings={settings}
            playerId={sid}
            onCard={(id) => onCard(id, 'rounds')}
            footer={(m) =>
              player.session &&
              !m.walkover && (
                <MatchActions
                  match={m as PlayerMatch}
                  entry={{ entity_id: tid, player_id: player.session.playerId }}
                  data={scoring('pozo')}
                  token={player.token}
                />
              )
            }
          />
        </Section>
      )}
      {!hidden && !leagueRound && !ladder && show('courts') && (
        <Courts
          title={courtTitle}
          matches={pendingMatches}
          ctx={ctx}
          scope={scope}
          assignCourts={showCourts}
          showPending={settings.show_pending_matches === true}
          grouped={grouped}
          state={state}
        />
      )}
      {!hidden && !only && !leagueRound && settings.show_pending_matches !== true && (
        <YourMatches
          matches={pendingMatches}
          onCourt={
            showLadder
              ? (live.rounds?.current_matches ?? [])
              : showCourts
                ? [...currentByCourt(pendingMatches).values()]
                : []
          }
          ctx={ctx}
          scope={scope}
          state={state}
        />
      )}
      {kind === 'group_playoff' && playoffPhase && (
        <>
          {show('past') && past('past-playoffs', tx('Play off matches'), playoffPast, playoffCtx)}
          {show('bracket') && bracket}
          {show('standings') && standings}
          {show('past') &&
            past(
              'past-groups',
              tx('Group stage matches'),
              Object.values(live.groups?.matches ?? {}).flat(),
              'gp-group',
            )}
        </>
      )}
      {kind === 'group_playoff' && !playoffPhase && (
        <>
          {show('standings') && standings}
          {show('past') &&
            past(
              'past-groups',
              tx('Group stage matches'),
              Object.values(live.groups?.matches ?? {}).flat(),
              'gp-group',
            )}
        </>
      )}
      {kind === 'playoff' && (
        <>
          {show('bracket') && bracket}
          {show('past') && past('past-playoffs', tx('Play off matches'), playoffPast, 'po-playoff')}
        </>
      )}
      {rounds && (
        <>
          {playoffPhase &&
            show('past') &&
            past('past-playoffs', tx('Play off matches'), playoffPast, playoffCtx)}
          {playoffPhase && hasBracket && show('bracket') && bracket}
          {show('standings') && standings}
          {show('past') &&
            past(
              'past-mexicano',
              roundsTitle(league, kind),
              live.rounds?.all_matches ?? [],
              ctxOf(kind, false, league),
              kind === 'mexicano' && !league,
            )}
        </>
      )}
    </Stack>
  );
}

export { Champions };
