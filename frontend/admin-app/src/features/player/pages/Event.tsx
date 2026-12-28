import { Button, Group, Paper, Stack, Text, Title } from '@mantine/core';
import { IconExternalLink, IconInfoCircle, IconMessage } from '@tabler/icons-react';
import { useCallback, useEffect, useState } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import { t as tx, useLocale } from '../../../i18n';
import { formatType, roundsTitle } from '../../../api';
import { ErrorState, Loading } from '../../../components';
import { eventUrl } from '../../../player/api';
import {
  MatchCard,
  MatchListFrame,
  StandingsTable,
  TieBreakInfo,
  groupHighlight,
  toPlayerMatchView,
  toStandingRows,
} from '../../tournaments';
import { EmptyState, EventWhen, PageHeader, PageLink, StatusBadge } from '../../../ui';
import { PlayedList, resultOf } from '../components/PlayedList';
import { HubPushToggle } from '../components/PushToggle';
import { playedPath, TournamentPath, useTournamentPath } from '../components/TournamentPath';
import { sportProps } from '../../../theme';
import { phaseText } from '../components/ActiveTournaments';
import { usePlayerSpace } from '../context';
import { EntryPaymentBlock, EntryPaymentStatus } from '../payments';
import type { PathRound, PlayerMatch } from '../../../player/types';
import type { TournamentStatus } from '../../../types';
import { useEventData, usesCourts } from '../eventData';
import { EventSelfIds } from '../EventSelfIds';
import { MatchActions } from '../MatchActions';
import { useRevealMatch } from '../../outbox/reveal';
import { useOutboxItems } from '../../outbox/useOutbox';
import { LeagueRoundCard } from '../LeagueRoundCard';
import { FinalPlaces } from '../../pozo/FinalPlaces';
import { LadderStandings } from '../../pozo/LadderStandings';
import { entryOf, asPozo } from '../../pozo/model';
import { currentLadderMatch, hasPozoNow, PozoNow } from '../../pozo/PozoNow';
import { MatchContacts, useMatchContacts } from '../MatchContacts';
import { Notice } from '../../../ui/Notice';
import {
  ANNOUNCEMENTS_ANCHOR,
  Announcements,
  INFO_ANCHOR,
  newestAnnouncementAt,
  OrganizerInfo,
} from '../../public/OrganizerNotes';
import { markAnnouncementsSeen } from '../../public/announcementSeen';
import { PlayerCardModal, playerCardSource, type CardStage } from '../../playercard';
import { useOpenState } from '../../tv/TvSection';
import { HubSection } from '../components/HubSection';

// One event, in the order a player needs it: one status banner, your next match (score, confirm,
// correct, escalate), later matches and the notification switch, then your path, played matches and
// the standings.
// Live refresh comes from LiveUpdates (it follows this tournament's stream).
export default function Event() {
  const { kind = '', id = '' } = useParams();
  // Keyed by event: another event starts with fresh per-event state.
  return <EventView key={`${kind}:${id}`} kind={kind} id={id} />;
}

