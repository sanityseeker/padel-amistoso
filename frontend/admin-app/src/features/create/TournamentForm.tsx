import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Accordion,
  Box,
  Button,
  Fieldset,
  Group,
  Input,
  NumberInput,
  Paper,
  SegmentedControl,
  SimpleGrid,
  Stack,
  Switch,
  Text,
  TextInput,
} from '@mantine/core';
import { useMediaQuery } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { useOverview } from '../../components';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { api, write } from '../../api';
import { useAuth } from '../../auth';
import { wallDate } from '../../eventTime';
import { t as tx, useLocale } from '../../i18n';
import type { LeagueConfig, LobbyDetail } from '../../types';
import {
  ActionBar,
  ActionBarSpacer,
  EventDetailsFields,
  eventDetailsBody,
  eventDetailsValue,
  InfoHeading,
  StatTile,
  SubmitError,
} from '../../ui';
import { useAdminMutation } from '../../useAdminMutation';
import {
  LEAGUE_DEFAULTS,
  LeagueOptionFields,
  MEXICANO_DEFAULTS,
  MexicanoOptionFields,
  type MexicanoOptions,
} from '../mexicano/MexicanoOptions';
import { FindSetup } from '../mexicano/FindSetup';
import { LeagueSetup } from '../mexicano/LeagueSetup';
import { ConvertPlayers } from './ConvertPlayers';
import classes from './Create.module.css';
import { GroupDraw } from './GroupDraw';
import { NameListField } from './NameListField';
import {
  POZO_DEFAULTS,
  PozoOptionFields,
  PozoSummary,
  type PozoSettings,
} from '../pozo/PozoOptions';
import {
  CourtPreferencesFields,
  cleanPreferences,
  espejoScopes,
  type CourtPreferences,
} from './CourtPreferencesFields';
import { PlayerDetails, PlayersFields, type PlayerMeta, type SeedingState } from './PlayersFields';
import {
  effectiveChoice,
  PLAYOFF_DEFAULTS,
  PlayoffOptions,
  type PlayoffChoice,
} from './PlayoffOptions';
import { PlayoffPreview } from './PlayoffPreview';
import { nameFor, nextWeek } from './repeat';
import { ScopeFields } from './ScopeFields';
import { StartingPairs } from './StartingPairs';
import { TeamBuilder } from './TeamBuilder';
import {
  syncTeams,
  lobbyPairs,
  bracketMatches,
  clean,
  DEFAULT_STRENGTH,
  defaultEntry,
  defaultGroupName,
  entryRules,
  filledTeams,
  groupMatches,
  groupRoundMatches,
  groupSizes,
  matchesPerSide,
  newTeam,
  pozoSize,
  restsPerRound,
  teamLabel,
  teamMembers,
  teamStrength,
  uniquePlayers,
  defaultTitle,
  entryFromTeamMode,
  isSinglesPozo,
  type EntryMode,
  type GroupDraw as Draw,
  type Seeding,
  type Sport,
  type Team,
  type TournamentKind,
} from './rules';
import { Notice } from '../../ui/Notice';

const lines = (value: string) =>
  value
    .split('\n')
    .map((n) => n.trim())
    .filter(Boolean);
const unique = (names: string[]) => [...new Set(names.map(clean).filter(Boolean))];
const initialTeams = () => [newTeam(), newTeam()];

/** `GET /tournaments/{id}/repeat-settings`: what the form takes from an earlier tournament. */
export interface RepeatSettings extends MexicanoServerOptions {
  name: string;
  sport: Sport;
  community_id: string;
  club_id: string | null;
  season_id: string | null;
  public: boolean;
  assign_courts: boolean;
  court_names: string[];
  team_mode: boolean;
  /** Pozo only: fixed teams, as opposed to 1 v 1. */
  has_team_roster: boolean;
  timezone: string | null;
  location: string | null;
  /** The old date: only the base for the suggested one. */
  starts_at: string | null;
  ends_at: string | null;
  num_groups: number;
  group_names: string[];
  group_courts: Record<string, string[]>;
  top_per_group: number;
  double_elimination: boolean;
  espejo: boolean;
  num_winners: number;
  third_place: boolean;
  bracket_courts: Record<string, string[]>;
  num_rounds: number;
  total_points_per_match: number;
  league_config: LeagueConfig | null;
  type: string;
  unit: PozoSettings['unit'];
  shuffle_every: number;
  first_round: PozoSettings['firstRound'];
  time_limit_minutes: number | null;
  round_timer_minutes: number | null;
}
type MexicanoServerOptions = Omit<MexicanoOptions, 'skill_gap'> & { skill_gap: number | null };

/** The Mexicano knobs only, in the form's shape. */
const mexicanoOptions = (s: RepeatSettings): MexicanoOptions => ({
  ...(Object.fromEntries(
    Object.keys(MEXICANO_DEFAULTS).map((key) => [key, s[key as keyof MexicanoOptions]]),
  ) as unknown as MexicanoOptions),
  skill_gap: s.skill_gap ?? '',
});

