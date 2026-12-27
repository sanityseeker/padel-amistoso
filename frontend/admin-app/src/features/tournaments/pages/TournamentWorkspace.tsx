import { sportProps } from '../../../theme';
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Anchor,
  Badge,
  Box,
  Group,
  Paper,
  ScrollArea,
  SegmentedControl,
  Stack,
  Tabs,
  Text,
  Title,
} from '@mantine/core';
import { useLocalStorage, useMediaQuery } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useParams } from 'react-router-dom';
import {
  IconCopy,
  IconDeviceTv,
  IconDownload,
  IconListNumbers,
  IconPlayerStop,
  IconPin,
  IconRepeat,
  IconTrash,
  IconX,
  IconArrowBackUp,
  IconCheck,
  IconSettings,
  IconActivity,
  IconLayoutSidebarRightCollapse,
  IconLayoutSidebarRightExpand,
} from '@tabler/icons-react';
import { Button } from '@mantine/core';
import { t as tx, useLocale } from '../../../i18n';
import { api, ApiError, formatType, roundsTitle, write } from '../../../api';
import { PlayerCardModal, type CardSource, type CardStage } from '../../playercard';

// The organizer's own session opens a player's wider card (query keys under ['admin', ...]).
const adminCardSource: CardSource = { realm: 'admin', fetch: <T,>(path: string) => api<T>(path) };
import { ErrorState, Loading, useOverview } from '../../../components';
import { useAuth } from '../../../auth';
import { useDemoAccount } from '../../../useDemoAccount';
import { firstStepsKey, useDismissed } from '../../../firstSteps';
import { isMine } from '../../hub/model';
import { GhostPurgeField, purgeQuery, useGhostPurge } from '../GhostPurge';
import { closeItem, useOpenItems } from '../../switcher';
import { useItemActions } from '../../switcher/actions';
import { useViewState } from '../../switcher/viewState';
import { useRegisterWorkspace } from '../../switcher/workspace';
import { workspaceQuery } from '../../../admin/tournament/query';
import type { Ctx } from '../../../admin/tournament/scoring';
import { PlayerCodes } from '../../../admin/tournament/PlayerCodes';
import { TournamentNotes } from '../../../admin/settings/NotesPanel';
import { AnnouncementsPanel } from '../../../admin/tournament/AnnouncementsPanel';
import { latestRound } from '../../../admin/tournament/pairings';
import { ReviewQueue } from '../../../admin/tournament/ReviewQueue';
import { AdminScoreDialog, AdminScoreEntry } from '../../../admin/tournament/AdminScoreEntry';
import { CommentDialog, HistoryDrawer, MatchTools } from '../../../admin/tournament/MatchTools';
import { PairingsDialog } from '../../../admin/tournament/PairingsDialog';
import { SeedingDialog } from '../../../admin/tournament/SeedingDialog';
import { PlayoffsDialog } from '../../../admin/tournament/PlayoffsDialog';
import { ExportDialog } from '../../../admin/tournament/ExportDialog';
import { TournamentSettings, type SettingsTab } from '../../../admin/settings/TournamentSettings';
import {
  allMatches,
  historyOnly,
  matchDecider,
  pageMatches,
  reviewItems,
  type ScorePayload,
} from '../../../admin/tournament/scoring';
import { useRecordScore, useReviewActions } from '../../../admin/tournament/useScoreActions';
import { useRevealMatch } from '../../outbox/reveal';
import { useOutboxItems } from '../../outbox/useOutbox';
import type { LeagueRound, Match } from '../../../types';
import {
  CloseRoundDialog,
  LeagueRoundPanel,
  PostponeButton,
  RegenerateDialog,
  RoundWindowDialog,
} from '../league/LeaguePanels';
import { isLeague, leagueScoreLock, leagueShape, withLeagueDecider } from '../league/model';
import {
  ActionBar,
  ActionBarSpacer,
  ConfirmAction,
  EmptyState,
  ResponsiveSheet,
  StatusBadge,
  StepList,
  type Step,
} from '../../../ui';
import { PaymentsPanel, useAdminPayments } from '../../../admin/settings/PaymentsPanel';
import { MatchList } from '../MatchList';
import { ActivityList } from '../../../shell/ActivityList';
import { StandingsTable, groupHighlight } from '../StandingsTable';
import { TieBreakInfo } from '../TieBreakInfo';
import { toStandingRows } from '../adapters';
import { Bracket } from '../Bracket';
import { formatRoundLabel } from '../../../roundLabel';
import { PhaseStepper, type PhaseKind } from '../PhaseStepper';
import { RoundBar } from '../RoundBar';
import { NextStepButton, WorkspaceHeader, type MenuEntry, type NextStep } from '../WorkspaceHeader';
import classes from '../Workspace.module.css';
import { Notice } from '../../../ui/Notice';
import { GroupHighlightInput } from '../../../admin/tournament/GroupHighlightInput';
import { EndDialog } from '../../pozo/EndDialog';
import { FinalPlaces } from '../../pozo/FinalPlaces';
import { Ladder } from '../../pozo/Ladder';
import { LadderStandings } from '../../pozo/LadderStandings';
import { asPozo } from '../../pozo/model';
import { useLadderSteps } from '../../pozo/steps';

// Read-only match lists never score; one function keeps their memoized rows stable.
const ignoreScore = () => undefined;

// Opens the first pending match's Score button (or the given match's) once the editor has closed.
function focusScoreAction(matchId: string, next: boolean) {
  window.requestAnimationFrame(() =>
    window.requestAnimationFrame(() => {
      const selector = next
        ? '[data-testid="match-row"]:not([data-status="completed"]) [data-score-action]'
        : `[data-match-id="${CSS.escape(matchId)}"] [data-score-action]`;
      document.querySelector<HTMLElement>(selector)?.focus();
    }),
  );
}

interface MatchScope {
  filter: string;
  round?: string;
  /** What a match's round chip value is: its number (Mexicano rounds) or its label (play-offs). */
  roundKey: (m: Match) => string;
  group?: string;
  groupOf: Map<string, string>;
  /** Matches whose unsent score needs a decision: listed under "To play" whatever their status. */
  stuck?: ReadonlySet<string>;
}

const visibleMatches = (matches: Match[], scope: MatchScope) =>
  matches.filter(
    (m) =>
      (scope.filter === 'all' ||
        (scope.filter === 'completed'
          ? m.status === 'completed'
          : m.status !== 'completed' || !!scope.stuck?.has(m.id))) &&
      (!scope.round || scope.round === 'all' || scope.roundKey(m) === scope.round) &&
      (!scope.group || scope.groupOf.get(m.id) === scope.group),
  );

type Dialog =
  | { kind: 'confirm'; title: string; action: string; body?: unknown; color?: string }
  | { kind: 'pairings'; title: string }
  | { kind: 'playoffs'; title: string }
  | { kind: 'seeding' }
  | { kind: 'pozo-end' }
  | { kind: 'export' }
  | { kind: 'activity' }
  | { kind: 'settings'; tab?: SettingsTab }
  | { kind: 'delete' }
  | { kind: 'league-window' | 'league-close' | 'league-regenerate'; round: LeagueRound };

// One workspace per tournament id: switching tournaments remounts it, so editors and filters never
// leak from one event into the next, and the remembered view for the new one is restored.
export function TournamentWorkspace() {
  const { id = '' } = useParams();
  return <Workspace key={id} id={id} />;
}

