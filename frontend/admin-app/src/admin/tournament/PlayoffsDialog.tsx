import { useEffect, useRef, useState, type ReactNode } from 'react';
import {
  Button,
  Checkbox,
  Group,
  Loader,
  NativeSelect,
  NumberInput,
  SegmentedControl,
  SimpleGrid,
  Stack,
  Switch,
  Text,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError, write } from '../../api';
import { PlayoffPreview } from '../../features/create/PlayoffPreview';
import { winnerOptions } from '../../features/create/rules';
import { t as tx, useLocale } from '../../i18n';
import type { RecommendedEntry } from '../../types';
import { FormActions, InfoHeading, Notice, ResponsiveSheet } from '../../ui';
import { StatusBadge } from '../../ui/StatusBadge';
import {
  emptyExternal,
  externalBody,
  externalNameError,
  ExternalsEditor,
  type External,
} from './ExternalsEditor';
import { PlayoffEstimate, type PlayoffFormat } from './PlayoffEstimate';
import { SeedList } from './SeedList';
import { entryName, orderBody, useSeedOrder, type SeedSide } from './seeding';
import { TeamComposer } from './TeamComposer';

type Side = 'oro' | 'plata' | 'out';
interface Candidates {
  rows: RecommendedEntry[];
  /** Places that advance unless the organizer says otherwise. */
  top: number;
}
interface Preview {
  standings_token: string;
  sides: SeedSide[];
}

const playoffPoints = (r: RecommendedEntry) => r.playoff_points ?? r.total_points ?? 0;
const pointsText = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(1));

/** Who can advance: the group tables, or the one table of a Mexicano or Dynamic League. */
async function loadCandidates(tid: string, prefix: 'gp' | 'mex'): Promise<Candidates> {
  if (prefix === 'gp') {
    const data = await api<{ recommended_participants: RecommendedEntry[]; top_per_group: number }>(
      `/tournaments/${tid}/gp/recommend-playoffs`,
    );
    return { rows: data.recommended_participants, top: data.top_per_group };
  }
  const data = await api<{ recommended_teams: RecommendedEntry[] }>(
    `/tournaments/${tid}/mex/recommend-playoffs?n_teams=10000`,
  );
  const rows = data.recommended_teams.filter((r) => !r.removed);
  return { rows, top: Math.min(4, rows.length - (rows.length % 2)) };
}

/**
 * Rows per table, best place first; a Mexicano has one table without a name. Withdrawn players are
 * listed but have no place to advance from.
 */
function byTable(rows: RecommendedEntry[]): [name: string, rows: RecommendedEntry[]][] {
  const tables = new Map<string, RecommendedEntry[]>();
  for (const r of rows) tables.set(r.group ?? '', [...(tables.get(r.group ?? '') ?? []), r]);
  return [...tables]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([name, list]) => [
      name,
      list.sort(
        (a, b) =>
          Number(!!a.withdrawn) - Number(!!b.withdrawn) ||
          (a.group_rank ?? 0) - (b.group_rank ?? 0),
      ),
    ]);
}