/** The Pozo fields of a repeat. Another format's settings say nothing about them. */
const pozoSettings = (s?: RepeatSettings): PozoSettings =>
  s?.type !== 'pozo'
    ? POZO_DEFAULTS
    : {
        rounds: s.num_rounds || POZO_DEFAULTS.rounds,
        rolling: s.num_rounds === 0,
        // Fixed sides store 0; the field keeps its default in case the entry mode is changed.
        shuffleEvery: s.team_mode ? POZO_DEFAULTS.shuffleEvery : s.shuffle_every,
        firstRound: s.first_round,
        unit: s.unit,
        minutes: s.round_timer_minutes ?? '',
        totalMinutes: s.time_limit_minutes ?? '',
      };

// Create a tournament, or (with `lobby`) turn a registration lobby into one. Entries are typed one per
// line or built team by team; the roster picker adds known players; for a lobby the registrants are
// ticked off instead. The Individual / Team switch and the `team_mode` flag follow rules.ts.
export function TournamentForm({
  kind,
  league = false,
  lobby,
  repeat,
}: {
  kind: TournamentKind;
  /** Dynamic League (`kind` is `mexicano`): rounds are time windows, players book their own court. */
  league?: boolean;
  lobby?: LobbyDetail;
  /** An earlier tournament to play again: the initial state only, players stay empty. */
  repeat?: { id: string; settings: RepeatSettings };
}) {
  useLocale();
  const { user } = useAuth();
  const navigate = useNavigate();
  const phone = !!useMediaQuery('(max-width: 767px)', false, { getInitialValueInEffect: false });
  // Below 62em the summary is a row of tiles above the bar and the submit sits in the action bar.
  const compact = !!useMediaQuery('(max-width: 61.99em)', false, {
    getInitialValueInEffect: false,
  });
  const old = repeat?.settings;
  const oldCourts = old && {
    ...old.group_courts,
    ...old.bracket_courts,
  };
  const [name, setName] = useState(old?.name ?? '');
  // The old date is never copied: a repeat suggests a later one.
  const [details, setDetails] = useState(() => (old ? nextWeek(old) : eventDetailsValue(lobby)));
  const [sport, setSport] = useState<Sport>((lobby?.sport as Sport) ?? old?.sport ?? 'padel');
  const repeatsSingles =
    !!old && isSinglesPozo(kind, old.sport, old.team_mode, old.has_team_roster);
  // A repeat of singles made no Individual / Team choice: a change to Doubles starts afresh.
  const [entry, setEntry] = useState<EntryMode | null>(() =>
    old && !repeatsSingles ? entryFromTeamMode(kind, old.sport, old.team_mode) : null,
  );
  const [playSingles, setPlaySingles] = useState(repeatsSingles);
  const [text, setText] = useState('');
  const [meta, setMeta] = useState<Record<string, PlayerMeta>>({});
  const [seedingMode, setSeedingMode] = useState<Seeding>('elo');
  const [selected, setSelected] = useState<Set<string>>(() => {
    if (!lobby) return new Set();
    const eligible = lobby.participant_filter?.length ? new Set(lobby.eligible_player_ids) : null;
    const taken = new Set(lobby.assigned_player_ids ?? []);
    return new Set(
      lobby.registrants
        .filter((r) => (eligible ? eligible.has(r.player_id) : !taken.has(r.player_id)))
        .map((r) => r.player_id),
    );
  });
  const [extras, setExtras] = useState<string[]>([]);
  const namesOf = (ids: Set<string>) =>
    new Set(
      (lobby?.registrants ?? []).filter((r) => ids.has(r.player_id)).map((r) => r.player_name),
    );
  const pairs = lobby ? lobbyPairs(lobby) : [];
  const [teams, setTeams] = useState<Team[]>(() =>
    lobby ? syncTeams([], pairs, new Set(), namesOf(selected)) : initialTeams(),
  );
  // Teams follow the selection in the same handler, so no render shows a deselected player in one.
  const select = (next: Set<string>) => {
    setTeams((current) => syncTeams(current, pairs, namesOf(selected), namesOf(next)));
    setSelected(next);
  };
  const [courts, setCourts] = useState(old?.court_names.join('\n') || 'Court 1\nCourt 2');
  const [assignCourts, setAssignCourts] = useState(old?.assign_courts ?? true);
  const [perScopeCourts, setPerScopeCourts] = useState(
    !!oldCourts && Object.keys(oldCourts).length > 0,
  );
  const [courtPrefs, setCourtPrefs] = useState<CourtPreferences>(oldCourts ?? {});
  const [rolling, setRolling] = useState(old?.num_rounds === 0);
  const [rounds, setRounds] = useState<number | string>(old?.num_rounds || 6);
  const [points, setPoints] = useState<number | string>(old?.total_points_per_match ?? 32);
  const [mex, setMex] = useState<MexicanoOptions>(() =>
    old ? mexicanoOptions(old) : MEXICANO_DEFAULTS,
  );
  const [leagueConfig, setLeagueConfig] = useState<LeagueConfig>(
    old?.league_config ?? LEAGUE_DEFAULTS,
  );
  const [pozo, setPozo] = useState(() => pozoSettings(old));
  const [startPairs, setStartPairs] = useState<Team[]>([]);
  const isPozo = kind === 'pozo';
  // A Pozo has its own choice: its first round is random unless asked otherwise.
  const seedMode: Seeding = !isPozo ? seedingMode : pozo.firstRound === 'rating' ? 'elo' : 'none';
  // A league has no courts at all; the courts of a Pozo are its ladder.
  const useCourts = isPozo || (assignCourts && !league);
  const [groups, setGroups] = useState<number | string>(old?.num_groups ?? 2);
  const [groupLabels, setGroupLabels] = useState<string[]>(old?.group_names ?? []);
  const [draw, setDraw] = useState<{ sig: string; groups: Draw[] } | null>(null);
  const [community, setCommunity] = useState(
    old?.community_id || user?.default_community_id || 'open',
  );
  const [club, setClub] = useState<string | null>(old?.club_id ?? null);
  const { clubs } = useOverview();
  const [season, setSeason] = useState<string | null>(old?.season_id ?? null);
  const [isPublic, setPublic] = useState(old?.public ?? true);
  const [playoff, setPlayoff] = useState<PlayoffChoice>(
    old
      ? {
          doubleElimination: old.double_elimination,
          espejo: old.espejo,
          winners: old.num_winners,
          thirdPlace: old.third_place,
        }
      : PLAYOFF_DEFAULTS,
  );
  // A club the organizer can no longer file events in is left out (the list holds only the others).
  const lostClub = !!old?.club_id && !!clubs.data && !clubs.data.some((c) => c.id === old.club_id);
  useEffect(() => {
    if (lostClub) setClub((current) => (current === old?.club_id ? null : current));
  }, [lostClub, old?.club_id]);
  const [notify, setNotify] = useState(true);
  const emailStatus = useQuery({
    queryKey: ['admin', 'email-status'],
    queryFn: () => api<{ configured: boolean }>('/tournaments/email-status'),
    staleTime: 5 * 60_000,
    enabled: !!lobby,
  });

  const selectedSet = namesOf(selected);
  // A lobby with a selected pair starts on fixed teams; a choice made by hand wins.
  const pairSelected =
    pairs.some((pair) => pair.every((n) => selectedSet.has(n))) &&
    entryRules(kind, sport, 'team', true).choice;
  const mode: EntryMode = entry ?? (pairSelected ? 'team' : defaultEntry(kind, sport));
  const asksSingles = kind === 'pozo' && sport === 'tennis';
  const singles = asksSingles && playSingles;
  const rules = entryRules(kind, sport, mode, !!lobby, singles);
  // A tennis Pozo names singles or doubles: "Individual" reads as singles there.
  const titleEntry = singles
    ? 'singles'
    : asksSingles && mode === 'individual'
      ? 'doubles'
      : rules.choice
        ? mode
        : null;
  // The name starts as club + sport + format (+ the entry where it is a choice) + date and
  // follows those choices until it is edited. A repeat keeps the old name, with its date moved on.
  const suggested = old
    ? nameFor(old, details.starts)
    : defaultTitle(
        kind,
        sport,
        clubs.data?.find((c) => c.id === club)?.name,
        titleEntry,
        league,
        wallDate(details.starts),
      );
  const lastSuggested = useRef(old?.name ?? '');
  useEffect(() => {
    if (lobby) return;
    const previous = lastSuggested.current;
    lastSuggested.current = suggested;
    setName((current) => (!current || current === previous ? suggested : current));
  }, [suggested, lobby]);
  const selectedNames = lobby
    ? lobby.registrants.filter((r) => selected.has(r.player_id)).map((r) => r.player_name)
    : [];
  const extraNames = unique(extras).filter((n) => !selectedNames.includes(n));
  const typed = lines(text);
  // Everyone who plays, by name; and the entries the format counts (teams or people).
  const people = lobby
    ? [...selectedNames, ...(rules.builder ? [] : extraNames)]
    : rules.builder
      ? uniquePlayers(teams)
      : typed;
  const builtTeams = filledTeams(teams);
  // Fixed sides have no partners to choose. A player who left the list leaves the pair too.
  const choosesPairs = isPozo && !rules.teamMode;
  const pairPool = unique(people);
  const shownPairs = startPairs.map((pair) => ({
    ...pair,
    members: pair.members.map((m) => (pairPool.includes(m) ? m : '')),
  }));
  const chosenPairs = choosesPairs ? filledTeams(shownPairs).map(teamMembers) : [];
  const entries = rules.builder ? builtTeams.map(teamLabel) : people;
  const courtNames = lines(courts);
  const groupCount = Math.max(1, Number(groups) || 1);
  const groupNames = Array.from(
    { length: groupCount },
    (_, i) => clean(groupLabels[i] ?? '') || defaultGroupName(i),
  );
  // ELO seeding prefills each linked player's starting rating: the club rating in a club event, else
  // the community rating, the same lookup the server seeds from.
  const lobbyProfiles = Object.fromEntries(
    (lobby?.registrants ?? []).flatMap((r) =>
      r.profile_id ? [[r.player_name, r.profile_id]] : [],
    ),
  );
  const profileOf = (n: string) => meta[n]?.profile_id || lobbyProfiles[n];
  const linkedProfiles = [...new Set(people.map(profileOf).filter((p): p is string => !!p))].sort();
  const scopeCommunity = lobby ? lobby.community_id : community;
  const scopeClub = lobby ? lobby.club_id : club;
  const startingRatings = useQuery({
    queryKey: ['admin', 'starting-ratings', sport, scopeCommunity, scopeClub, linkedProfiles],
    queryFn: () =>
      write<{ ratings: Record<string, number> }>('/tournaments/starting-ratings', {
        sport,
        community_id: scopeCommunity,
        club_id: scopeClub,
        profile_ids: linkedProfiles,
      }),
    enabled: seedMode === 'elo' && linkedProfiles.length > 0,
    placeholderData: (previous) => previous,
    staleTime: 60_000,
  });
  const ratingsByName: Record<string, number> = {};
  if (seedMode === 'elo')
    for (const n of people) {
      const r = startingRatings.data?.ratings[profileOf(n) ?? ''];
      if (r !== undefined) ratingsByName[n] = Math.round(r);
    }
  const seeding: SeedingState = {
    mode: seedMode,
    onMode: isPozo
      ? (mode) => setPozo((p) => ({ ...p, firstRound: mode === 'none' ? 'random' : 'rating' }))
      : setSeedingMode,
    ratings: ratingsByName,
    firstRound: isPozo,
  };
  // A typed strength wins; with ELO seeding a linked player falls back to their rating.
  const strengths = (() => {
    if (seedMode === 'none') return null;
    const out: Record<string, number> = {};
    for (const n of people) {
      const v = meta[n]?.strength ?? ratingsByName[n];
      if (v !== undefined && Number.isFinite(v)) out[n] = v;
    }
    return Object.keys(out).length ? out : null;
  })();
  // The draw works on entries. With fixed teams an entry's strength comes from its members' (as the
  // backend seeds it); keyed by person it would never match the team labels and the draw stayed unseeded.
  const entryStrengths = (() => {
    if (!strengths || !rules.builder) return strengths;
    const out: Record<string, number> = {};
    for (const team of builtTeams)
      out[teamLabel(team)] = Math.round(
        teamStrength(teamMembers(team).map((m) => strengths[m] ?? DEFAULT_STRENGTH)),
      );
    return out;
  })();
  const drawSig = JSON.stringify([entries, groupNames, entryStrengths]);
  const activeDraw = draw && draw.sig === drawSig ? draw.groups : null;
  const minPlayers = rules.teamMode ? 2 : 4;
  const size = pozoSize(entries.length, courtNames.length, rules.teamMode);
  // A Pozo refusal is shown at its field as well as after a submit.
  const pozoCourtsShort =
    isPozo && courtNames.length < 2 ? tx('A Pozo needs at least 2 courts.') : '';
  const pozoEntriesShort =
    isPozo && entries.length < size.min
      ? rules.builder
        ? tx('Add at least {n} teams.', { n: size.min })
        : tx('Add at least {n} players.', { n: size.min })
      : '';
  const poChoice = effectiveChoice(playoff, entries.length);
  // Preferred courts: per group (Group+Playoff) or per Espejo bracket (direct play-offs).
  const courtScopes =
    kind === 'group_playoff'
      ? groupNames.map((g) => ({ key: g, label: tx('Group {name}', { name: g }) }))
      : kind === 'playoff' && poChoice.format === 'espejo'
        ? espejoScopes()
        : [];
  const scopedCourts =
    useCourts && perScopeCourts ? cleanPreferences(courtPrefs, courtScopes, courtNames) : {};

  const create = useAdminMutation({
    request: async () => {
      if (pozoCourtsShort) throw new Error(pozoCourtsShort);
      if (pozoEntriesShort) throw new Error(pozoEntriesShort);
      if (chosenPairs.some((pair) => pair.length !== 2))
        throw new Error('A starting pair needs two players');
      if (entries.length < (kind === 'mexicano' ? minPlayers : 2))
        throw new Error(
          kind === 'mexicano' && !rules.teamMode
            ? 'Add enough players: at least four for padel doubles or two for singles.'
            : 'Add at least two players or teams.',
        );
      if (new Set(entries.map((n) => n.toLowerCase())).size !== entries.length)
        throw new Error('Player names must be unique.');
      if (rules.builder && builtTeams.some((team) => !teamMembers(team).length))
        throw new Error('Each team needs at least one player.');
      if (useCourts && !courtNames.length) throw new Error('Add at least one court.');
      if (kind === 'group_playoff' && !rules.teamMode) {
        const smallest = activeDraw
          ? Math.min(...activeDraw.map((g) => g.players.length))
          : Math.floor(entries.length / groupCount);
        if (smallest < 4)
          throw new Error(
            tx(
              'Individual mode needs at least 4 players per group ({min} total for {g} groups, but only {n} selected)',
              { min: 4 * groupCount, g: groupCount, n: entries.length },
            ),
          );
      }
      const pick = <T,>(get: (m: PlayerMeta) => T | undefined | '') => {
        const out: Record<string, T> = {};
        for (const n of people) {
          const v = meta[n] ? get(meta[n]!) : undefined;
          if (v !== undefined && v !== '') out[n] = v as T;
        }
        return Object.keys(out).length ? out : undefined;
      };
      const teamBody = rules.builder
        ? { teams: builtTeams.map(teamMembers), team_names: builtTeams.map((t) => clean(t.name)) }
        : {};
      const specific = isPozo
        ? {
            num_rounds: pozo.rolling ? 0 : Number(pozo.rounds),
            // Fixed teams and 1 v 1 have no partners to change.
            shuffle_every: rules.teamMode ? 0 : Number(pozo.shuffleEvery),
            first_round: pozo.firstRound,
            starting_pairs: chosenPairs.length ? chosenPairs : undefined,
            unit: pozo.unit,
            round_timer_minutes: pozo.minutes === '' ? null : Number(pozo.minutes),
            time_limit_minutes: pozo.totalMinutes === '' ? null : Number(pozo.totalMinutes),
          }
        : kind === 'mexicano'
          ? {
              num_rounds: rolling ? 0 : Number(rounds),
              total_points_per_match: Number(points),
              ...mex,
              skill_gap: mex.skill_gap === '' ? null : Number(mex.skill_gap),
              ...(league ? { league: true, league_config: leagueConfig } : {}),
            }
          : kind === 'group_playoff'
            ? {
                num_groups: groupCount,
                group_names: groupNames,
                group_courts: scopedCourts,
                ...(old ? { top_per_group: old.top_per_group } : {}),
                ...(activeDraw
                  ? {
                      group_assignments: Object.fromEntries(
                        activeDraw.map((g) => [g.name, g.players]),
                      ),
                    }
                  : {}),
              }
            : {
                double_elimination: poChoice.format === 'double',
                espejo: poChoice.format === 'espejo',
                ...(poChoice.format === 'espejo' ? { bracket_courts: scopedCourts } : {}),
                num_winners: poChoice.winners,
                third_place: poChoice.thirdPlace,
              };
      const common = {
        sport,
        court_names: useCourts ? courtNames : [],
        public: isPublic,
        team_mode: rules.teamMode,
        player_strengths: strengths ?? undefined,
        // A Pozo always uses its courts, and says how it starts in `first_round`.
        ...(isPozo ? {} : { assign_courts: useCourts, seeding: seedMode }),
        ...eventDetailsBody(details),
        ...teamBody,
        ...specific,
      };
      if (lobby) {
        const result = await write<{ tournament_id: string; overlapping_players?: string[] }>(
          `/registrations/${lobby.id}/convert`,
          {
            ...common,
            tournament_type: kind,
            name: name.trim() || undefined,
            player_names: [
              ...selectedNames,
              ...(rules.builder ? [] : extraNames),
              ...(rules.builder
                ? uniquePlayers(teams).filter((n) => !selectedNames.includes(n))
                : []),
            ],
          },
        );
        if (result.overlapping_players?.length)
          notifications.show({
            color: 'yellow',
            message: tx('Note: {names} was already in a previous tournament from this lobby.', {
              names: result.overlapping_players.join(', '),
            }),
          });
        if (notify && emailStatus.data?.configured)
          try {
            const sent = await write<{ sent?: number; skipped?: number }>(
              `/tournaments/${result.tournament_id}/notify-players`,
            );
            notifications.show({
              color: 'green',
              message: tx('Sent {sent} emails ({skipped} skipped).', {
                sent: sent.sent ?? 0,
                skipped: sent.skipped ?? 0,
              }),
            });
          } catch (e) {
            notifications.show({ color: 'red', message: tx((e as Error).message) });
          }
        return result.tournament_id;
      }
      const result = await write<{ id: string }>(
        `/tournaments/${kind === 'group_playoff' ? 'group-playoff' : kind}`,
        {
          ...common,
          name: name.trim(),
          community_id: community,
          club_id: club,
          season_id: season,
          ...(kind === 'playoff' ? { participant_names: people } : { player_names: people }),
          player_emails: pick((m) => m.email),
          player_contacts: pick((m) => m.contact),
          player_profile_ids: pick((m) => m.profile_id),
        },
      );
      // The tournament stays when this fails; only the settings are missing.
      if (repeat)
        try {
          await write(`/tournaments/${result.id}/copy-settings`, { source_id: repeat.id });
        } catch {
          notifications.show({
            color: 'yellow',
            message: tx(
              'The tournament is created, but the TV, message and payment settings were not copied.',
            ),
          });
        }
      return result.id;
    },
    invalidate: [
      ['admin', 'tournaments'],
      ['admin', 'lobbies'],
      ['admin', 'lobby'],
    ],
    onSuccess: (id) => {
      notifications.show({ message: tx('Tournament created'), color: 'green' });
      navigate(`/admin/t/${id}`);
    },
  });

  const summary = useMemo(() => {
    if (kind === 'pozo')
      return [
        { label: tx('Rounds'), value: pozo.rolling ? tx('Rolling') : Number(pozo.rounds) || 0 },
      ];
    if (kind === 'mexicano')
      return [
        {
          label: tx('Matches per round'),
          value: rules.teamMode ? Math.floor(entries.length / 2) : Math.floor(entries.length / 4),
        },
        { label: tx('Rounds'), value: rolling ? tx('Rolling') : Number(rounds) || 0 },
      ];
    if (kind === 'group_playoff') {
      const sizes = activeDraw
        ? activeDraw.map((g) => g.players.length)
        : groupSizes(entries.length, groupCount);
      const sum = (f: (size: number) => number) => sizes.reduce((acc, size) => acc + f(size), 0);
      return [
        { label: tx('Groups'), value: groupCount },
        rules.teamMode
          ? { label: tx('Group matches'), value: sum(groupMatches) }
          : { label: tx('Group matches per round'), value: sum(groupRoundMatches) },
      ];
    }
    return [
      {
        label: tx('Bracket matches'),
        value: bracketMatches(
          entries.length,
          poChoice.format,
          poChoice.winners,
          poChoice.thirdPlace,
        ),
      },
    ];
  }, [
    kind,
    entries.length,
    rolling,
    rounds,
    groupCount,
    rules.teamMode,
    activeDraw,
    poChoice.format,
    poChoice.winners,
    poChoice.thirdPlace,
    pozo.rolling,
    pozo.rounds,
  ]);

  // Read-only next to the Groups field: how many entries each group gets with this count.
  const perGroupSizes =
    kind === 'group_playoff'
      ? activeDraw
        ? activeDraw.map((g) => g.players.length)
        : groupSizes(entries.length, groupCount)
      : [];
  const perGroupMin = perGroupSizes.length ? Math.min(...perGroupSizes) : 0;
  const perGroupMax = perGroupSizes.length ? Math.max(...perGroupSizes) : 0;
  const perGroup = perGroupMin === perGroupMax ? perGroupMin : `${perGroupMin}–${perGroupMax}`;
  const tiles = (
    <>
      <StatTile label={rules.builder ? tx('Teams') : tx('Players')} value={entries.length} />
      {!league && <StatTile label={tx('Courts')} value={useCourts ? courtNames.length : 0} />}
      {summary.map((s) => (
        <StatTile key={s.label} label={s.label} value={s.value} />
      ))}
    </>
  );
  const minWarning = entries.length > 0 && entries.length < minPlayers && kind === 'mexicano' && (
    <Text size="xs" c="red">
      {tx('Add at least {n} players.', { n: minPlayers })}
    </Text>
  );
  const pozoSummary = isPozo && (
    <PozoSummary
      value={pozo}
      size={size}
      // Counted in people: a fixed team is two of them.
      perEntry={rules.builder ? 2 : 1}
    />
  );
  const submit = (
    <Button
      type="submit"
      size={compact ? 'touch' : 'md'}
      fullWidth
      loading={create.isPending}
      form="tournament-form"
    >
      {lobby ? tx('Convert to tournament') : tx('Create tournament')}
    </Button>
  );

  return (
    <form
      id="tournament-form"
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate();
      }}
    >
      <div className={classes.layout}>
        <Stack gap="lg">
          <SubmitError key={create.submittedAt} error={create.error} />
          <Fieldset legend={tx('Basics')}>
            <Stack>
              <SimpleGrid cols={{ base: 1, sm: 2 }}>
                <TextInput
                  label={tx('Tournament name')}
                  placeholder={lobby?.name ?? tx('Friday night padel')}
                  required={!lobby}
                  maxLength={255}
                  value={name}
                  onChange={(e) => setName(e.currentTarget.value)}
                />
                <Input.Wrapper label={tx('Sport')}>
                  <SegmentedControl
                    fullWidth
                    mt={4}
                    aria-label={tx('Sport')}
                    disabled={!!lobby}
                    data={[
                      { value: 'padel', label: tx('Padel') },
                      { value: 'tennis', label: tx('Tennis') },
                    ]}
                    value={sport}
                    onChange={(v) => setSport(v === 'tennis' ? 'tennis' : 'padel')}
                  />
                </Input.Wrapper>
              </SimpleGrid>
              <EventDetailsFields value={details} onChange={setDetails} />
              {!lobby && (
                <ScopeFields
                  community={community}
                  setCommunity={setCommunity}
                  club={club}
                  setClub={setClub}
                  season={season}
                  setSeason={setSeason}
                />
              )}
            </Stack>
          </Fieldset>
          <Fieldset legend={lobby ? tx('Players from the lobby') : tx('Players')}>
            {asksSingles && (
              <SegmentedControl
                fullWidth
                mb="sm"
                aria-label={tx('Singles or doubles')}
                value={singles ? 'singles' : 'doubles'}
                onChange={(v) => setPlaySingles(v === 'singles')}
                data={[
                  { value: 'singles', label: tx('Singles') },
                  { value: 'doubles', label: tx('Doubles') },
                ]}
              />
            )}
            {lobby ? (
              <Stack>
                {rules.choice && (
                  <SegmentedControl
                    aria-label={tx('Entries')}
                    value={mode}
                    onChange={(v) => setEntry(v as EntryMode)}
                    data={[
                      { value: 'individual', label: tx('Individual') },
                      { value: 'team', label: tx('Team') },
                    ]}
                  />
                )}
                <ConvertPlayers
                  lobby={lobby}
                  selected={selected}
                  onSelected={select}
                  extras={extras}
                  onExtras={setExtras}
                  showExtras={!rules.builder}
                />
                {rules.builder && (
                  <TeamBuilder
                    teams={teams}
                    onChange={setTeams}
                    pool={selectedNames}
                    pairs={pairs}
                  />
                )}
                <PlayerDetails
                  names={people}
                  meta={meta}
                  onMeta={setMeta}
                  seeding={seeding}
                  strengthOnly
                />
              </Stack>
            ) : (
              <PlayersFields
                choice={rules.choice}
                entry={mode}
                onEntry={setEntry}
                builder={rules.builder}
                text={text}
                onText={setText}
                teams={teams}
                onTeams={setTeams}
                playerNames={people}
                meta={meta}
                onMeta={setMeta}
                count={entries.length}
                sport={sport}
                clubId={club}
                seeding={seeding}
                hint={
                  rules.teamMode
                    ? tx('One name per line. Each line plays as one side.')
                    : tx(
                        'One name per line. Individual entries; doubles are paired by the tournament engine.',
                      )
                }
              />
            )}
            {choosesPairs && pairPool.length > 1 && (
              <Box mt="md">
                <StartingPairs
                  pairs={shownPairs}
                  onChange={setStartPairs}
                  pool={pairPool}
                  signedUp={pairs}
                />
              </Box>
            )}
            {entries.length > 0 && pozoEntriesShort && (
              <Text size="sm" c="red" mt="xs" role="status">
                {pozoEntriesShort}
              </Text>
            )}
          </Fieldset>
          <Fieldset legend={league ? tx('Rounds and scoring') : tx('Courts and scoring')}>
            <Stack>
              {league && (
                <Text size="sm" c="dimmed">
                  {tx(
                    'One round per time window, full matches in sets. Players arrange their own court.',
                  )}
                </Text>
              )}
              {!league && !isPozo && (
                <Switch
                  label={tx('Assign courts')}
                  description={tx('Off: matches are not given a court.')}
                  checked={assignCourts}
                  onChange={(e) => setAssignCourts(e.currentTarget.checked)}
                />
              )}
              {useCourts && (
                <NameListField
                  label={tx('Courts')}
                  description={tx('One court per line')}
                  minRows={2}
                  value={courts}
                  onChange={setCourts}
                  itemLabel={(n) => tx('Court {n}', { n })}
                  itemPlaceholder={(n) => tx('Court {n}', { n })}
                  removeLabel={(n) => tx('Remove court {n}', { n })}
                  addLabel={tx('Add court')}
                  numbered={isPozo}
                />
              )}
              {isPozo && (
                <Stack gap={4}>
                  <Text size="sm">{tx('The first court is the top court.')}</Text>
                  {pozoCourtsShort && (
                    <Text size="sm" c="red" role="status">
                      {pozoCourtsShort}
                    </Text>
                  )}
                </Stack>
              )}
              {isPozo && (
                <PozoOptionFields value={pozo} onChange={setPozo} fixedSides={rules.teamMode} />
              )}
              {isPozo && phone && pozoSummary}
              {useCourts && (
                <CourtPreferencesFields
                  enabled={perScopeCourts}
                  onEnabledChange={setPerScopeCourts}
                  scopes={courtScopes}
                  courtNames={courtNames}
                  value={courtPrefs}
                  onChange={setCourtPrefs}
                />
              )}
              {kind === 'mexicano' && (
                <Stack gap="sm">
                  <SimpleGrid cols={league ? 1 : 2}>
                    <NumberInput
                      label={tx('Rounds')}
                      min={1}
                      max={100}
                      allowDecimal={false}
                      required={!rolling}
                      disabled={rolling}
                      value={rounds}
                      onChange={setRounds}
                    />
                    {!league && (
                      <NumberInput
                        label={tx('Points per match')}
                        min={1}
                        max={1000}
                        allowDecimal={false}
                        required
                        value={points}
                        onChange={setPoints}
                      />
                    )}
                  </SimpleGrid>
                  <Switch
                    label={tx('Rolling rounds')}
                    description={tx('No fixed number: play rounds until you end them.')}
                    checked={rolling}
                    onChange={(e) => setRolling(e.currentTarget.checked)}
                  />
                  {league && (
                    <LeagueSetup
                      league={leagueConfig}
                      options={mex}
                      onOptions={(values) => setMex((current) => ({ ...current, ...values }))}
                      onLeague={(values) =>
                        setLeagueConfig((current) => ({ ...current, ...values }))
                      }
                      players={entries.length}
                      rounds={rolling ? 0 : Number(rounds) || 0}
                      teams={rules.builder}
                      fixedSides={rules.teamMode}
                    />
                  )}
                  {league && (
                    <LeagueOptionFields
                      value={leagueConfig}
                      onChange={setLeagueConfig}
                      fixedSides={rules.teamMode}
                    />
                  )}
                  {!league && (
                    <FindSetup
                      value={mex}
                      onChange={setMex}
                      fixedTeams={rules.teamMode}
                      context={{
                        players: entries.length,
                        courts: useCourts ? courtNames.length : null,
                        rounds: rolling ? 0 : Number(rounds) || 0,
                        points: Number(points) || 32,
                        onRounds: setRounds,
                        onPoints: setPoints,
                      }}
                    />
                  )}
                  <Accordion variant="contained" radius="lg">
                    <Accordion.Item value="advanced">
                      <Accordion.Control>{tx('Advanced settings')}</Accordion.Control>
                      <Accordion.Panel>
                        <MexicanoOptionFields
                          value={mex}
                          onChange={setMex}
                          fixedTeams={rules.teamMode}
                          league={league}
                        />
                      </Accordion.Panel>
                    </Accordion.Item>
                  </Accordion>
                </Stack>
              )}
              {kind === 'group_playoff' && (
                <Stack gap="sm">
                  <SimpleGrid cols={{ base: 2, xs: 3 }} spacing="sm">
                    <NumberInput
                      label={tx('Groups')}
                      min={1}
                      max={32}
                      allowDecimal={false}
                      required
                      value={groups}
                      onChange={setGroups}
                    />
                    <StatTile label={tx('Group sizes')} value={perGroup} />
                    {rules.teamMode ? (
                      <StatTile
                        testId="group-matches-per-side"
                        label={rules.builder ? tx('Matches per team') : tx('Matches per player')}
                        value={matchesPerSide(perGroupSizes)}
                      />
                    ) : (
                      <StatTile
                        testId="group-rests"
                        label={tx('Rests per round')}
                        value={restsPerRound(perGroupSizes)}
                      />
                    )}
                  </SimpleGrid>
                  {!rules.teamMode ? (
                    <InfoHeading title={tx('Rounds in the groups')}>
                      {tx(
                        'Partners change every round. In each round, a player plays one match or rests. You decide when to stop and start the play-offs.',
                      )}
                    </InfoHeading>
                  ) : (
                    perGroupMin !== perGroupMax && (
                      <InfoHeading title={tx('Groups of different sizes')}>
                        {tx(
                          'In a larger group, each side plays more matches. The order across groups starts with the number of wins, so a larger group has an advantage.',
                        )}
                      </InfoHeading>
                    )
                  )}
                  <Accordion variant="contained" radius="lg">
                    <Accordion.Item value="groups">
                      <Accordion.Control>{tx('Group names and draw')}</Accordion.Control>
                      <Accordion.Panel>
                        <Stack gap="md">
                          <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="xs">
                            {groupNames.map((_, i) => (
                              <TextInput
                                key={i}
                                aria-label={tx('Group {n} name', { n: i + 1 })}
                                placeholder={defaultGroupName(i)}
                                value={groupLabels[i] ?? ''}
                                onChange={(e) => {
                                  const next = [...groupLabels];
                                  next[i] = e.currentTarget.value;
                                  setGroupLabels(next);
                                }}
                              />
                            ))}
                          </SimpleGrid>
                          <GroupDraw
                            names={entries}
                            groupNames={groupNames}
                            strengths={entryStrengths}
                            fixedSides={rules.teamMode}
                            value={activeDraw}
                            onChange={(next) =>
                              setDraw(next ? { sig: drawSig, groups: next } : null)
                            }
                          />
                        </Stack>
                      </Accordion.Panel>
                    </Accordion.Item>
                  </Accordion>
                </Stack>
              )}
              {kind === 'playoff' && (
                <Stack gap="sm">
                  <PlayoffOptions
                    value={playoff}
                    onChange={setPlayoff}
                    teams={entries.length}
                    allowEspejo={!lobby}
                  />
                  <Group>
                    <PlayoffPreview
                      names={entries}
                      format={poChoice.format}
                      winners={poChoice.winners}
                      thirdPlace={poChoice.thirdPlace}
                      title={name}
                    />
                  </Group>
                </Stack>
              )}
            </Stack>
          </Fieldset>
          <Fieldset legend={tx('Visibility')}>
            <Stack>
              <Switch
                label={tx('List publicly')}
                checked={isPublic}
                onChange={(e) => setPublic(e.currentTarget.checked)}
              />
              {lobby && emailStatus.data?.configured && (
                <Switch
                  label={tx('Email the players when the tournament is created')}
                  checked={notify}
                  onChange={(e) => setNotify(e.currentTarget.checked)}
                />
              )}
            </Stack>
          </Fieldset>
          {lobby && selected.size === 0 && (
            <Notice tone="warning">{tx('Select at least two registrants to convert.')}</Notice>
          )}
        </Stack>
        {compact ? (
          <>
            {!phone && (
              <Paper p="md" aria-label={tx('Summary')}>
                <SimpleGrid cols={4} spacing="sm">
                  {tiles}
                </SimpleGrid>
                {pozoSummary}
                {minWarning}
              </Paper>
            )}
            <ActionBarSpacer />
            <ActionBar>{submit}</ActionBar>
          </>
        ) : (
          <Paper p="md" className={classes.summary} aria-label={tx('Summary')}>
            <Stack gap="md">
              <Text variant="eyebrow">{tx('Summary')}</Text>
              {tiles}
              {pozoSummary}
              {minWarning}
              {submit}
            </Stack>
          </Paper>
        )}
      </div>
    </form>
  );
}