function Workspace({ id }: { id: string }) {
  useLocale();
  const navigate = useNavigate();
  const client = useQueryClient();
  const items = useOpenItems();
  const itemActions = useItemActions();
  const { user } = useAuth();
  const demo = useDemoAccount();
  const ownEvents = useOverview().tournaments.data;
  const [stepsHidden, hideSteps] = useDismissed(firstStepsKey('organizer', user?.username ?? ''));
  // One request: status, the phase's matches, settings, the list entry and the caller's rights.
  const query = useQuery(workspaceQuery(id));
  const page = query.data;
  // The server sends the list entry to editors only, so a signed-in non-editor sees "not found", as
  // when the overview list left the tournament out.
  const tournament = page?.access.canEdit ? page.tournament : null;
  const prefix = page?.prefix ?? 'po';
  const missing = query.error instanceof ApiError && query.error.status === 404;
  const phone = !!useMediaQuery('(max-width: 767px)', false, { getInitialValueInEffect: false });
  const panes = !!useMediaQuery('(min-width: 62em)', false, { getInitialValueInEffect: false });
  // `inline` edits happen inside the match row on desktop; phones and the review queue use a sheet or dialog.
  const [editing, setEditing] = useState<{
    id: string;
    purpose: 'record' | 'resolve';
    from: 'list' | 'review';
  } | null>(null);
  const [dialog, setDialog] = useState<Dialog | null>(() =>
    new URLSearchParams(window.location.search).get('settings') === 'payments'
      ? { kind: 'settings', tab: 'payments' }
      : null,
  );
  const [commentFor, setCommentFor] = useState<Match | null>(null);
  const [historyFor, setHistoryFor] = useState<Match | null>(null);
  // Owners and admins only: the API restricts delete, community moves, ELO recalculation and
  // co-editor management to them (`_require_owner_or_admin`). Co-editors get `canEdit` only.
  const isOwnerOrAdmin = !!page?.access.isOwnerOrAdmin;
  const canEdit = !!page?.access.canEdit;
  // Only editors see payments; the request never goes out for anyone else.
  const payments = useAdminPayments(`/tournaments/${id}`, canEdit);
  const showPayments =
    canEdit &&
    !!payments.data &&
    (payments.data.settings.fee_cents > 0 || payments.data.rows.length > 0);
  const wide = !!useMediaQuery('(min-width: 88em)', false, { getInitialValueInEffect: false });
  // A Mexicano that ended without play-offs lists its round history, read-only.
  const history = !!page && historyOnly(page);
  const playoffCtx = !!page && !page.groupStage && page.path === 'playoffs' && !history;
  const standingGroups = page?.data.standings ?? page?.groups?.standings;
  const hasStandings = !!page && (!!page.status.leaderboard || !!standingGroups);
  const pageReviews = page && canEdit ? reviewItems(pageMatches(page), page.settings) : [];
  // Review exists while there is something in it, and stays while it is open: resolving the last item
  // shows "Nothing to review." instead of switching tabs under the organizer.
  const [keepReview, setKeepReview] = useState(false);
  // Matches view in the play-offs: the live stage, or the earlier one (group stage / Mexicano
  // rounds), which is read-only.
  const [stage, setStage] = useState<'now' | 'earlier'>('now');
  const [earlierGroup, setEarlierGroup] = useState<string>('all');
  // A tap on a standings row opens that player's card (organizer session for the wider scope).
  const [cardFor, setCardFor] = useState<{ id: string; stage: CardStage } | null>(null);
  const closeCard = useCallback(() => setCardFor(null), []);
  const hasReview = !!page && canEdit && (pageReviews.length > 0 || keepReview);
  const firstView = 'matches';
  const allowed = [
    'matches',
    ...(hasStandings ? ['standings'] : []),
    ...(playoffCtx ? ['bracket'] : []),
    ...(hasReview ? ['review'] : []),
    ...(canEdit ? ['players'] : []),
    ...(showPayments ? ['payments'] : []),
    ...(canEdit ? ['announcements'] : []),
    ...(canEdit ? ['notes'] : []),
  ];
  const view = useViewState(
    id,
    !!page && (!canEdit || !payments.isPending),
    allowed,
    page?.status.phase === 'finished' ? 'all' : undefined,
  );
  const tab = view.state.view;
  useEffect(() => setKeepReview(tab === 'review'), [tab]);
  const filter = view.state.filter;
  const setTab = (value: string | null) => view.patch({ view: value ?? firstView });
  const setFilter = (value: string) => view.patch({ filter: value }, { replace: true });
  const filterRef = useRef<HTMLDivElement | null>(null);
  const standingsRef = useRef<HTMLDivElement | null>(null);
  const record = useRecordScore(id, page?.ctx ?? 'mex');
  const unsent = useOutboxItems('admin');
  // "Next to score" passes over matches whose score waits to be sent.
  const hasUnsent = (matchId: string) => unsent.some((i) => i.tid === id && i.matchId === matchId);
  const saved = useRef(false);
  const closeEditor = (matchId: string) => {
    const afterSave = saved.current;
    saved.current = false;
    setEditing(null);
    focusScoreAction(matchId, afterSave);
  };
  const review = useReviewActions(id);
  // Stable match-row callbacks: the rows are memoized, so a live refresh re-renders only the rows
  // whose match changed. (`mutate` is stable and always uses the latest options.)
  const recordMutate = record.mutate;
  const scoreFromList = useCallback(
    (m: Match) => setEditing({ id: m.id, purpose: 'record', from: 'list' }),
    [],
  );
  const quickSave = useCallback(
    (m: Match, payload: ScorePayload) => {
      void recordMutate({ match: m, payload });
      focusScoreAction(m.id, true);
    },
    [recordMutate],
  );
  const totalPoints = page?.status.total_points_per_match ?? 0;
  const quick = useMemo(
    () => (phone ? undefined : { totalPoints, onSave: quickSave }),
    [phone, totalPoints, quickSave],
  );
  // Mexicano League: an unplayed match of the open (published) round can be postponed; a postponed
  // one goes back while its round is still open.
  const leagueRounds = page?.status.mode === 'league' ? page.status.round_info : undefined;
  const postponable = useMemo(() => {
    const open = new Set(
      (leagueRounds ?? []).filter((r) => r.status === 'published').map((r) => r.round_number),
    );
    return (m: Match) => m.status !== 'completed' && !m.score && open.has(m.round_number ?? 0);
  }, [leagueRounds]);
  // A draft round's matches cannot be scored until the round is published.
  const scoreLock = useMemo(() => leagueScoreLock(leagueRounds), [leagueRounds]);
  const renderMenu = useCallback(
    (m: Match) => (
      <>
        {leagueRounds && postponable(m) && <PostponeButton tid={id} match={m} />}
        <MatchTools match={m} onComment={setCommentFor} onHistory={setHistoryFor} />
      </>
    ),
    [id, leagueRounds, postponable],
  );
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ['admin', 'tournament', id] });
    void client.invalidateQueries({ queryKey: ['admin', 'tournaments'] });
  };
  const advance = useMutation({
    mutationFn: () => {
      if (dialog?.kind !== 'confirm') throw new Error('Nothing to confirm');
      return write(`/tournaments/${id}/${prefix}/${dialog.action}`, dialog.body);
    },
    onSuccess: () => {
      setDialog(null);
      refresh();
      notifications.show({ message: tx('Tournament updated'), color: 'green' });
    },
  });
  // One-tap steps: no confirm, because reopening the rounds is the undo. Ending the rounds offers it
  // as an Undo button in the toast.
  const direct = useMutation({
    mutationFn: ({ action }: { action: string; message: string; undo?: boolean }) =>
      write(`/tournaments/${id}/${prefix}/${action}`),
    onSuccess: (_data, { message, undo }) => {
      const toastId = `step-${Date.now()}`;
      notifications.show({
        id: toastId,
        color: 'green',
        autoClose: undo ? 8000 : 4000,
        message: undo ? (
          <Group justify="space-between" wrap="nowrap" gap="md">
            <Text size="sm">{message}</Text>
            <Button
              size="compact-md"
              variant="white"
              onClick={() => {
                notifications.hide(toastId);
                write(`/tournaments/${id}/${prefix}/undo-end`)
                  .catch((e: Error) => notifications.show({ message: tx(e.message), color: 'red' }))
                  .finally(refresh);
              }}
            >
              {tx('Undo')}
            </Button>
          </Group>
        ) : (
          message
        ),
      });
    },
    onError: (error: Error) =>
      notifications.show({ message: tx(error.message), color: 'red', autoClose: 6000 }),
    onSettled: refresh,
  });
  const ghostPurge = useGhostPurge(dialog?.kind === 'delete' ? id : undefined);
  const remove = useMutation({
    mutationFn: () =>
      write(`/tournaments/${id}${purgeQuery(ghostPurge.purge)}`, undefined, 'DELETE'),
    onSuccess: () => {
      closeItem(id);
      void client.invalidateQueries({ queryKey: ['admin', 'tournaments'] });
      navigate('/admin');
    },
  });
  // A tournament that is gone, or no longer editable, disappears from the open-tournament chips.
  const gone = missing || (!!page && !page.access.canEdit);
  useEffect(() => {
    if (gone) closeItem(id);
  }, [gone, id]);

  const loaded = query.data;
  const league = isLeague(loaded?.status);
  // League matches with a player flagged "can't play" carry a client-side mark for their badge.
  const affectedKey = (loaded?.status.affected_match_ids ?? []).join(',');
  const loadedMatches = useMemo(() => {
    const list = loaded ? pageMatches(loaded) : [];
    if (!affectedKey) return list;
    const affected = new Set(affectedKey.split(','));
    return list.map((m) => (affected.has(m.id) ? { ...m, player_unavailable: true } : m));
  }, [loaded, affectedKey]);
  const loadedPending = loadedMatches.filter(
    (m) => m.status !== 'completed' && m.team1.length && m.team2.length,
  );
  const confirmDialog = (
    title: string,
    action: string,
    body?: unknown,
    color?: string,
  ): Dialog => ({
    kind: 'confirm',
    title,
    action,
    body,
    color,
  });

  // The one next step the phase allows. The header button, the phone action bar, the palette and the
  // keyboard shortcut all open the same dialog; the button is disabled while matches are pending.
  const openDialog = (next: Dialog) => {
    // Score toasts (with Undo) would sit over the title of the dialog.
    notifications.clean();
    setDialog(next);
  };
  const nextAction = ((): Omit<NextStep, 'disabledReason'> | null => {
    if (!loaded || !canEdit || loaded.status.phase === 'finished') return null;
    const { status, data, groupStage } = loaded;
    if (prefix === 'mex' && status.phase === 'mexicano') {
      if (status.mexicano_ended)
        return {
          label: tx('Start play-offs'),
          onClick: () => openDialog({ kind: 'playoffs', title: tx('Start the play-offs?') }),
        };
      // League: draft a round, publish it, close it; then the next one.
      const latest = league ? (status.current_round_info ?? null) : undefined;
      if (latest?.status === 'draft')
        return {
          label: tx('Publish round {round}', { round: latest.round_number }),
          onClick: () => {
            advance.reset();
            openDialog(
              confirmDialog(
                tx('Publish round {round}?', { round: latest.round_number }),
                `rounds/${latest.round_number}/publish`,
              ),
            );
          },
        };
      if (latest?.status === 'published')
        return {
          label: tx('Close round {round}', { round: latest.round_number }),
          onClick: () => openDialog({ kind: 'league-close', round: latest }),
        };
      if (league && (!status.num_rounds || (status.current_round ?? 0) < status.num_rounds))
        return {
          label: tx('Draft round {round}', { round: (status.current_round ?? 0) + 1 }),
          onClick: () =>
            openDialog({
              kind: 'pairings',
              title: tx('Draft round {round}', { round: (status.current_round ?? 0) + 1 }),
            }),
        };
      if (!status.num_rounds || (status.current_round ?? 0) < status.num_rounds)
        return {
          label: status.current_round ? tx('Next round') : tx('Start first round'),
          onClick: () =>
            openDialog({
              kind: 'pairings',
              title: tx(
                status.current_round ? 'Generate the next round?' : 'Start the first round?',
              ),
            }),
        };
      return {
        label: tx('End rounds'),
        onClick: () => direct.mutate({ action: 'end', message: tx('Rounds ended'), undo: true }),
      };
    }
    if (groupStage)
      return data.has_more_rounds
        ? {
            label: tx('Next group round'),
            onClick: () =>
              direct.mutate({
                action: 'next-group-round',
                message: tx('Next group round generated'),
              }),
          }
        : {
            label: tx('Start play-offs'),
            onClick: () => openDialog({ kind: 'playoffs', title: tx('Start the play-offs?') }),
          };
    return null;
  })();
  const ladderSteps = useLadderSteps(id, loaded, {
    canEdit,
    pending: loadedPending.length,
    disputed: loadedMatches.some((m) => m.disputed),
    onEnd: () => openDialog({ kind: 'pozo-end' }),
    onUndoEnd: () => direct.mutate({ action: 'undo-end', message: tx('Rounds reopened') }),
    onRound: () => view.patch({ round: undefined }, { replace: true }),
  });
  // League rounds never wait for every score: unplayed matches are resolved when the round closes.
  const disabledReason = league
    ? undefined
    : loadedPending.length
      ? loadedPending.length === 1
        ? tx('1 match still to play')
        : tx('{n} matches still to play', { n: loadedPending.length })
      : undefined;
  const next: NextStep | null =
    ladderSteps.next ?? (nextAction ? { ...nextAction, disabledReason } : null);

  const selectedId = view.state.selectedMatchId;
  const mexRounds = prefix === 'mex' && loaded?.status.phase === 'mexicano';
  // Chips narrow the list by round: Mexicano rounds by number, play-off rounds by label.
  // A running Pozo shows one round as courts, the current one unless another is picked.
  const ladder = prefix === 'pozo' && loaded?.status.phase === 'rounds';
  const numbered = mexRounds || ladder;
  const roundKey = (m: Match) => (numbered ? String(m.round_number) : m.round_label);
  const roundValues = numbered
    ? []
    : [...new Set(loadedMatches.map((m) => m.round_label).filter(Boolean))];
  const round =
    view.state.round && (numbered || roundValues.includes(view.state.round))
      ? view.state.round
      : undefined;
  const currentRound = loaded?.status.current_round ?? 0;
  const ladderRound = Math.min(Number(round) || currentRound, currentRound);
  // Group filter (group stage only): the group chips in the match list and the standings share it.
  const groupOf = new Map<string, string>();
  if (loaded?.groupStage && loaded.data.matches && !Array.isArray(loaded.data.matches))
    for (const [name, list] of Object.entries(loaded.data.matches))
      for (const m of list) groupOf.set(m.id, name);
  const groupNames = Object.keys(standingGroups ?? {});
  const group =
    loaded?.groupStage && groupNames.includes(view.state.group ?? '')
      ? view.state.group
      : undefined;
  const stuck = new Set(
    unsent.filter((i) => i.tid === id && i.state !== 'pending').map((i) => i.matchId),
  );
  const scope: MatchScope = {
    filter: ladder ? 'all' : filter,
    round: ladder ? String(ladderRound) : round,
    roundKey,
    group,
    groupOf,
    stuck,
  };
  const visibleIds = (loaded ? visibleMatches(loadedMatches, scope) : []).map((m) => m.id);
  const scoreMatch = (matchId: string | undefined) => {
    if (!matchId || !canEdit) return;
    const target = loadedMatches.find((m) => m.id === matchId);
    if (target && scoreLock?.(target)) return;
    setEditing({ id: matchId, purpose: 'record', from: 'list' });
  };
  useRevealMatch(!!page && (!canEdit || !payments.isPending), (matchId) => {
    const found = loadedMatches.find((m) => m.id === matchId);
    if (!found) return;
    setStage('now');
    // One patch: a second one in the same tick would drop the first.
    view.patch(
      {
        view: firstView,
        filter: 'all',
        group: undefined,
        round: ladder ? String(found.round_number) : undefined,
        selectedMatchId: matchId,
      },
      { replace: true },
    );
  });
  useRegisterWorkspace(
    {
      tid: id,
      name: tournament?.name ?? id,
      canEdit,
      nextRoundLabel: next?.label ?? null,
      reviewCount: loaded && canEdit ? reviewItems(loadedMatches, loaded.settings).length : 0,
      hasPending: loadedPending.length > 0,
    },
    {
      nextRound: () => {
        if (next && !next.disabledReason) next.onClick();
      },
      scoreNext: () => {
        setTab(firstView);
        // One patch: a second one in the same tick would drop the first.
        view.patch({ filter: 'pending', round: undefined }, { replace: true });
        scoreMatch(loadedPending.find((m) => !hasUnsent(m.id))?.id);
      },
      scoreSelected: () => scoreMatch(selectedId ?? visibleIds[0]),
      moveSelection: (delta) => {
        if (!visibleIds.length) return;
        const at = selectedId ? visibleIds.indexOf(selectedId) : -1;
        const target = visibleIds[Math.min(visibleIds.length - 1, Math.max(0, at + delta))]!;
        view.patch({ selectedMatchId: target });
        document
          .querySelector(`[data-match-id="${CSS.escape(target)}"]`)
          ?.scrollIntoView?.({ block: 'nearest' });
      },
      focusMatch: (matchId) => {
        const found = loadedMatches.find((m) => m.id === matchId);
        view.patch({
          view: firstView,
          filter: 'all',
          selectedMatchId: matchId,
          ...(ladder && found ? { round: String(found.round_number) } : {}),
        });
        window.setTimeout(
          () =>
            document
              .querySelector(`[data-match-id="${CSS.escape(matchId)}"]`)
              ?.scrollIntoView?.({ block: 'center' }),
          60,
        );
      },
      focusFilter: () => {
        setTab(firstView);
        window.setTimeout(
          () => filterRef.current?.querySelector<HTMLInputElement>('input:checked')?.focus(),
          30,
        );
      },
      showView: (value) => setTab(value === 'matches' ? firstView : value),
    },
  );
  const twoPane = panes && hasStandings;
  // Desktop only: the standings column can be hidden to give the match cards the full width.
  const [standingsHidden, setStandingsHidden] = useLocalStorage<boolean>({
    key: 'amistoso-standings-hidden',
    defaultValue: false,
    getInitialValueInEffect: false,
  });
  const showStandingsPane = twoPane && !standingsHidden;
  // Asking for the standings (tab, shortcut or deep link) brings the pane back.
  useEffect(() => {
    if (twoPane && standingsHidden && tab === 'standings') setStandingsHidden(false);
  }, [twoPane, standingsHidden, tab, setStandingsHidden]);
  // Focus the pane when entering standings, including on an initial deep link. Refreshes must not
  // steal focus from a control inside the pane.
  useEffect(() => {
    if (showStandingsPane && tab === 'standings' && standingsRef.current) {
      standingsRef.current.scrollIntoView?.({ block: 'nearest' });
      standingsRef.current.focus({ preventScroll: true });
    }
  }, [showStandingsPane, tab]);

  if (query.isPending) return <Loading />;
  // A failed refetch keeps the page: the data on screen is still usable.
  if (query.error && !missing && !query.data)
    return <ErrorState error={query.error} retry={() => void query.refetch()} />;
  if (!tournament || !query.data)
    return (
      <EmptyState title={tx('Tournament not found')}>
        {tx('It may have been removed or you may not have access.')}
      </EmptyState>
    );
  const { status, data } = query.data;
  // A pending league match inherits the league's third-set decider.
  const settings = withLeagueDecider(query.data.settings, status.league_config);
  const shape = leagueShape(status.league_config);
  const leagueInfo = status.round_info ?? [];
  // The round the chips point at, else the latest one.
  const chosenRound = league
    ? (leagueInfo.find((r) => String(r.round_number) === round) ??
      status.current_round_info ??
      null)
    : null;
  // Round history is listed with the round formatting but cannot be edited from a finished event.
  const roundsCtx: Ctx = prefix === 'pozo' ? 'pozo' : 'mex';
  const ctx = history ? roundsCtx : query.data.ctx;
  const matches = loadedMatches;
  const visible = visibleMatches(matches, scope);
  const reviews = pageReviews;
  const editingMatch = editing ? matches.find((m) => m.id === editing.id) : undefined;
  const canClear =
    status.phase !== 'finished' && !(ctx === 'gp-group' && status.phase !== 'groups');
  // A Pozo clears only results of the latest round, while the rounds run.
  const canClearMatch = (m: Match) =>
    canClear &&
    (ctx !== 'pozo' || (m.round_number === status.current_round && !asPozo(status).rounds_ended));
  const done = matches.filter((m) => m.status === 'completed').length;
  const scoreable = canEdit && !history;
  const openItem = items.find((i) => i.id === id && i.kind === 'tournament');
  const itemRef = {
    id,
    kind: 'tournament' as const,
    name: tournament.name,
    pinned: openItem?.pinned,
  };
  const sitOutRound = Number(round && round !== 'all' ? round : status.current_round);
  const sitOuts = mexRounds ? status.sit_outs?.[sitOutRound - 1] : undefined;

  const menu: MenuEntry[] = [
    {
      key: 'tv',
      label: tx('TV view'),
      icon: <IconDeviceTv size={16} />,
      href: `/tv/${id}`,
      // Its own window, so the admin tab stays where it is (a second click reuses the same window).
      target: `amistoso-tv-${id}`,
    },
    {
      key: 'copy',
      label: tx('Copy public link'),
      icon: <IconCopy size={16} />,
      onClick: () => void itemActions.copyLink(itemRef),
    },
    ...(prefix === 'pozo'
      ? []
      : [
          {
            key: 'export',
            label: tx('Export results'),
            icon: <IconDownload size={16} />,
            onClick: () => setDialog({ kind: 'export' as const }),
          },
        ]),
    ...(wide
      ? []
      : [
          {
            key: 'activity',
            label: tx('Recent activity'),
            icon: <IconActivity size={16} />,
            onClick: () => setDialog({ kind: 'activity' as const }),
          },
        ]),
    // Pozo events cannot be repeated or exported yet.
    ...(canEdit && !demo && prefix !== 'pozo'
      ? [
          {
            key: 'repeat',
            label: tx('Repeat event'),
            icon: <IconRepeat size={16} />,
            onClick: () =>
              navigate(
                `/admin/new?repeat=${encodeURIComponent(id)}&type=${tournament.league ? 'league' : tournament.type}`,
              ),
          },
        ]
      : []),
    ...(canEdit
      ? [
          {
            key: 'settings',
            label: tx('Settings'),
            icon: <IconSettings size={16} />,
            onClick: () => setDialog({ kind: 'settings' }),
          },
        ]
      : []),
    {
      key: 'pin',
      label: openItem?.pinned ? tx('Unpin') : tx('Pin'),
      icon: <IconPin size={16} />,
      divider: true,
      onClick: () => itemActions.togglePin(itemRef),
    },
    {
      key: 'close',
      label: tx('Close tab'),
      icon: <IconX size={16} />,
      onClick: () => itemActions.close(itemRef),
    },
  ];
  if (canEdit && prefix === 'mex' && status.phase === 'mexicano') {
    if (status.mexicano_ended)
      menu.push(
        {
          key: 'undo-end',
          label: tx('Undo end of rounds'),
          icon: <IconArrowBackUp size={16} />,
          divider: true,
          onClick: () => direct.mutate({ action: 'undo-end', message: tx('Rounds reopened') }),
        },
        {
          key: 'finish',
          label: tx('Finish tournament'),
          icon: <IconCheck size={16} />,
          onClick: () => {
            advance.reset();
            setDialog(confirmDialog(tx('Finish this tournament?'), 'finish'));
          },
        },
      );
    else if (status.current_round)
      menu.push({
        key: 'end',
        label: tx('End rounds'),
        icon: <IconPlayerStop size={16} />,
        divider: true,
        onClick: () => direct.mutate({ action: 'end', message: tx('Rounds ended'), undo: true }),
      });
  }
  menu.push(...ladderSteps.menu);
  // Rotating pairs: the organizer may stop the groups early instead of playing every round.
  if (
    canEdit &&
    query.data.groupStage &&
    data.has_more_rounds &&
    status.phase === 'groups' &&
    !disabledReason
  )
    menu.push({
      key: 'start-playoffs',
      label: tx('Start play-offs'),
      icon: <IconListNumbers size={16} />,
      divider: true,
      onClick: () => openDialog({ kind: 'playoffs', title: tx('Start the play-offs?') }),
    });
  // Until the first play-off result.
  const editSeeding =
    canEdit && status.seeding_editable ? () => openDialog({ kind: 'seeding' }) : undefined;
  if (editSeeding)
    menu.push({
      key: 'seeding',
      label: tx('Edit seeding'),
      icon: <IconListNumbers size={16} />,
      divider: true,
      onClick: editSeeding,
    });
  if (isOwnerOrAdmin)
    menu.push({
      key: 'delete',
      label: tx('Delete tournament'),
      icon: <IconTrash size={16} />,
      color: 'red',
      divider: true,
      onClick: () => {
        remove.reset();
        setDialog({ kind: 'delete' });
      },
    });

  const roundText = status.current_round
    ? status.num_rounds
      ? tx('Round {round} of {total}', { round: status.current_round, total: status.num_rounds })
      : tx('Round {round}', { round: status.current_round })
    : null;
  const type = tournament.type as PhaseKind;
  const phaseBar =
    ladder && currentRound ? (
      <RoundBar
        all={false}
        rounds={currentRound}
        current={currentRound}
        value={String(ladderRound)}
        onChange={(value) =>
          view.patch({ round: value === String(currentRound) ? undefined : value })
        }
      />
    ) : mexRounds ? (
      <RoundBar
        rounds={status.current_round ?? 0}
        current={status.current_round ?? 0}
        league={league ? leagueInfo : undefined}
        value={round ?? 'all'}
        // A chosen round shows all of its matches: its results are what the chip is for.
        onChange={(value) =>
          view.patch(value === 'all' ? { round: undefined } : { round: value, filter: 'all' })
        }
      />
    ) : (
      <PhaseStepper type={type} phase={status.phase} />
    );

  const phaseNote = ((): string | null => {
    if (prefix === 'pozo') {
      if (status.phase === 'finished')
        return history ? tx('Tournament finished from the standings (no play-offs).') : null;
      return ladder && asPozo(status).rounds_ended
        ? tx('Rounds ended. Start the play-offs or finish the tournament.')
        : null;
    }
    if (prefix !== 'mex') return null;
    if (status.phase === 'finished')
      return history
        ? league
          ? tx('Tournament finished from the league standings (no play-offs).')
          : tx('Tournament finished from the Mexicano standings (no play-offs).')
        : tx('Tournament finished after the play-offs.');
    if (status.phase !== 'mexicano') return null;
    if (status.mexicano_ended)
      return league
        ? tx('League rounds ended. Start the play-offs or finish the tournament.')
        : tx('Mexicano rounds ended. Start the play-offs or finish the tournament.');
    if (
      status.num_rounds &&
      (status.current_round ?? 0) >= status.num_rounds &&
      !loadedPending.length
    )
      return league
        ? tx('All league rounds are complete. Ready for the play-offs.')
        : tx('All Mexicano rounds are complete. Ready for the play-offs.');
    return null;
  })();

  const emptyTitle = ((): { title: string; text: string } => {
    if (mexRounds && !status.current_round)
      return {
        title: tx('No round yet'),
        text: league
          ? tx('Draft the first round to see its matches here.')
          : tx('Start the first round to see its matches here.'),
      };
    if (!matches.length)
      return {
        title: tx('No matches yet'),
        text: tx('Matches appear here once they are generated.'),
      };
    if (filter === 'pending' && !group && !round)
      return {
        title: tx('Every point is in.'),
        text:
          next && status.phase !== 'finished'
            ? tx('Switch the filter to see completed matches, or generate the next step.')
            : tx('Switch the filter to see completed matches.'),
      };
    return {
      title: tx('No matches to show'),
      text: tx('Switch the filter, round or group to see other matches.'),
    };
  })();

  const pendingIn = (list: Match[]) =>
    list.filter((m) => m.status !== 'completed' && m.team1.length && m.team2.length).length;
  // After "Save and next": the next pending match after this one, wrapping to the first.
  const nextToScore = (currentId: string): Match | undefined => {
    const pending = matches.filter(
      (m) =>
        m.id !== currentId &&
        m.status !== 'completed' &&
        m.team1.length &&
        m.team2.length &&
        !m.walkover &&
        !hasUnsent(m.id) &&
        !scoreLock?.(m),
    );
    const at = matches.findIndex((m) => m.id === currentId);
    return pending.find((m) => matches.indexOf(m) > at) ?? pending[0];
  };

  // The stage the play-offs left behind stays readable: the group matches, or the Mexicano rounds.
  const earlierGroups =
    playoffCtx && loaded?.groups?.matches && !Array.isArray(loaded.groups.matches)
      ? loaded.groups.matches
      : null;
  const earlierRounds =
    playoffCtx && !earlierGroups && loaded?.rounds ? allMatches(loaded.rounds) : [];
  const earlierName = earlierGroups
    ? tx('Group stage')
    : prefix === 'pozo'
      ? tx('Ladder rounds')
      : roundsTitle(league);
  const earlierAll = earlierGroups ? Object.values(earlierGroups).flat() : earlierRounds;
  const hasEarlier = earlierAll.length > 0;
  const stageSwitch = hasEarlier && (
    <SegmentedControl
      size="xs"
      value={stage}
      onChange={(value) => setStage(value as 'now' | 'earlier')}
      aria-label={tx('Stage')}
      data-testid="stage-switch"
      data={[
        { value: 'now', label: tx('Play-offs') },
        { value: 'earlier', label: earlierName },
      ]}
    />
  );
  const earlierNames = earlierGroups ? Object.keys(earlierGroups) : [];
  const earlierShown =
    earlierGroups && earlierGroup !== 'all' && earlierGroups[earlierGroup]
      ? earlierGroups[earlierGroup]
      : earlierAll;
  // Both stages share one header shape, so the stage switch keeps its place and size at the right.
  const paneHeader = (title: string, controls?: ReactNode) => (
    <Group justify="space-between">
      <Title order={3}>{title}</Title>
      {/* Wrapped controls stay at the right edge, at their own size. */}
      <Group gap="xs" justify="flex-end" ml="auto" miw={0} maw="100%">
        {controls}
        {stageSwitch}
      </Group>
    </Group>
  );
  const earlierPane = (
    <Stack gap="sm" data-testid="earlier-stage-matches">
      {paneHeader(earlierName)}
      {earlierNames.length > 1 && (
        <ScrollArea type="never" scrollbars="x">
          <SegmentedControl
            size="xs"
            value={earlierGroup}
            onChange={setEarlierGroup}
            aria-label={tx('Group')}
            data={[
              { value: 'all', label: tx('All groups') },
              ...earlierNames.map((name) => ({ value: name, label: name })),
            ]}
          />
        </ScrollArea>
      )}
      <MatchList
        matches={earlierShown}
        ctx={earlierGroups ? 'gp-group' : roundsCtx}
        courts={status.assign_courts !== false}
        settings={settings}
        canEdit={false}
        onScore={ignoreScore}
      />
    </Stack>
  );

  // Until the organizer has finished one event, the steps of the first one lead the matches.
  const firstEvent =
    canEdit &&
    !stepsHidden &&
    !!ownEvents &&
    !ownEvents.some((t) => t.phase === 'finished' && isMine(t, user)) &&
    status.phase !== 'finished';
  const firstEventSteps: Step[] = [
    { id: 'created', label: tx('Tournament created'), done: true },
    {
      id: 'start',
      label: tx('Start round 1'),
      // Group and play-off formats create their matches at once.
      done: !!status.current_round || matches.length > 0,
    },
    {
      id: 'score',
      label: tx('Save the first score'),
      done: done > 0 || earlierAll.some((m) => m.status === 'completed'),
    },
    {
      id: 'finish',
      label: tx('Finish the tournament'),
      done: false,
      // The page's main button starts the other steps. Finishing sits in the menu, so it is offered
      // here once the Mexicano rounds have ended and no play-offs have started.
      action:
        prefix === 'mex' && status.phase === 'mexicano' && status.mexicano_ended ? (
          <Button
            variant="light"
            onClick={() => {
              advance.reset();
              openDialog(confirmDialog(tx('Finish this tournament?'), 'finish'));
            }}
          >
            {tx('Finish tournament')}
          </Button>
        ) : undefined,
    },
  ];

  // Standings pane switch of a wide screen.
  const standingsToggle = twoPane && (
    <Button
      size="compact-sm"
      variant="subtle"
      color="gray"
      leftSection={
        showStandingsPane ? (
          <IconLayoutSidebarRightCollapse size={16} />
        ) : (
          <IconLayoutSidebarRightExpand size={16} />
        )
      }
      aria-expanded={showStandingsPane}
      aria-controls="standings-pane"
      data-testid="standings-toggle"
      onClick={() => {
        if (showStandingsPane && tab === 'standings') setTab(firstView);
        setStandingsHidden(showStandingsPane);
      }}
    >
      {showStandingsPane ? tx('Hide standings') : tx('Show standings')}
    </Button>
  );
  const steps = firstEvent && (
    <StepList title={tx('First steps')} steps={firstEventSteps} onDismiss={hideSteps}>
      <Group gap="md">
        <Anchor component="button" type="button" size="sm" py={4} onClick={() => setTab('players')}>
          {tx('Give players their codes')}
        </Anchor>
        <Anchor
          component="button"
          type="button"
          size="sm"
          py={4}
          onClick={() => void itemActions.copyLink(itemRef)}
        >
          {tx('Copy public link')}
        </Anchor>
      </Group>
    </StepList>
  );
  const scoreEditor = (m: Match) => (
    <AdminScoreEntry
      key={`${m.id}-record`}
      surface="inline"
      tid={id}
      match={m}
      ctx={ctx}
      settings={settings}
      shape={shape}
      totalPoints={status.total_points_per_match ?? 0}
      purpose="record"
      canClear={canClearMatch(m)}
      onClose={() => closeEditor(m.id)}
      onSubmit={(payload, expected) => {
        saved.current = true;
        void record.mutate({ match: m, payload, expected });
      }}
    />
  );
  const inlineEditingId = editing && !phone && editing.from === 'list' ? editing.id : null;
  // The courts come first: the first steps would push them off a phone's screen.
  const ladderPane = (
    <Stack gap="sm">
      {!currentRound && steps}
      <Ladder
        tid={id}
        page={query.data}
        round={ladderRound}
        matches={visible}
        settings={settings}
        canEdit={scoreable}
        selectedId={selectedId}
        editingId={inlineEditingId}
        onScore={scoreFromList}
        renderEditor={scoreEditor}
        onComment={setCommentFor}
        onHistory={setHistoryFor}
        onReview={() => setTab('review')}
        quick={phone ? undefined : { totalPoints: 0, onSave: quickSave, noLevel: true }}
        controls={standingsToggle}
      />
      {!!currentRound && steps}
    </Stack>
  );
  const nowPane = (
    <Stack gap="sm">
      {steps}
      {paneHeader(
        tx('Match centre'),
        <>
          <SegmentedControl
            ref={filterRef}
            value={filter}
            onChange={setFilter}
            data={[
              { value: 'pending', label: tx('To play') },
              { value: 'completed', label: tx('Completed') },
              { value: 'all', label: tx('All matches') },
            ]}
          />
          {standingsToggle}
        </>,
      )}
      {loaded?.groupStage && groupNames.length > 1 && (
        <ScrollArea type="never" scrollbars="x">
          <SegmentedControl
            size="xs"
            value={group ?? 'all'}
            onChange={(value) =>
              view.patch({ group: value === 'all' ? undefined : value }, { replace: true })
            }
            aria-label={tx('Group (matches left)')}
            data={[
              { value: 'all', label: tx('All groups') },
              ...groupNames.map((name) => {
                const left = pendingIn(matches.filter((m) => groupOf.get(m.id) === name));
                return { value: name, label: left ? `${name} (${left})` : name };
              }),
            ]}
          />
        </ScrollArea>
      )}
      {playoffCtx && !phone && roundValues.length > 1 && (
        <ScrollArea type="never" scrollbars="x">
          <SegmentedControl
            size="xs"
            value={round ?? 'all'}
            onChange={(value) =>
              view.patch(value === 'all' ? { round: undefined } : { round: value, filter: 'all' })
            }
            aria-label={tx('Round', { context: 'knockout' })}
            data={[
              { value: 'all', label: tx('All') },
              ...roundValues.map((label) => ({ value: label, label: formatRoundLabel(label) })),
            ]}
          />
        </ScrollArea>
      )}
      {league && mexRounds && canEdit && (
        <LeagueRoundPanel
          tid={id}
          status={status}
          matches={matches}
          round={chosenRound}
          onEditWindow={(r) => setDialog({ kind: 'league-window', round: r })}
          onClose={(r) => setDialog({ kind: 'league-close', round: r })}
          onRegenerate={(r) => setDialog({ kind: 'league-regenerate', round: r })}
        />
      )}
      {!league && !!sitOuts?.length && (
        <Text size="sm" c="dimmed">
          {tx('Sitting out: {names}', { names: sitOuts.join(', ') })}
        </Text>
      )}
      {!visible.length ? (
        <EmptyState title={emptyTitle.title}>{emptyTitle.text}</EmptyState>
      ) : (
        <MatchList
          tid={id}
          matches={visible}
          ctx={ctx}
          courts={status.assign_courts !== false}
          settings={settings}
          canEdit={scoreable}
          selectedId={selectedId}
          editingId={inlineEditingId}
          onScore={scoreFromList}
          quick={quick}
          scoreLock={scoreLock}
          renderMenu={renderMenu}
          renderEditor={scoreEditor}
        />
      )}
    </Stack>
  );
  const matchesPane = ladder
    ? ladderPane
    : hasEarlier && stage === 'earlier'
      ? earlierPane
      : nowPane;

  const standingsGroup = groupNames.includes(view.state.group ?? '')
    ? view.state.group!
    : groupNames[0];
  // After the group stage the results stay readable here: standings and every group match.
  const readOnlyGroupMatches =
    !data.standings && loaded?.groups?.matches && !Array.isArray(loaded.groups.matches)
      ? (loaded.groups.matches[standingsGroup ?? ''] ?? [])
      : [];
  // Team events name the column "Team", as the TV page does.
  const nameLabel = Object.keys(status.team_roster ?? {}).length ? tx('Team') : undefined;
  const standingsPane =
    prefix === 'pozo' ? (
      <LadderStandings
        status={asPozo(status)}
        onSelect={(playerId) => setCardFor({ id: playerId, stage: 'rounds' })}
      />
    ) : status.leaderboard ? (
      <Stack gap="xs">
        <StandingsTable
          rows={toStandingRows(status.leaderboard)}
          preset={league ? 'league' : 'mexicano'}
          nameLabel={nameLabel}
          onSelect={(row) => setCardFor({ id: row.id, stage: 'rounds' })}
        />
        {league && <TieBreakInfo rule={status.tie_rule} sets />}
      </Stack>
    ) : standingGroups ? (
      <Stack gap="md">
        {groupNames.length > 1 && (
          <ScrollArea type="never" scrollbars="x">
            <SegmentedControl
              value={standingsGroup}
              onChange={(value) => view.patch({ group: value }, { replace: true })}
              aria-label={tx('Group')}
              data={groupNames.map((name) => ({
                value: name,
                label: tx('Group {name}', { name }),
              }))}
            />
          </ScrollArea>
        )}
        {standingsGroup && (
          <Stack gap="xs">
            <Title order={2}>{tx('Group {name}', { name: standingsGroup })}</Title>
            <StandingsTable
              rows={toStandingRows(standingGroups[standingsGroup] ?? [])}
              preset="group"
              density="compact"
              nameLabel={nameLabel}
              highlightPlaces={groupHighlight(settings, standingsGroup)}
              sets={settings.score_mode['gp-group'] === 'sets'}
              onSelect={(row) => setCardFor({ id: row.id, stage: 'group' })}
            />
            <TieBreakInfo
              rule={status.tie_rule}
              sets={
                settings.score_mode['gp-group'] === 'sets' ||
                (standingGroups[standingsGroup] ?? []).some((r) => r.sets_won || r.sets_lost)
              }
            />
            {canEdit && (
              <GroupHighlightInput
                key={standingsGroup}
                tid={id}
                group={standingsGroup}
                value={groupHighlight(settings, standingsGroup)}
              />
            )}
          </Stack>
        )}
        {readOnlyGroupMatches.length > 0 && (
          <Stack gap="xs">
            <Text variant="eyebrow">{tx('Group matches')}</Text>
            <MatchList
              matches={readOnlyGroupMatches}
              ctx="gp-group"
              courts={status.assign_courts !== false}
              settings={settings}
              canEdit={false}
              onScore={ignoreScore}
            />
          </Stack>
        )}
      </Stack>
    ) : null;

  return (
    <Stack
      gap={0}
      pb={phone && next ? (next.disabledReason ? 96 : 72) : 0}
      {...sportProps(tournament.sport)}
    >
      <WorkspaceHeader
        name={tournament.name}
        eyebrow={`${formatType(tournament.type, tournament.league)} · ${tournament.sport === 'padel' ? tx('Padel') : tx('Tennis')} · ${tournament.club_name || tournament.community_name}`}
        phase={status.phase}
        phaseBar={phaseBar}
        roundText={roundText}
        played={status.stage_played ?? done}
        total={status.stage_total ?? matches.length}
        reviewCount={reviews.length}
        onReview={() => setTab('review')}
        next={next}
        menu={menu}
        phone={phone}
        champion={status.champion}
      />
      {phaseNote && (
        <Notice mb="md" data-testid="phase-note">
          {phaseNote}
        </Notice>
      )}
      {prefix === 'pozo' && status.phase === 'finished' && (
        <Box mb="md">
          <FinalPlaces status={asPozo(status)} />
        </Box>
      )}
      <Tabs value={twoPane && tab === 'standings' ? 'matches' : tab} onChange={setTab}>
        <Tabs.List mb="md">
          {twoPane ? (
            <Tabs.Tab value="matches">{tx('Overview')}</Tabs.Tab>
          ) : (
            <>
              <Tabs.Tab value="matches">{ladder ? tx('Courts') : tx('Matches')}</Tabs.Tab>
              {hasStandings && <Tabs.Tab value="standings">{tx('Standings')}</Tabs.Tab>}
            </>
          )}
          {playoffCtx && <Tabs.Tab value="bracket">{tx('Bracket')}</Tabs.Tab>}
          {hasReview && (
            <Tabs.Tab
              value="review"
              rightSection={
                reviews.length ? (
                  <Badge
                    size="sm"
                    circle
                    color="red"
                    aria-label={tx('{n} to review', { n: reviews.length })}
                  >
                    {reviews.length}
                  </Badge>
                ) : undefined
              }
            >
              {tx('Review')}
            </Tabs.Tab>
          )}
          {canEdit && <Tabs.Tab value="players">{tx('Players')}</Tabs.Tab>}
          {showPayments && (
            <Tabs.Tab
              value="payments"
              rightSection={
                payments.data && payments.data.summary.reported > 0 ? (
                  <StatusBadge
                    size="sm"
                    circle
                    tone="warning"
                    aria-label={tx('{n} to confirm', { n: payments.data.summary.reported })}
                  >
                    {payments.data.summary.reported}
                  </StatusBadge>
                ) : undefined
              }
            >
              {tx('Payments')}
            </Tabs.Tab>
          )}
          {canEdit && <Tabs.Tab value="announcements">{tx('Announcements')}</Tabs.Tab>}
          {canEdit && <Tabs.Tab value="notes">{tx('Notes')}</Tabs.Tab>}
        </Tabs.List>
        {!twoPane && <Tabs.Panel value="matches">{matchesPane}</Tabs.Panel>}
        {!twoPane && hasStandings && <Tabs.Panel value="standings">{standingsPane}</Tabs.Panel>}
        {playoffCtx && (
          <Tabs.Panel value="bracket">
            <Stack gap="md">
              {editSeeding && (
                <Group>
                  <Button
                    variant="default"
                    leftSection={<IconListNumbers size={16} />}
                    onClick={editSeeding}
                  >
                    {tx('Edit seeding')}
                  </Button>
                </Group>
              )}
              <Bracket matches={matches} settings={settings} tid={id} prefix={prefix} />
            </Stack>
          </Tabs.Panel>
        )}
        {hasReview && (
          <Tabs.Panel value="review">
            <ReviewQueue
              tid={id}
              items={reviews}
              courts={status.assign_courts !== false}
              ctx={ctx}
              settings={settings}
              onOverride={(m, purpose) => setEditing({ id: m.id, purpose, from: 'review' })}
            />
          </Tabs.Panel>
        )}
        {canEdit && (
          <Tabs.Panel value="players">
            <PlayerCodes
              tid={id}
              name={tournament.name}
              withdrawals={{
                list: status.withdrawals ?? [],
                unavailable: status.withdraw_unavailable_ids ?? [],
                phase: status.phase,
                // Formats with rounds withdraw from the play-offs only.
                canWithdraw: (prefix !== 'mex' && prefix !== 'pozo') || status.phase === 'playoffs',
              }}
              roster={{
                prefix,
                phase: status.phase,
                groups: loaded?.groupStage ? groupNames : [],
                teams:
                  prefix === 'pozo' && Object.keys(status.team_roster ?? {}).length
                    ? {
                        members: status.team_roster!,
                        names: Object.fromEntries(
                          (status.players ?? []).map((p) => [p.id, p.name]),
                        ),
                      }
                    : undefined,
              }}
            />
          </Tabs.Panel>
        )}
        {showPayments && (
          <Tabs.Panel value="payments">
            <PaymentsPanel base={`/tournaments/${id}`} scope="tournament" />
          </Tabs.Panel>
        )}
        {canEdit && (
          <Tabs.Panel value="announcements">
            <AnnouncementsPanel tid={id} announcements={settings.announcements ?? []} />
          </Tabs.Panel>
        )}
        {canEdit && (
          <Tabs.Panel value="notes">
            <TournamentNotes tid={id} />
          </Tabs.Panel>
        )}
      </Tabs>
      {twoPane && (tab === 'matches' || tab === 'standings') && (
        <div className={classes.panes} data-standings={showStandingsPane ? undefined : 'hidden'}>
          <div>{matchesPane}</div>
          {showStandingsPane && (
            <Paper
              id="standings-pane"
              ref={standingsRef}
              tabIndex={-1}
              p="md"
              className={classes.standingsPane}
              aria-label={tx('Standings')}
              data-testid="standings-pane"
            >
              {standingsPane}
            </Paper>
          )}
        </div>
      )}
      <PlayerCardModal
        tid={id}
        playerId={cardFor?.id ?? null}
        stage={cardFor?.stage}
        onClose={closeCard}
        autoClose={false}
        source={adminCardSource}
      />
      {phone && next && (
        <>
          <ActionBarSpacer />
          <ActionBar data-testid="action-bar">
            <NextStepButton step={next} full />
          </ActionBar>
        </>
      )}
      {editing && editingMatch && (phone || editing.from === 'review') && (
        <AdminScoreDialog
          key={`${editing.id}-${editing.purpose}`}
          tid={id}
          match={editingMatch}
          ctx={ctx}
          settings={settings}
          shape={shape}
          totalPoints={status.total_points_per_match ?? 0}
          purpose={editing.purpose}
          canClear={canClearMatch(editingMatch)}
          onClose={() => setEditing(null)}
          onNext={
            phone && editing.purpose === 'record' && nextToScore(editing.id)
              ? () => {
                  const target = nextToScore(editing.id);
                  setEditing(
                    target ? { id: target.id, purpose: 'record', from: editing.from } : null,
                  );
                }
              : undefined
          }
          onSubmit={(payload, expected) =>
            editing.purpose === 'resolve'
              ? review.resolve(
                  editingMatch,
                  payload.kind === 'sets'
                    ? { chosen: 'custom', sets: payload.sets }
                    : { chosen: 'custom', score1: payload.score[0], score2: payload.score[1] },
                )
              : void record.mutate({ match: editingMatch, payload, expected })
          }
        />
      )}
      {commentFor && (
        <CommentDialog tid={id} match={commentFor} onClose={() => setCommentFor(null)} />
      )}
      {historyFor && (
        <HistoryDrawer tid={id} match={historyFor} onClose={() => setHistoryFor(null)} />
      )}
      {dialog?.kind === 'pairings' && (
        <PairingsDialog
          tid={id}
          title={dialog.title}
          players={status.players ?? []}
          sitOutCount={league ? 0 : (status.sit_out_count ?? 0)}
          missedGames={status.missed_games}
          partnerBalance={status.partner_balance_weight ?? 1}
          teamMode={!!status.team_mode}
          skillGap={status.skill_gap ?? null}
          ratings={Object.fromEntries(
            (status.leaderboard ?? []).map((r) => [
              r.player_id,
              { avg: r.avg_points ?? 0, total: r.total_points ?? 0 },
            ]),
          )}
          previousRound={latestRound(loadedMatches)}
          league={
            league
              ? {
                  round: (status.current_round ?? 0) + 1,
                  flags: status.league_flags?.next ?? {},
                }
              : undefined
          }
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'league-window' && (
        <RoundWindowDialog tid={id} round={dialog.round} onClose={() => setDialog(null)} />
      )}
      {dialog?.kind === 'league-close' && (
        <CloseRoundDialog
          tid={id}
          round={dialog.round}
          matches={matches}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'league-regenerate' && (
        <RegenerateDialog
          tid={id}
          round={dialog.round}
          status={status}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'playoffs' &&
        (prefix === 'gp' || prefix === 'mex') &&
        status.phase !== 'playoffs' &&
        status.phase !== 'finished' && (
          <PlayoffsDialog
            tid={id}
            title={dialog.title}
            prefix={prefix}
            fixedTeams={!!status.team_mode}
            doubleElimination={prefix === 'gp' && !!status.double_elimination}
            onClose={() => setDialog(null)}
          />
        )}
      {dialog?.kind === 'pozo-end' && canEdit && ladder && (
        <EndDialog
          tid={id}
          status={asPozo(status)}
          settings={settings}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'seeding' && canEdit && (
        <SeedingDialog
          tid={id}
          prefix={prefix}
          editable={!!status.seeding_editable}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'settings' && canEdit && (
        <TournamentSettings
          tournament={tournament}
          status={status}
          settings={settings}
          prefix={prefix}
          isOwnerOrAdmin={isOwnerOrAdmin}
          initialTab={dialog.tab}
          onOpenPayments={() => {
            setDialog(null);
            setTab('payments');
          }}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'activity' && (
        <ResponsiveSheet opened onClose={() => setDialog(null)} title={tx('Recent activity')}>
          <ActivityList matches={matches} decider={(m) => matchDecider(m, settings)} />
        </ResponsiveSheet>
      )}
      {dialog?.kind === 'export' && (
        <ExportDialog
          tid={id}
          name={tournament.name}
          prefix={prefix}
          onClose={() => setDialog(null)}
        />
      )}
      <ConfirmAction
        opened={dialog?.kind === 'confirm' || (dialog?.kind === 'delete' && isOwnerOrAdmin)}
        title={
          dialog?.kind === 'confirm'
            ? dialog.title
            : dialog?.kind === 'delete'
              ? tx('Delete tournament')
              : undefined
        }
        description={
          dialog?.kind === 'delete' ? (
            <>
              {tx('Delete «{name}»? This cannot be undone.', { name: tournament.name })}
              <GhostPurgeField
                ghosts={ghostPurge.ghosts}
                purge={ghostPurge.purge}
                onChange={ghostPurge.setPurge}
              />
            </>
          ) : (
            tx('This updates the tournament and its public view.')
          )
        }
        confirmLabel={dialog?.kind === 'delete' ? tx('Delete') : undefined}
        color={dialog?.kind === 'delete' ? 'red' : undefined}
        error={dialog?.kind === 'delete' ? remove.error : advance.error}
        loading={dialog?.kind === 'delete' ? remove.isPending : advance.isPending}
        onConfirm={() => (dialog?.kind === 'delete' ? remove.mutate() : advance.mutate())}
        onClose={() => setDialog(null)}
      />
    </Stack>
  );
}

// Kept so the router, the dock prefetch and older imports keep one entry point.
export const TournamentPage = TournamentWorkspace;