// "Start the play-offs" for every format with an earlier stage (groups, Mexicano, Dynamic League), in
// two steps.
// 1. Who plays: format, the places that advance, external participants.
// 2. Seeding: the order the server would use (POST /{prefix}/playoff-preview), which the organizer can
//    change. Then POST /{prefix}/start-playoffs with that order.
export function PlayoffsDialog({
  tid,
  title,
  prefix,
  fixedTeams = false,
  doubleElimination = false,
  preset,
  onClose,
}: {
  tid: string;
  title: string;
  prefix: 'gp' | 'mex' | 'pozo';
  /** Fixed teams (team mode): entries are already teams. */
  fixedTeams?: boolean;
  /** The tournament was created with double elimination: the preset format. */
  doubleElimination?: boolean;
  /**
   * Who plays is chosen already (a Pozo: whole courts, single elimination), so this opens at the
   * seeding. `body` is the request without the seed order; `onBack` returns to the choice.
   */
  preset?: { body: Record<string, unknown>; thirdPlace: boolean; onBack: () => void };
  onClose: () => void;
}) {
  useLocale();
  const client = useQueryClient();
  const [step, setStep] = useState<'players' | 'seeding'>(preset ? 'seeding' : 'players');
  const [format, setFormat] = useState<PlayoffFormat>(doubleElimination ? 'double' : 'single');
  const [thirdPlace, setThirdPlace] = useState(false);
  const [silverThird, setSilverThird] = useState(false);
  const [winners, setWinners] = useState(1);
  const [topValue, setTop] = useState<number | null>(null);
  const [chosen, setChosen] = useState<string[] | null>(null);
  const [cutoffValue, setCutoff] = useState<number | null>(null);
  const [assign, setAssign] = useState<Record<string, Side>>({});
  const [externals, setExternals] = useState<External[]>([]);
  const [draft, setDraft] = useState<External>(emptyExternal);
  const [teams, setTeams] = useState<string[][] | null>(null);

  // The next step starts at its top, for the eye and for the keyboard.
  const top = useRef<HTMLDivElement>(null);
  const firstStep = useRef(true);
  useEffect(() => {
    if (!firstStep.current) top.current?.focus();
    firstStep.current = false;
  }, [step]);

  const rec = useQuery({
    enabled: !preset,
    queryKey: ['admin', 'recommend', tid, prefix],
    retry: false,
    gcTime: 0,
    queryFn: () => loadCandidates(tid, prefix === 'gp' ? 'gp' : 'mex'),
  });
  const rows = rec.data?.rows ?? [];
  const tables = byTable(rows);
  const grouped = prefix === 'gp';
  const split = format === 'split';

  // Who advances: the top places of every table, until the organizer changes single players.
  const topN = topValue ?? rec.data?.top ?? 2;
  const placed = (n: number) =>
    tables.flatMap(([, list]) =>
      list
        .filter((r) => !r.withdrawn)
        .slice(0, n)
        .map((r) => r.player_id),
    );
  const selected = new Set(chosen ?? placed(topN));
  // Split: the better half of every table plays for Gold, unless moved one by one.
  const half = Math.max(
    1,
    ...tables.map(([, list]) => Math.ceil(list.filter((r) => !r.withdrawn).length / 2)),
  );
  // A single table is cut into whole pairs.
  const cutoff = cutoffValue ?? (grouped || fixedTeams ? half : half + (half % 2));
  const gold = new Set(placed(cutoff));
  const sideOf = (r: RecommendedEntry): Side =>
    r.withdrawn ? 'out' : (assign[r.player_id] ?? (gold.has(r.player_id) ? 'oro' : 'plata'));
  const sideIds = (side: Side) => rows.filter((r) => sideOf(r) === side).map((r) => r.player_id);
  const externalsOf = (side: 'oro' | 'plata') => externals.filter((e) => e.side === side);

  const advancing = rows.filter((r) => selected.has(r.player_id));
  const pool = advancing.map((r) => ({
    id: r.player_id,
    name: r.player,
    score: grouped ? (r.wins ?? 0) : playoffPoints(r),
  }));
  if (grouped) pool.push(...externals);
  // One table pairs neighbours, so the externals stand where their points put them, as on the server.
  else
    for (const e of [...externals].sort((a, b) => b.score - a.score)) {
      const at = pool.findIndex((p) => p.score < e.score);
      pool.splice(at < 0 ? pool.length : at, 0, e);
    }
  const poolIds = new Set(pool.map((p) => p.id));
  // A composed pair whose player no longer advances does not count.
  const composed =
    !split && teams ? teams.filter((t) => t.every((id) => id && poolIds.has(id))) : null;
  const toEntries = (people: number) => (fixedTeams ? people : Math.floor(people / 2));
  const goldPeople = sideIds('oro').length + externalsOf('oro').length;
  const silverPeople = sideIds('plata').length + externalsOf('plata').length;
  const entries = split ? toEntries(goldPeople) : (composed?.length ?? toEntries(pool.length));
  const silverEntries = toEntries(silverPeople);
  const choices = winnerOptions(entries);
  const winnersValue = choices.some((o) => o.value === winners) ? winners : 1;
  const thirdOn = preset ? preset.thirdPlace : thirdPlace && format !== 'double';

  // Everything that stops the next step, in words.
  const taken = rows.map((r) => r.player);
  const problems: string[] = [];
  if (split)
    for (const [label, people, count, third] of [
      [tx('Gold'), goldPeople, entries, thirdOn],
      [tx('Silver'), silverPeople, silverEntries, silverThird],
    ] as const) {
      if (!fixedTeams && people % 2)
        problems.push(
          tx('{bracket} bracket needs an even number of players to form teams.', {
            bracket: label,
          }),
        );
      else if (count < 2)
        problems.push(tx('{bracket} bracket needs at least 2 entries.', { bracket: label }));
      if (third && count < 4)
        problems.push(
          tx('{bracket} bracket needs at least 4 entries for a 3rd-place match.', {
            bracket: label,
          }),
        );
    }
  else {
    if (!composed && !fixedTeams && pool.length % 2)
      problems.push(
        tx('{n} players cannot form pairs. Add or remove one player.', { n: pool.length }),
      );
    else if (entries < 2) problems.push(tx('The play-offs need at least 2 entries.'));
    if (thirdOn && entries >= 2 && entries < 4)
      problems.push(tx('A third-place match needs at least 4 entries.'));
  }
  if (draft.name.trim())
    problems.push(
      tx('{name} is not added yet. Press the plus button or clear the field.', {
        name: draft.name.trim(),
      }),
    );
  const invalid =
    problems.length > 0 || externals.some((e) => externalNameError(e, externals, taken));

  const placement = grouped ? { external_placement: 'score' } : {};
  const body = preset
    ? preset.body
    : split
      ? {
          espejo_split: true,
          oro_player_ids: sideIds('oro'),
          plata_player_ids: sideIds('plata'),
          oro_extra_participants: externalsOf('oro').map(externalBody),
          plata_extra_participants: externalsOf('plata').map(externalBody),
          third_place: thirdOn,
          plata_third_place: silverThird,
          ...placement,
        }
      : {
          advancing_player_ids: advancing.map((r) => r.player_id),
          extra_participants: externals.map(externalBody),
          double_elimination: format === 'double',
          espejo: format === 'espejo',
          num_winners: format === 'single' ? winnersValue : 1,
          third_place: thirdOn,
          playoff_teams: composed,
          ...placement,
        };
  const bodyKey = JSON.stringify(body);
  const preview = useQuery({
    queryKey: ['admin', 'playoff-preview', tid, bodyKey],
    enabled: step === 'seeding',
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    queryFn: () => write<Preview>(`/tournaments/${tid}/${prefix}/playoff-preview`, body),
  });
  const token = preview.data?.standings_token;
  const order = useSeedOrder(preview.data?.sides, token && `${token} ${bodyKey}`);

  const start = useMutation({
    mutationFn: () =>
      write(`/tournaments/${tid}/${prefix}/start-playoffs`, {
        ...body,
        ...orderBody(order.sides ?? []),
        expected_standings: token,
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['admin', 'tournaments'] });
      notifications.show({ message: tx('Play-offs started'), color: 'green' });
      onClose();
    },
    onError: (error) => {
      // The results changed since the preview: show the seeding they give now.
      if (error instanceof ApiError && error.status === 409) {
        if (!preset) void rec.refetch();
        void preview.refetch();
      }
    },
    // Also after an error: the start may have worked although the answer got lost.
    onSettled: () => void client.invalidateQueries({ queryKey: ['admin', 'tournament', tid] }),
  });

  const tableBlocks = (control: (r: RecommendedEntry, label: ReactNode) => ReactNode) =>
    tables.map(([name, list]) => {
      const heading = grouped ? tx('Group {name}', { name }) : tx('Standings');
      return (
        <Stack key={name} gap={6} role="group" aria-label={heading}>
          {grouped && (
            <Text size="sm" fw={600}>
              {heading}
            </Text>
          )}
          {list.map((r, i) =>
            control(
              r,
              <Group gap={6}>
                <Text size="sm" c={r.withdrawn ? 'dimmed' : undefined}>
                  {r.group_rank ?? i + 1}. {r.player}
                </Text>
                <Text size="xs" c="dimmed">
                  {grouped
                    ? `${tx('Wins')}: ${r.wins ?? 0}`
                    : `${pointsText(playoffPoints(r))}${r.ranked_by_avg ? '*' : ''} ${tx('pts')}`}
                </Text>
                {r.withdrawn && (
                  <StatusBadge size="xs" variant="outline">
                    {tx('Withdrawn')}
                  </StatusBadge>
                )}
              </Group>,
            ),
          )}
        </Stack>
      );
    });
  const estimated = rows.some((r) => r.ranked_by_avg) && (
    <Text size="xs" c="dimmed">
      {tx('* Estimated points (players have played different numbers of matches)')}
    </Text>
  );
  const scores = rows.map((r) => (grouped ? (r.wins ?? 0) : playoffPoints(r)));
  const range = scores.length > 0 && {
    min: pointsText(Math.min(...scores)),
    max: pointsText(Math.max(...scores)),
  };

  const pairsHint =
    fixedTeams || composed
      ? null
      : grouped
        ? ` ${tx('Pairs are formed automatically: the player with most wins joins the one with fewest.')}`
        : ` ${tx('Pairs are formed automatically from neighbours in the table: 1 with 2, 3 with 4.')}`;
  const goldLabel = grouped ? tx('Top places per group to Gold') : tx('Top places to Gold');
  const topLabel = grouped
    ? tx('Top places per group that advance')
    : tx('Top places that advance');

  const playersStep = (
    <>
      <SegmentedControl
        size="xs"
        value={format}
        onChange={(v) => setFormat(v as PlayoffFormat)}
        aria-label={tx('Play-off format')}
        data={[
          { value: 'single', label: tx('Single elimination') },
          { value: 'double', label: tx('Double elimination') },
          { value: 'espejo', label: tx('Mirror (Espejo)') },
          { value: 'split', label: tx('Gold / Silver split') },
        ]}
      />
      {format === 'single' && (
        <NativeSelect
          label={tx('Winners')}
          data={choices.map((o) => ({ value: String(o.value), label: o.label }))}
          value={String(winnersValue)}
          onChange={(e) => setWinners(Number(e.currentTarget.value))}
        />
      )}
      {format !== 'double' && (
        <Switch
          label={split ? tx('Third-place match (Gold)') : tx('Third-place match')}
          checked={thirdPlace}
          onChange={(e) => setThirdPlace(e.currentTarget.checked)}
        />
      )}
      {split && (
        <Switch
          label={tx('Third-place match (Silver)')}
          checked={silverThird}
          onChange={(e) => setSilverThird(e.currentTarget.checked)}
        />
      )}
      {rec.isPending ? (
        <Loader size="sm" />
      ) : rec.error ? (
        <Notice tone="danger">{tx(rec.error.message)}</Notice>
      ) : split ? (
        <Stack data-testid="playoff-split">
          <InfoHeading title={goldLabel}>
            {grouped
              ? tx(
                  'Changing this resets every group: places 1 to N go to Gold, the rest to Silver.',
                )
              : tx('Changing this resets the list: places 1 to N go to Gold, the rest to Silver.')}
            {pairsHint}
          </InfoHeading>
          <NumberInput
            mt="calc(var(--mantine-spacing-xs) * -1)"
            aria-label={goldLabel}
            min={0}
            allowDecimal={false}
            value={cutoff}
            onChange={(v) => {
              setCutoff(Number(v) || 0);
              setAssign({});
            }}
          />
          {tableBlocks((r, label) => (
            <Group key={r.player_id} justify="space-between" gap="xs">
              {label}
              <SegmentedControl
                size="xs"
                disabled={r.withdrawn}
                aria-label={r.player}
                value={sideOf(r)}
                onChange={(v) => setAssign({ ...assign, [r.player_id]: v as Side })}
                data={[
                  { value: 'oro', label: tx('Gold') },
                  { value: 'plata', label: tx('Silver') },
                  { value: 'out', label: tx('Out') },
                ]}
              />
            </Group>
          ))}
          {estimated}
        </Stack>
      ) : (
        <Stack data-testid="playoff-candidates">
          <InfoHeading title={topLabel}>
            {tx('Changing this resets the selection below.')}
            {pairsHint}
          </InfoHeading>
          <NumberInput
            mt="calc(var(--mantine-spacing-xs) * -1)"
            aria-label={topLabel}
            min={0}
            max={Math.max(1, ...tables.map(([, list]) => list.length))}
            allowDecimal={false}
            value={topN}
            onChange={(v) => {
              setTop(Number(v) || 0);
              setChosen(null);
            }}
          />
          <SimpleGrid cols={{ base: 1, sm: grouped ? 2 : 1 }}>
            {tableBlocks((r, label) => (
              <Checkbox
                key={r.player_id}
                disabled={r.withdrawn}
                checked={selected.has(r.player_id)}
                onChange={(e) =>
                  setChosen(
                    e.currentTarget.checked
                      ? [...selected, r.player_id]
                      : [...selected].filter((id) => id !== r.player_id),
                  )
                }
                label={label}
              />
            ))}
          </SimpleGrid>
          {estimated}
        </Stack>
      )}
      <ExternalsEditor
        value={externals}
        onChange={setExternals}
        draft={draft}
        onDraft={setDraft}
        taken={taken}
        sides={split}
        scoreLabel={grouped ? tx('Score (group wins)') : tx('Score (points)')}
        help={
          <>
            {grouped
              ? tx(
                  'Add someone who did not play the groups. The score is compared with group wins: the participant is placed above the first player with fewer wins, and 0 means last. You can change the order in the next step.',
                )
              : tx(
                  'Add someone who did not play the earlier rounds. The participant is placed above the first player with fewer points, and 0 means last. You can change the order in the next step.',
                )}{' '}
            {range &&
              (grouped
                ? tx('Group wins now: {min} to {max}.', range)
                : tx('Points now: {min} to {max}.', range))}
          </>
        }
      />
      {!fixedTeams && !split && (
        <TeamComposer
          teams={teams}
          onChange={setTeams}
          pool={pool}
          description={tx('Choose each pair yourself instead of the automatic pairs.')}
        />
      )}
      {!rec.isPending &&
        problems.map((p) => (
          <Notice key={p} tone="warning" role="status">
            {p}
          </Notice>
        ))}
      <PlayoffEstimate
        format={format}
        entries={entries}
        winners={format === 'single' ? winnersValue : 1}
        thirdPlace={thirdOn}
        silver={split ? { entries: silverEntries, thirdPlace: silverThird } : undefined}
      />
      <FormActions sticky onCancel={onClose}>
        <Button disabled={invalid || !rec.data} onClick={() => setStep('seeding')}>
          {tx('Next: seeding')}
        </Button>
      </FormActions>
    </>
  );

  const seedingStep = (
    <>
      {order.discarded && (
        <Notice tone="warning">
          {tx(
            'The participants or results changed, so the seeding is back to the recommended order.',
          )}
        </Notice>
      )}
      {preview.isPending ? (
        <Loader size="sm" />
      ) : preview.error ? (
        <Notice tone="danger">{tx(preview.error.message)}</Notice>
      ) : (
        order.sides?.map((side) => {
          const label = side.side === 'main' ? '' : side.side === 'oro' ? tx('Gold') : tx('Silver');
          return (
            <Stack key={side.side} gap="xs">
              <Group justify="space-between">
                <Text fw={600}>{label}</Text>
                <PlayoffPreview
                  names={side.entries.map(entryName)}
                  format={format === 'split' ? 'single' : format}
                  winners={format === 'single' ? winnersValue : 1}
                  thirdPlace={side.side === 'plata' ? silverThird : thirdOn}
                  title={label}
                />
              </Group>
              <SeedList
                side={side}
                disabled={start.isPending}
                onChange={(next) => order.set(side.side, next)}
              />
            </Stack>
          );
        })
      )}
      <FormActions
        sticky
        onCancel={() => {
          start.reset();
          if (preset) preset.onBack();
          else setStep('players');
        }}
        cancelLabel={tx('Back')}
        cancelDisabled={start.isPending}
        start={
          order.changed ? (
            <Button variant="subtle" onClick={order.reset}>
              {tx('Reset to recommended order')}
            </Button>
          ) : undefined
        }
      >
        <Button
          disabled={!order.sides || preview.isFetching}
          loading={start.isPending}
          onClick={() => start.mutate()}
        >
          {tx('Start play-offs')}
        </Button>
      </FormActions>
    </>
  );

  return (
    <ResponsiveSheet opened onClose={onClose} title={title} size="lg">
      <Stack>
        <div ref={top} tabIndex={-1} style={{ outline: 'none' }}>
          {step === 'players' ? (
            <Text size="sm" fw={600}>
              {tx('Step 1 of 2: who plays')}
            </Text>
          ) : (
            <InfoHeading title={tx('Step 2 of 2: seeding')}>
              {prefix === 'pozo'
                ? tx(
                    'This is the recommended order: the order of the table. Change it if you like. You can still edit it until the first play-off result.',
                  )
                : grouped
                  ? tx(
                      'This is the recommended order: group place first, then wins, with players of one group kept apart in their first match. Change it if you like. You can still edit it until the first play-off result.',
                    )
                  : tx(
                      'This is the recommended order: by points, most first. Change it if you like. You can still edit it until the first play-off result.',
                    )}
            </InfoHeading>
          )}
        </div>
        {start.error && <Notice tone="danger">{tx(start.error.message)}</Notice>}
        {step === 'players' ? playersStep : seedingStep}
      </Stack>
    </ResponsiveSheet>
  );
}