function EventView({ kind, id }: { kind: string; id: string }) {
  useLocale();
  const { space, liveEntries, liveLoading } = usePlayerSpace();
  const entry =
    liveEntries.find((e) => e.entity_type === kind && e.entity_id === id) ??
    space.entries.find((e) => e.entity_type === kind && e.entity_id === id);
  const tournament = entry?.entity_type === 'tournament' && !entry.entity_deleted;
  const event = useEventData(tournament ? entry : undefined);
  const unsent = useOutboxItems('player');
  // The Hub card links to `#info`: scroll there once the organizer's section is on the page.
  const { hash } = useLocation();
  const hasInfo = !!event.data?.tv.custom_info_text?.trim();
  const newest = newestAnnouncementAt(event.data?.tv);
  // A tap on a standings row opens that player's card: their record and every match in this event.
  const [cardId, setCardId] = useState<string | null>(null);
  const [cardStage, setCardStage] = useState<CardStage | null>(null);
  // A tap on a name in a match opens that player's card on the whole event.
  const openPlayer = useCallback((pid: string) => {
    setCardStage(null);
    setCardId(pid);
  }, []);
  const closeCard = useCallback(() => setCardId(null), []);
  // Every section but Up next folds away; the choice is remembered per tournament.
  const sections = useOpenState(id, 'padel-hub-sections');
  const { open: openSection } = sections;
  useEffect(() => {
    // A link to a folded section opens it.
    if (hash === `#${INFO_ANCHOR}` && hasInfo) {
      openSection('info');
      document.getElementById(INFO_ANCHOR)?.scrollIntoView({ block: 'start' });
    }
    if (hash === `#${ANNOUNCEMENTS_ANCHOR}` && newest) {
      openSection('announcements');
      document.getElementById(ANNOUNCEMENTS_ANCHOR)?.scrollIntoView({ block: 'start' });
    }
  }, [hash, hasInfo, newest]);
  // Opening the event page shows every announcement: the Hub card stops calling them new.
  useEffect(() => {
    if (tournament && newest) markAnnouncementsSeen(id, newest);
  }, [tournament, id, newest]);
  const ranked =
    tournament &&
    (entry.tournament_type === 'group_playoff' ||
      entry.tournament_type === 'mexicano' ||
      entry.tournament_type === 'pozo');
  const pozo = tournament && entry.tournament_type === 'pozo';
  // One request: the summary card draws it, the Played rows take each round's rank from it.
  const path = useTournamentPath(ranked ? entry : undefined);
  // Contacts the other players shared, for the matches still to play (Up next and Later).
  const schedule = event.data?.schedule;
  const upcoming = schedule
    ? [...(schedule.now ? [schedule.now] : []), ...schedule.waiting, ...schedule.next]
    : [];
  const contacts = useMatchContacts(
    tournament ? entry.entity_id : undefined,
    event.token,
    upcoming.map((m) => m.id),
  );

  // Of the sections with score actions, only Later folds.
  useRevealMatch(!!schedule, (matchId) => {
    if (schedule?.next.some((m) => m.id === matchId)) openSection('later');
  });

  if (!entry && liveLoading) return <Loading />;
  if (!entry)
    return (
      <EmptyState
        title={tx('Event not found')}
        action={
          <Button component={Link} to="/player/matches" variant="light">
            {tx('Back to my events')}
          </Button>
        }
      >
        {tx('It is not linked to your profile.')}
      </EmptyState>
    );
  // The shared page header: back to My events, format and sport, the name, then the status badge as
  // the only meta item. "Full event view" is a secondary link at the end of the page.
  const status = event.data && (
    <StatusBadge
      data-testid="event-status"
      tone={event.data.status.phase === 'finished' ? 'neutral' : 'live'}
    >
      {phaseText(event.data.status)}
    </StatusBadge>
  );
  const fullView = !entry.entity_deleted && (
    <PageLink href={eventUrl(entry)} rightIcon={<IconExternalLink size={14} aria-hidden />}>
      {tx('Full event view')}
    </PageLink>
  );
  const header = (
    <PageHeader
      dense
      back={{ to: '/player/matches', label: tx('My events') }}
      eyebrow={[
        entry.tournament_type
          ? formatType(entry.tournament_type, entry.league)
          : tx('Registration lobby'),
        tx(entry.sport === 'tennis' ? 'Tennis' : 'Padel'),
      ].join(' · ')}
      title={entry.entity_name}
      meta={
        <>
          {status}
          <EntryPaymentStatus entry={entry} />
        </>
      }
    />
  );
  const head = (
    <>
      {header}
      {!entry.entity_deleted && (
        <EventWhen
          details={entry}
          calendarHref={`/api/${tournament ? 'tournaments' : 'registrations'}/${encodeURIComponent(entry.entity_id)}/calendar.ics`}
        />
      )}
    </>
  );
  // A notice sits right under the header, so the two read as one block.
  const notice = (text: string, testId?: string) => (
    <Notice icon={<IconInfoCircle size={18} />} data-testid={testId}>
      {text}
    </Notice>
  );
  if (!tournament)
    return (
      <Stack gap="md" {...sportProps(entry.sport)}>
        {head}
        <EntryPaymentBlock entry={entry} />
        {notice(
          entry.entity_deleted
            ? tx('This event was removed by its organizer.')
            : entry.registration_open === false
              ? tx(
                  'Sign-ups are closed and you are signed up. Your matches appear here when the organizer adds you to a tournament.',
                )
              : tx('You are signed up. Your matches appear here when the tournament starts.'),
        )}
        {!entry.entity_deleted && (
          <Button component="a" href={eventUrl(entry)} variant="light" w="fit-content">
            {entry.registration_open === false
              ? tx('See my sign-up')
              : tx('See or change my sign-up')}
          </Button>
        )}
      </Stack>
    );
  const data = event.data;
  const failure = event.error;
  const standings =
    data?.status.leaderboard && !pozo
      ? [
          {
            name: '',
            rows: data.status.leaderboard,
            preset: data.status.mode === 'league' ? ('league' as const) : ('mexicano' as const),
          },
        ]
      : data?.standings
        ? Object.entries(data.standings).map(([name, rows]) => ({
            name,
            rows,
            preset: 'group' as const,
          }))
        : [];
  const viewOf = (m: PlayerMatch) =>
    toPlayerMatchView(m, {
      decider: m.effective_decider || data?.tv.set_decider || 'full_set',
      expand: data?.expand ?? ((ids) => ids),
      playerId: entry.player_id,
    });
  // Rows inside one frame (the frame draws the border, hairlines split the rows).
  const card = (m: PlayerMatch, actions: boolean) =>
    data && (
      <MatchCard
        key={m.id}
        match={viewOf(m)}
        density="row"
        testId="player-match"
        courts={usesCourts(data.status)}
        queueLabels
        onPlayer={openPlayer}
        actions={
          <MatchContacts
            match={m}
            people={contacts.get(m.id)}
            expand={data.expand}
            playerId={entry.player_id}
          />
        }
        footer={
          actions ? (
            <MatchActions match={m} entry={entry} data={data} token={event.token} />
          ) : undefined
        }
      >
        {/* The organizer's note for this match (court change, delay, rules) is for players too. */}
        {m.comment && (
          <Text size="sm" c="dimmed" data-testid="match-comment">
            <Group gap={4} wrap="nowrap" align="flex-start" component="span">
              <IconMessage size={13} style={{ flexShrink: 0, marginTop: 4 }} aria-hidden />
              <span>{m.comment}</span>
            </Group>
          </Text>
        )}
      </MatchCard>
    );
  const section = (title: string, matches: PlayerMatch[], actions: boolean, testId: string) =>
    matches.length > 0 && (
      <Stack gap="sm" data-testid={testId}>
        <Title order={2}>{title}</Title>
        <MatchListFrame>{matches.map((m) => card(m, actions))}</MatchListFrame>
      </Stack>
    );
  // Exactly one banner, most important first.
  const readOnly = !entry.auto_login_token || (!!event.tokenError && !event.token);
  const banner = !data
    ? null
    : data.finished && !data.withdrawn
      ? null
      : data.withdrawn
        ? tx('You are withdrawn from this event.')
        : data.sittingOut && !pozo
          ? data.league
            ? tx('You are left out of this round.')
            : tx('You sit out this round')
          : !data.tv.allow_player_scoring
            ? tx('Your organizer enters the scores for this event.')
            : readOnly
              ? tx(
                  'Scores cannot be entered from this device. Open the full event view with your player link to score.',
                )
              : null;
  // A finished match whose unsent score needs a decision comes back up, with its actions.
  const stuck = new Set(
    unsent.filter((i) => i.tid === id && i.state !== 'pending').map((i) => i.matchId),
  );
  const now = data && hasPozoNow(data) ? data : null;
  // The Pozo card on top holds the match of the round in play; the lists below do not repeat it.
  const current = now ? currentLadderMatch(now)?.id : undefined;
  const upNext = data
    ? [
        ...(data.schedule.now ? [data.schedule.now] : []),
        ...data.schedule.waiting,
        ...data.schedule.played.filter((m) => stuck.has(m.id)),
      ].filter((m) => m.id !== current)
    : [];
  const laterMatches = (data?.schedule.next ?? []).filter((m) => m.id !== current);
  const later = laterMatches.length > 0 && (
    <HubSection section="later" title={tx('Later')} state={sections} testId="event-later">
      <MatchListFrame>{laterMatches.map((m) => card(m, true))}</MatchListFrame>
    </HubSection>
  );
  const noMatches =
    !!data && !now && !data.matches.length && !data.finished && !data.withdrawn && !data.sittingOut;
  const inProgress = !!data && !data.finished && !data.sittingOut && !data.withdrawn;
  // In a Pozo play-off the next match leads and the courts of the rounds follow it.
  const pozoPlayoffs = pozo && data?.status.phase === 'playoffs';
  const pathRounds =
    path.data?.available && path.data.rounds.length
      ? playedPath(path.data.rounds, inProgress)
      : undefined;
  const played = (data?.schedule.played ?? []).map((m) => ({
    id: m.id,
    view: viewOf(m),
    comment: m.comment,
  }));
  // After the group stage / Mexicano rounds the event is in its play-offs: the current stage leads
  // and the earlier stage stays below with its table and its matches.
  const earlier = data?.earlier ?? null;
  const playedEarlier = earlier ? played.filter((p) => data?.historyIds.has(p.id)) : [];
  const playedNow = earlier ? played.filter((p) => !data?.historyIds.has(p.id)) : played;
  const earlierTitle =
    earlier === 'groups' || !earlier
      ? tx('Group stage')
      : roundsTitle(!!entry.league, entry.tournament_type);
  const earlierStandings =
    earlier === 'mexicano'
      ? tx(entry.league ? 'League standings' : 'Mexicano standings')
      : earlier === 'pozo'
        ? tx('Standings')
        : tx('Group standings');
  const results = Object.fromEntries(
    played.map((p) => [p.view.roundLabel ?? '', resultOf(p.view)]),
  );
  // Once the event is over the final table is the result, so it leads the page; while it runs, Up
  // next leads and the table sits under your own rounds, a tap away from the overview.
  const hasTables = standings.length > 0 || (pozo && !!data?.status.leaderboard?.length);
  const standingsTables =
    pozo && data && hasTables ? (
      <Paper p={{ base: 'xs', sm: 'md' }}>
        <LadderStandings
          status={asPozo(data.status as unknown as TournamentStatus)}
          highlightId={entryOf(data.status.team_roster, entry.player_id)}
          onSelect={(id) => {
            setCardStage('rounds');
            setCardId(id);
          }}
        />
      </Paper>
    ) : (
      standings.length > 0 && (
        <Stack gap="sm">
          {standings.map((s) => (
            <Paper key={s.name} p={{ base: 'xs', sm: 'md' }}>
              {s.name && (
                <Text variant="eyebrow" mb="xs">
                  {tx('Group {name}', { name: s.name })}
                </Text>
              )}
              <StandingsTable
                rows={toStandingRows(s.rows)}
                preset={s.preset}
                highlightId={entry.player_id}
                highlightPlaces={
                  s.preset === 'group' ? groupHighlight(data?.tv, s.name) : undefined
                }
                sets={s.preset === 'group' && data?.tv.score_mode['gp-group'] === 'sets'}
                onSelect={(row) => {
                  setCardStage(s.preset === 'group' ? 'group' : 'rounds');
                  setCardId(row.id);
                }}
              />
            </Paper>
          ))}
          {data && standings[0] && standings[0].preset !== 'mexicano' && (
            <TieBreakInfo
              rule={data.status.tie_rule}
              sets={
                standings[0].preset === 'league' ||
                data.tv.score_mode['gp-group'] === 'sets' ||
                standings.some((s) => toStandingRows(s.rows).some((r) => r.setsWon || r.setsLost))
              }
            />
          )}
        </Stack>
      )
    );
  // In the play-offs the earlier stage's table sits inside that stage's (folding) section.
  const standingsBlock =
    hasTables &&
    (earlier ? (
      <Stack gap="sm" data-testid="event-standings">
        <Title order={3}>{earlierStandings}</Title>
        {standingsTables}
      </Stack>
    ) : (
      <HubSection
        section="standings"
        title={tx(data?.finished ? 'Final standings' : 'Standings')}
        state={sections}
        testId="event-standings"
      >
        {standingsTables}
      </HubSection>
    ));
  // Bring an element into view and mark it for a moment (a row the overview points at).
  const flash = (el: HTMLElement | null) => {
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    el.removeAttribute('data-flash');
    void el.offsetWidth;
    el.setAttribute('data-flash', '');
    window.setTimeout(() => el.removeAttribute('data-flash'), 1700);
  };
  const showStandings = () => {
    const section = document.querySelector<HTMLElement>('[data-testid="event-standings"]');
    flash(section?.querySelector<HTMLElement>('tr[data-self]') ?? section ?? null);
  };
  // A tap on the rank chart brings that round's row into view and marks it for a moment.
  const showRound = (row: PathRound) =>
    flash(
      document.querySelector<HTMLElement>(
        `[data-testid^="event-played"] [data-round="${CSS.escape(row.round_label)}"]`,
      ),
    );
  // A Pozo path is the courts played: a rest in round 1 leaves nothing to show yet.
  const noCourt = pozo && !path.data?.rounds.some((r) => r.court_position != null);
  const pathSection = ranked && !noCourt && (
    <HubSection
      section="path"
      title={pozo ? tx('Your courts') : tx('Your tournament')}
      state={sections}
    >
      <TournamentPath
        entry={entry}
        inProgress={inProgress}
        ladderPlace={!data?.pozoPlayoffs}
        results={results}
        onSelect={showRound}
        onShowStandings={hasTables ? showStandings : undefined}
      />
    </HubSection>
  );
  return (
    <EventSelfIds data={data} playerId={entry.player_id}>
      <Stack gap="xl" {...sportProps(entry.sport)}>
        {/* Header, then the one notice that needs attention (none once the event is finished: the
          status badge says so). */}
        <Stack gap="md">
          {head}
          {banner && notice(banner, 'event-banner')}
        </Stack>
        {pozo && data?.finished && (
          <FinalPlaces
            status={asPozo(data.status as unknown as TournamentStatus)}
            highlightId={entryOf(data.status.team_roster, entry.player_id)}
          />
        )}
        {now && (
          <PozoNow
            entry={entry}
            data={now}
            token={event.token}
            onPlayer={openPlayer}
            contacts={(m) => (
              <MatchContacts
                match={m}
                people={contacts.get(m.id)}
                expand={now.expand}
                playerId={entry.player_id}
              />
            )}
          />
        )}
        {pozo && data && !data.finished && !pozoPlayoffs && pathSection}
        {data && (
          <Announcements
            notes={data.tv}
            testId="event-announcements"
            wrap={(title, body) => (
              <HubSection
                section="announcements"
                id={ANNOUNCEMENTS_ANCHOR}
                title={title}
                state={sections}
              >
                {body}
              </HubSection>
            )}
          />
        )}
        <EntryPaymentBlock entry={entry} />
        {data?.league && !data.finished && !data.withdrawn && (
          <LeagueRoundCard
            tid={id}
            token={readOnly ? null : event.token}
            round={data.league.round}
            deadlinePassed={data.league.deadlinePassed}
            ended={data.league.ended}
          />
        )}
        {failure && <ErrorState error={failure} retry={() => void event.refetch()} />}
        {!failure && !data && <Loading />}
        {data && (
          <>
            {data.finished && !earlier && standingsBlock}
            {section(tx('Up next'), upNext, true, 'event-up-next')}
            {later}
            {pozoPlayoffs && pathSection}
            {!data.finished && (
              <HubSection section="notifications" title={tx('Notifications')} state={sections}>
                <HubPushToggle profileId={space.profile.id} />
              </HubSection>
            )}
            <OrganizerInfo
              notes={data.tv}
              testId="event-custom-info"
              wrap={(title, body) => (
                <HubSection section="info" id={INFO_ANCHOR} title={title} state={sections}>
                  {body}
                </HubSection>
              )}
            />
            {/* Overview first: where you stand. Then each round's story in Played. */}
            {(!pozo || data.finished) && pathSection}
            {playedNow.length > 0 && (
              <PlayedList
                testId="event-played"
                onPlayer={openPlayer}
                items={playedNow}
                title={earlier ? tx('Play-offs') : undefined}
                path={earlier ? pathRounds?.filter((r) => r.stage === 'playoff') : pathRounds}
                wrap={(title, summary, list) => (
                  <HubSection section="played" title={title} aside={summary} state={sections}>
                    {list}
                  </HubSection>
                )}
              />
            )}
            {earlier && (hasTables || playedEarlier.length > 0) && (
              <HubSection section="earlier" title={earlierTitle} state={sections}>
                <Stack gap="md" data-testid="event-earlier-stage">
                  {standingsBlock}
                  {playedEarlier.length > 0 && (
                    <Stack gap="sm">
                      <PlayedList
                        testId="event-played-earlier"
                        onPlayer={openPlayer}
                        items={playedEarlier}
                        titleOrder={3}
                        path={pathRounds?.filter((r) => r.stage !== 'playoff')}
                      />
                    </Stack>
                  )}
                </Stack>
              </HubSection>
            )}
            {noMatches &&
              (data?.tv.hide_schedule ? (
                <EmptyState title={tx('The organizer has not published the schedule yet.')} />
              ) : (
                <EmptyState title={tx('Your court is waiting')}>
                  {tx('Your organizer will publish pairings here when the next round is ready.')}
                </EmptyState>
              ))}
          </>
        )}
        {!data?.finished && !earlier && standingsBlock}
        {fullView}
        <PlayerCardModal
          tid={id}
          playerId={cardId}
          stage={cardStage}
          onClose={closeCard}
          autoClose={false}
          source={playerCardSource}
        />
      </Stack>
    </EventSelfIds>
  );
}
