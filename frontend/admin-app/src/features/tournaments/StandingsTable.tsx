import { Fragment, useEffect, useState, type CSSProperties } from 'react';
import { ActionIcon, Skeleton, Stack, Table, Text, Tooltip, UnstyledButton } from '@mantine/core';
import { useElementSize } from '@mantine/hooks';
import { IconChevronDown, IconId, IconUserMinus } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import classes from './StandingsTable.module.css';
import { StatusBadge } from '../../ui/StatusBadge';

export interface StandingRow {
  id: string;
  name: string;
  played?: number;
  wins?: number;
  losses?: number;
  points?: number;
  elo?: number | null;
  /** Mexicano: average points per match and the Buchholz tie-break. */
  avg?: number;
  buchholz?: number | null;
  /** Position given by the backend. It is `null` for removed players. */
  rank?: number | null;
  /** The backend ranks by `avg` instead of total points when match counts differ. */
  rankedByAvg?: boolean;
  removed?: boolean;
  withdrawn?: boolean;
  setsWon?: number;
  setsLost?: number;
  setsDiff?: number;
  pointsFor?: number;
  pointsAgainst?: number;
  pointDiff?: number;
  /** Mexicano League: 3/1/0 points, points per match, set and game difference, absences. */
  leaguePoints?: number;
  pointsPerMatch?: number;
  setDiff?: number;
  gameDiff?: number;
  absences?: number;
  /** False: below the league's minimum participation, ranked after everyone else. */
  qualified?: boolean;
  /** Extra line shown in the expanded row (for example a tier name). */
  note?: string;
  /** The row has no card to open (a leaderboard row without a profile). */
  noCard?: boolean;
}

export interface StandingsTableProps {
  rows: StandingRow[];
  /** `group`, `mexicano` and `league` rank by points; `leaderboard` ranks by ELO (Player Hub, club page). */
  preset: 'group' | 'mexicano' | 'league' | 'leaderboard';
  /** The signed-in player's row gets a rule and a tint. */
  highlightId?: string;
  /** How many places are marked: 1-3 in podium colors, the rest with an accent ring (default 3). */
  highlightPlaces?: number;
  /** The first N rows qualify; a dashed line closes them. */
  qualifyCount?: number;
  density?: 'md' | 'compact' | 'tv';
  /** Header of the name column; teams are "Team". */
  nameLabel?: string;
  /** Label of the rating column ("Club ELO" in club tournaments). */
  eloLabel?: string;
  /** Spectator pages: a small button beside each name opens that player's card. */
  onSelect?: (row: StandingRow) => void;
  /** The tournament scores these matches in sets (its score mode). Sets in the rows also count. */
  sets?: boolean;
  /** Reports the keys of the columns the table shows at its current width (a legend lists only those). */
  onColumns?: (keys: string[]) => void;
}

type NumKey =
  | 'played'
  | 'elo'
  | 'buchholz'
  | 'setsWon'
  | 'setsLost'
  | 'setsDiff'
  | 'pointsAgainst'
  | 'pointDiff'
  | 'setDiff'
  | 'gameDiff'
  | 'absences';
interface Column {
  key: string;
  label: string;
  title?: string;
  /** Value used for display and for sorting. */
  get: (r: StandingRow) => number | null | undefined;
  digits?: number;
  /** Text shown instead of `get` (the W–L record); `get` still sorts. */
  text?: (r: StandingRow) => string;
  /** Narrowest container width (px) that still shows the column; narrower ones move to the expanded row. */
  min?: number;
  /** Widest container (px) that shows the column; a phone-only summary of columns that need `max` px. */
  max?: number;
  /** Columns this one sums up: they are left out of the expanded row while it is shown. */
  covers?: string[];
  score?: boolean;
  /** Show a "+" before positive values (differences). */
  signed?: boolean;
}
const num =
  (k: NumKey) =>
  (r: StandingRow): number | null | undefined =>
    r[k] as number | null | undefined;

const draws = (r: StandingRow) => Math.max(0, (r.played ?? 0) - (r.wins ?? 0) - (r.losses ?? 0));
/** Whether the W–L record column also counts draws (W–L–D). A legend uses it to name the same column. */
export const hasDraws = (rows: StandingRow[]) => rows.some((r) => draws(r) > 0);

function columnsFor(
  preset: StandingsTableProps['preset'],
  rows: StandingRow[],
  eloLabel: string,
  setsMode = false,
  tv = false,
): Column[] {
  const elo: Column = { key: 'elo', label: eloLabel, get: num('elo'), min: 620 };
  if (preset === 'leaderboard')
    return [
      { key: 'elo', label: eloLabel, get: num('elo'), score: true },
      { key: 'played', label: tx('Matches'), get: num('played') },
    ];
  // A phone keeps rank, name and the columns that decide the rank, so a name stays readable; the
  // record, matches and the rest open in the row's details. From RECORD_FROM the row has P and one W–L
  // record, as sports apps do; separate W and L need more room. TV type is larger and needs more.
  const at = (px: number) => (tv ? px + 40 : px);
  const RECORD_FROM = at(420);
  const RECORD = at(460);
  const played: Column = {
    key: 'played',
    label: tx('P'),
    // `abbr`: a description that starts with the abbreviation's letter (Russian И – Игры).
    title: tx('Matches played', { context: 'abbr' }),
    get: (r) => r.played ?? 0,
    min: RECORD_FROM,
  };
  const wins: Column = {
    key: 'wins',
    label: tx('W'),
    title: tx('Matches won'),
    get: (r) => r.wins ?? 0,
    min: RECORD,
  };
  const losses: Column = {
    key: 'losses',
    label: tx('L'),
    title: tx('Matches lost'),
    get: (r) => r.losses ?? 0,
    min: RECORD,
  };
  const withDraws = hasDraws(rows);
  const record: Column = {
    key: 'record',
    label: withDraws ? tx('W–L–D') : tx('W–L'),
    title: withDraws ? tx('Wins, losses and draws') : tx('Wins and losses'),
    // More wins first, then fewer losses.
    get: (r) => (r.wins ?? 0) - (r.losses ?? 0) / 1000,
    text: (r) => [r.wins ?? 0, r.losses ?? 0, ...(withDraws ? [draws(r)] : [])].join('–'),
    min: RECORD_FROM,
    max: RECORD,
    covers: ['wins', 'losses', 'draws'],
  };
  // Draws have no column of their own: when the W–L–D record is hidden, they open in the row's details.
  const drawn: Column[] = withDraws
    ? [
        {
          key: 'draws',
          label: tx('D'),
          title: tx('Matches drawn'),
          get: draws,
          min: Infinity,
        },
      ]
    : [];
  // Mexicano (sessions and leagues) has more columns, so it splits the record later than a group does.
  const SPLIT = at(560);
  if (preset === 'league') {
    // A phone shows the column that decides the rank, then set and game difference; the other points
    // column joins from 380 px. Points per match decide when match counts differ.
    const byAvg = !!rows[0]?.rankedByAvg;
    return [
      {
        key: 'leaguePoints',
        label: tx('Pts'),
        title: tx('League points'),
        get: (r) => r.leaguePoints ?? r.points ?? 0,
        score: true,
        min: byAvg ? at(380) : 0,
      },
      { ...record, max: SPLIT },
      played,
      { ...wins, min: SPLIT },
      { ...losses, min: SPLIT },
      {
        key: 'ppm',
        label: tx('Pts/M'),
        title: tx('League points per match'),
        get: (r) => r.pointsPerMatch ?? 0,
        digits: 2,
        min: byAvg ? 0 : at(380),
      },
      {
        key: 'setDiff',
        label: tx('SD'),
        title: tx('Set difference'),
        get: num('setDiff'),
        signed: true,
      },
      {
        key: 'gameDiff',
        label: tx('GD'),
        title: tx('Game difference'),
        get: num('gameDiff'),
        signed: true,
      },
      {
        key: 'absences',
        label: tx('Abs'),
        title: tx('Rounds flagged as unavailable'),
        get: num('absences'),
        min: at(600),
      },
      elo,
    ];
  }
  if (preset === 'mexicano')
    return [
      {
        key: 'points',
        label: tx('Pts'),
        title: tx('Total points'),
        get: (r) => r.points ?? 0,
        score: true,
      },
      { ...record, max: SPLIT },
      played,
      { ...wins, min: SPLIT },
      { ...losses, min: SPLIT },
      ...drawn,
      {
        key: 'avg',
        label: tx('Avg'),
        title: tx('Average points per match'),
        get: (r) => r.avg ?? 0,
        digits: 2,
        // The Avg column never leaves when it decides the rank.
        min: rows[0]?.rankedByAvg ? 0 : at(400),
      },
      {
        key: 'buchholz',
        label: tx('Bh'),
        title: tx('Buchholz tie-break'),
        get: num('buchholz'),
        digits: 2,
        min: at(560),
      },
      elo,
    ];
  const sets = setsMode || rows.some((r) => (r.setsWon ?? 0) > 0 || (r.setsLost ?? 0) > 0);
  // These columns count games when matches are scored in sets, points otherwise.
  const games = sets ? { context: 'games' } : undefined;
  // The columns that order the table stay in the row: wins, then the set and game difference in sets
  // (set difference bold), or the point difference otherwise (bold).
  const diff: Column = sets
    ? {
        key: 'diff',
        label: tx('GD'),
        title: tx('Game difference'),
        get: num('pointDiff'),
        signed: true,
      }
    : {
        key: 'diff',
        label: tx('PD'),
        title: tx('Point difference'),
        get: num('pointDiff'),
        score: true,
        signed: true,
      };
  // With sets the row has one more column, so the others need a little more room.
  const split = sets ? at(500) : RECORD;
  return [
    { ...record, min: undefined, max: split },
    { ...played, min: sets ? at(460) : RECORD_FROM },
    { ...wins, min: split },
    { ...losses, min: split },
    ...drawn,
    ...(sets
      ? [
          { key: 'setsWon', label: tx('SW'), title: tx('Sets won'), get: num('setsWon'), min: 600 },
          {
            key: 'setsLost',
            label: tx('SL'),
            title: tx('Sets lost'),
            get: num('setsLost'),
            min: 600,
          },
          {
            key: 'setsDiff',
            label: tx('SD'),
            title: tx('Set difference'),
            get: num('setsDiff'),
            score: true,
            signed: true,
          },
        ]
      : []),
    {
      key: 'pf',
      label: tx('PF', games),
      title: tx('Points for', games),
      get: (r) => r.pointsFor ?? r.points ?? 0,
      min: 520,
    },
    {
      key: 'pa',
      label: tx('PA', games),
      title: tx('Points against', games),
      get: num('pointsAgainst'),
      min: 520,
    },
    diff,
    elo,
  ];
}

type Sort = { key: string; dir: 'asc' | 'desc' } | null;

/** A team name breaks only between partners ("Ana Pérez &" / "Bea Ruiz"), never inside a name. */
const nameParts = (name: string) => name.split(/(?<=\s[&/])\s+/);

function NameText({ name, withdrawn }: { name: string; withdrawn?: boolean }) {
  const parts = nameParts(name);
  return (
    <span className={classes.nameText} title={name} data-withdrawn={withdrawn ? '' : undefined}>
      {parts.map((part, i) => (
        <Fragment key={i}>
          {i > 0 && ' '}
          <span className={classes.member}>{part}</span>
        </Fragment>
      ))}
    </span>
  );
}

/** Places a group's table marks: the group's own value, else the tournament default, else 3. */
export function groupHighlight(
  settings:
    { highlight_places?: number; highlight_places_by_group?: Record<string, number> } | undefined,
  group: string,
): number {
  return settings?.highlight_places_by_group?.[group] ?? settings?.highlight_places ?? 3;
}

// Phones show rank, name and the key columns; tapping a row reveals the rest. Wider screens show
// every column. Column headers sort (default order is the backend ranking). Gold, silver and bronze
// mark the podium; the column that decides the Mexicano rank is bold.
export function StandingsTable({
  rows,
  preset,
  highlightId,
  highlightPlaces = 3,
  qualifyCount,
  density = 'md',
  nameLabel,
  eloLabel,
  onSelect,
  sets,
  onColumns,
}: StandingsTableProps) {
  useLocale();
  // Columns drop out by the table's own width (a narrow side pane, a phone), not the viewport's.
  const { ref: boxRef, width } = useElementSize<HTMLDivElement>();
  const [open, setOpen] = useState<string | null>(null);
  const [sort, setSort] = useState<Sort>(null);
  const board = preset === 'leaderboard';
  const all = columnsFor(preset, rows, eloLabel ?? tx('ELO'), sets, density === 'tv');
  const columns = all.filter((c) => (!c.min || width >= c.min) && (!c.max || width < c.max));
  // Hide columns nobody has data for (ELO off, no Buchholz).
  const visible = columns.filter(
    (c) => c.key !== 'elo' || board || rows.some((r) => r.elo != null),
  );
  // A hidden phone summary repeats wider columns, and a shown one already says what it covers.
  const covered = new Set(visible.flatMap((c) => c.covers ?? []));
  const shownKeys = visible.map((c) => c.key).join(' ');
  const measured = width > 0;
  useEffect(() => {
    if (measured) onColumns?.(shownKeys.split(' '));
  }, [onColumns, shownKeys, measured]);
  const hidden = all.filter((c) => !visible.includes(c) && !c.max && !covered.has(c.key));
  const hasDetail = (r: StandingRow) =>
    !board && (hidden.some((c) => c.get(r) != null) || !!r.note);
  const deciding =
    preset === 'mexicano' && !sort
      ? rows[0]?.rankedByAvg
        ? 'avg'
        : 'points'
      : preset === 'league' && !sort
        ? rows[0]?.rankedByAvg
          ? 'ppm'
          : 'leaguePoints'
        : undefined;
  // One bold column: the sorted one, else the one that decides the rank, else the main score.
  const strong = sort?.key ?? deciding ?? all.find((c) => c.score)?.key;
  const sorted = sort
    ? [...rows].sort((a, b) => {
        const col = all.find((c) => c.key === sort.key);
        const va = col?.get(a) ?? -Infinity;
        const vb = col?.get(b) ?? -Infinity;
        return sort.dir === 'desc' ? vb - va : va - vb;
      })
    : rows;
  const ranked = sorted.filter((r) => !r.removed);
  const toggle = (key: string) =>
    setSort((cur) =>
      !cur || cur.key !== key
        ? { key, dir: 'desc' }
        : cur.dir === 'desc'
          ? { key, dir: 'asc' }
          : null,
    );
  const colSpan = visible.length + 2;
  const narrow = width < 400;
  const legend =
    !board && density !== 'tv' && width < 520
      ? visible
          .filter((c) => c.title && c.title !== c.label)
          .map((c) => `${c.label} ${c.title}`)
          .join(' · ')
      : '';
  const fmt = (c: Column, r: StandingRow) => {
    if (c.text) return c.text(r);
    const v = c.get(r);
    if (v == null) return '—';
    const text = c.digits ? v.toFixed(c.digits) : String(v);
    return c.signed && v > 0 ? `+${text}` : text;
  };
  // A number column is as wide as its longest value or its header (plus the sort arrow), so the
  // name keeps the rest of the row.
  const chars = (c: Column) =>
    Math.max(c.label.length * 0.8 + 1.2, ...rows.map((r) => String(fmt(c, r)).length));
  return (
    <Stack gap="xs" ref={boxRef} className={classes.box}>
      <Table.ScrollContainer minWidth={0}>
        <Table
          verticalSpacing={density === 'compact' ? 'xs' : 'sm'}
          className={classes.table}
          data-density={density}
          data-narrow={narrow ? '' : undefined}
          data-cards={onSelect ? '' : undefined}
          // One type size for every name, from the longest one (StandingsTable.module.css), so the
          // column reads as one list instead of rows in different sizes.
          style={
            {
              '--len': Math.max(0, ...rows.map((r) => r.name.length)),
              '--part': Math.max(0, ...rows.flatMap((r) => nameParts(r.name).map((p) => p.length))),
            } as CSSProperties
          }
        >
          <Table.Thead>
            <Table.Tr>
              <Table.Th className={classes.rank}>#</Table.Th>
              <Table.Th className={classes.name}>{nameLabel ?? tx('Player')}</Table.Th>
              {visible.map((c) => {
                const active = sort?.key === c.key;
                return (
                  <Table.Th
                    key={c.key}
                    className={classes.num}
                    style={{ '--chars': chars(c) } as CSSProperties}
                    title={c.title}
                    aria-sort={
                      active ? (sort.dir === 'desc' ? 'descending' : 'ascending') : undefined
                    }
                    data-deciding={strong === c.key ? '' : undefined}
                  >
                    {board ? (
                      c.label
                    ) : (
                      <UnstyledButton
                        className={classes.sort}
                        onClick={() => toggle(c.key)}
                        aria-label={c.title ?? c.label}
                      >
                        {/* The arrow's slot sits before the label: the numbers are right-aligned,
                            so the label has to end where they do. */}
                        <span aria-hidden className={classes.arrow}>
                          {active
                            ? sort.dir === 'desc'
                              ? '↓'
                              : '↑'
                            : deciding === c.key
                              ? '↓'
                              : ''}
                        </span>
                        {c.label}
                      </UnstyledButton>
                    )}
                  </Table.Th>
                );
              })}
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {sorted.map((r) => {
              const i = ranked.indexOf(r);
              const expandable = hasDetail(r);
              const place = r.removed ? null : (r.rank ?? i + 1);
              return (
                <Fragment key={r.id}>
                  <Table.Tr
                    className={classes.row}
                    data-self={r.id === highlightId ? '' : undefined}
                    data-removed={r.removed ? '' : undefined}
                    data-unqualified={r.qualified === false && !r.removed ? '' : undefined}
                    data-open={expandable && open === r.id ? '' : undefined}
                    data-cut={!sort && qualifyCount && i === qualifyCount - 1 ? '' : undefined}
                  >
                    <Table.Td className={classes.rank}>
                      <span
                        className={classes.mark}
                        data-rank={
                          place != null && place <= highlightPlaces && !sort
                            ? place <= 3
                              ? place
                              : 'top'
                            : undefined
                        }
                      >
                        {place ?? '—'}
                      </span>
                    </Table.Td>
                    <Table.Td className={classes.name}>
                      <div className={classes.nameLine}>
                        {expandable ? (
                          <UnstyledButton
                            className={classes.toggle}
                            aria-expanded={open === r.id}
                            title={r.name}
                            onClick={() => setOpen(open === r.id ? null : r.id)}
                          >
                            <NameText name={r.name} withdrawn={r.withdrawn} />
                            <IconChevronDown
                              size={14}
                              className={classes.chevron}
                              data-open={open === r.id ? '' : undefined}
                              aria-hidden
                            />
                          </UnstyledButton>
                        ) : onSelect && !r.removed && !r.noCard ? (
                          // Where the name does not expand the row, it opens the player's card too.
                          <UnstyledButton
                            className={classes.toggle}
                            title={r.name}
                            onClick={() => onSelect(r)}
                          >
                            <NameText name={r.name} withdrawn={r.withdrawn} />
                          </UnstyledButton>
                        ) : (
                          <NameText name={r.name} withdrawn={r.withdrawn} />
                        )}
                        {onSelect && !r.removed && !r.noCard && (
                          <ActionIcon
                            size="sm"
                            variant="subtle"
                            aria-label={tx('Open profile for {name}', { name: r.name })}
                            onClick={() => onSelect(r)}
                          >
                            <IconId size={16} />
                          </ActionIcon>
                        )}
                        {r.qualified === false && !r.removed && (
                          <StatusBadge size="xs" variant="outline" tone="warning">
                            {tx('Below minimum')}
                          </StatusBadge>
                        )}
                        {r.removed && (
                          <StatusBadge size="xs" variant="outline">
                            {tx('Removed')}
                          </StatusBadge>
                        )}
                        {r.withdrawn && narrow && (
                          <Tooltip label={tx('Withdrawn')}>
                            <IconUserMinus
                              size={14}
                              color="var(--mantine-color-orange-6)"
                              aria-label={tx('Withdrawn')}
                              role="img"
                              style={{ flexShrink: 0 }}
                            />
                          </Tooltip>
                        )}
                        {r.withdrawn && !narrow && (
                          <StatusBadge size="xs" tone="warning">
                            {tx('Withdrawn')}
                          </StatusBadge>
                        )}
                      </div>
                    </Table.Td>
                    {visible.map((c) => (
                      <Table.Td
                        key={c.key}
                        className={classes.num}
                        data-deciding={strong === c.key ? '' : undefined}
                      >
                        {fmt(c, r)}
                      </Table.Td>
                    ))}
                  </Table.Tr>
                  {expandable && open === r.id && (
                    <Table.Tr
                      className={classes.detailRow}
                      data-self={r.id === highlightId ? '' : undefined}
                    >
                      <Table.Td colSpan={colSpan} className={classes.detail}>
                        <dl className={classes.stats}>
                          {hidden
                            .filter((c) => c.get(r) != null)
                            .map((c) => (
                              <div key={c.key}>
                                <dt>{c.title ?? c.label}</dt>
                                <dd>{fmt(c, r)}</dd>
                              </div>
                            ))}
                        </dl>
                        {r.note && (
                          <Text size="sm" c="dimmed" mt="xs">
                            {r.note}
                          </Text>
                        )}
                      </Table.Td>
                    </Table.Tr>
                  )}
                </Fragment>
              );
            })}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>
      {legend && (
        <Text size="xs" c="dimmed" data-testid="standings-legend">
          {legend}
        </Text>
      )}
      {rows.some((r) => r.qualified === false && !r.removed) && (
        <Text size="xs" c="dimmed" data-testid="standings-unqualified">
          {tx(
            'Below minimum: played fewer matches than the league minimum and ranked after the others.',
          )}
        </Text>
      )}
      {!!qualifyCount && qualifyCount < rows.length && (
        <Text size="xs" c="dimmed">
          {tx('Above the dashed line: top {n} qualify.', { n: qualifyCount })}
        </Text>
      )}
    </Stack>
  );
}

StandingsTable.Skeleton = function StandingsSkeleton() {
  return (
    <Stack gap={8} aria-busy="true" aria-label={tx('Loading')}>
      {[0, 1, 2, 3].map((i) => (
        <Skeleton key={i} height={28} />
      ))}
    </Stack>
  );
};
