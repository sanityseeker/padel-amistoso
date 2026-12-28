import { Button, Drawer, Group, Stack, Switch, Tabs, Text } from '@mantine/core';
import { useMediaQuery } from '@mantine/hooks';
import { useState } from 'react';
import { leagueApi, write } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import type { TournamentStatus, TvSettings, WorkspaceTournament } from '../../types';
import { ErrorState, Loading } from '../../components';
import { PairingBalance, WalkoverWinSwitch } from '../../features/mexicano/MexicanoOptions';
import { LeagueSetup } from '../../features/mexicano/LeagueSetup';
import { DialogEscapeLock } from '../../features/mexicano/FindSetup';
import { Notice, Section, SectionHelp } from '../../ui';
import { useAdminMutation } from '../../useAdminMutation';
import { LadderSettings } from '../../features/pozo/LadderSettings';
import { asPozo } from '../../features/pozo/model';
import type { TournamentPrefix } from '../tournament/query';
import { AliasEditor } from './AliasEditor';
import { Collaborators } from './Collaborators';
import { CommunicateSection } from './CommunicateSection';
import { CourtsSection, MexicanoSettings } from './CourtsSection';
import { EventDetailsSection } from './EventDetailsSection';
import { PaymentSettingsForm, useAdminPayments } from './PaymentsPanel';
import { RatingSection } from './RatingSection';
import { ScopeEditor } from './ScopeEditor';
import { ScoringSection, TvSection, useTvPatch } from './ScoringSection';

export type SettingsTab = 'general' | 'scoring' | 'tv' | 'courts' | 'communicate' | 'payments';

const HELP_KEY = 'amistoso-settings-help';
const readHelp = () => {
  try {
    return localStorage.getItem(HELP_KEY) !== 'off';
  } catch {
    return true;
  }
};

// The tournament settings drawer: one place for everything that used to be spread across the
// legacy Settings card. Tabs are grouped by task; the drawer is a bottom sheet on phones.
export function TournamentSettings({
  tournament,
  status,
  settings,
  prefix,
  isOwnerOrAdmin,
  initialTab = 'general',
  onOpenPayments,
  onClose,
}: {
  tournament: WorkspaceTournament;
  status: TournamentStatus;
  settings: TvSettings;
  prefix: TournamentPrefix;
  /** Co-editors cannot manage co-editors, move the community or recalculate ELO. */
  isOwnerOrAdmin: boolean;
  initialTab?: SettingsTab;
  /** Closes the drawer and shows the workspace Payments tab. */
  onOpenPayments?: () => void;
  onClose: () => void;
}) {
  useLocale();
  const phone = !!useMediaQuery('(max-width: 767px)', false, { getInitialValueInEffect: false });
  const [tab, setTab] = useState<string>(initialTab);
  const [help, setHelp] = useState(readHelp);
  const [escapeLocked, setEscapeLocked] = useState(false);
  const id = tournament.id;
  const invalidate = [
    ['admin', 'tournaments'],
    ['admin', 'tournament', id],
  ];
  const visibility = useAdminMutation({
    request: (value: boolean) => write(`/tournaments/${id}/public`, { public: value }, 'PATCH'),
    invalidate,
    success: 'Visibility updated',
  });
  const leagueSettings = useAdminMutation({
    request: (changes: Parameters<typeof leagueApi.settings>[1]) => leagueApi.settings(id, changes),
    invalidate,
    success: 'Settings saved',
  });
  const tvPatch = useTvPatch(id);
  const payments = useAdminPayments(`/tournaments/${id}`);
  const hasPlayoffs = prefix === 'po' || status.phase === 'playoffs' || prefix === 'gp';
  const sections = [
    { value: 'general', label: tx('General') },
    { value: 'scoring', label: tx('Scoring') },
    { value: 'tv', label: tx('TV screen') },
    {
      value: 'courts',
      label:
        status.mode === 'league'
          ? tx('Pairing')
          : prefix === 'pozo' && status.phase === 'rounds'
            ? tx('Courts and rounds')
            : prefix === 'mex'
              ? tx('Courts and pairing')
              : tx('Courts'),
    },
    { value: 'communicate', label: tx('Notifications') },
    { value: 'payments', label: tx('Payments') },
  ];
  return (
    <Drawer
      opened
      onClose={onClose}
      closeOnEscape={!escapeLocked}
      position={phone ? 'bottom' : 'right'}
      size={phone ? '92%' : 'min(860px, 100vw)'}
      title={tx('Tournament settings')}
      padding="md"
      closeButtonProps={{ 'aria-label': tx('Close') }}
    >
      <Switch
        size="sm"
        mb="md"
        label={tx('Show help')}
        checked={help}
        onChange={(e) => {
          setHelp(e.currentTarget.checked);
          try {
            localStorage.setItem(HELP_KEY, e.currentTarget.checked ? 'on' : 'off');
          } catch {
            /* The switch still works for this visit. */
          }
        }}
      />
      <DialogEscapeLock.Provider value={setEscapeLocked}>
        <SectionHelp.Provider value={help}>
          <Tabs
            value={tab}
            onChange={(v) => setTab(v ?? 'general')}
            keepMounted={false}
            orientation={phone ? 'horizontal' : 'vertical'}
            variant={phone ? 'default' : 'pills'}
          >
            <Tabs.List
              mr={phone ? 0 : 'lg'}
              mb={phone ? 'md' : 0}
              miw={phone ? undefined : 170}
              w={phone ? '100%' : undefined}
              style={{
                alignSelf: 'flex-start',
                flexWrap: phone ? 'wrap' : undefined,
              }}
            >
              {sections.map((s) => (
                <Tabs.Tab
                  key={s.value}
                  value={s.value}
                  style={{
                    justifyContent: 'flex-start',
                    flex: phone ? '1 1 30%' : undefined,
                    minWidth: phone ? 0 : undefined,
                    whiteSpace: phone ? 'normal' : undefined,
                  }}
                >
                  {s.label}
                </Tabs.Tab>
              ))}
            </Tabs.List>
            <Tabs.Panel flex={1} miw={0} value="general">
              <Stack gap="md">
                <EventDetailsSection tournament={tournament} />
                <Section
                  title={tx('Visibility')}
                  description={tx('Public events are listed on the Events page.')}
                >
                  <Switch
                    label={tx('List publicly')}
                    checked={tournament.public}
                    disabled={visibility.isPending}
                    onChange={(e) => visibility.mutate(e.currentTarget.checked)}
                  />
                  <Switch
                    label={tx('Hide the schedule from players')}
                    description={tx(
                      'Players and the TV screen see only played matches. Groups and the bracket stay hidden until you turn this off.',
                    )}
                    checked={settings.hide_schedule ?? false}
                    disabled={tvPatch.isPending}
                    onChange={(e) => tvPatch.mutate({ hide_schedule: e.currentTarget.checked })}
                  />
                </Section>
                <Section title={tx('Public address')}>
                  <AliasEditor
                    base={`/tournaments/${id}`}
                    publicPath="tv"
                    alias={tournament.alias}
                    id={id}
                    invalidate={invalidate}
                  />
                </Section>
                <Section
                  title={tx('Community, club and season')}
                  description={tx(
                    'Moving a tournament changes whose ratings and leaderboards it counts for.',
                  )}
                >
                  <ScopeEditor
                    base={`/tournaments/${id}`}
                    scope={{
                      community_id: tournament.community_id,
                      club_id: tournament.club_id,
                      season_id: tournament.season_id ?? null,
                    }}
                    invalidate={invalidate}
                    canMoveCommunity={isOwnerOrAdmin}
                  />
                </Section>
                <Section
                  title={tx('Co-editors')}
                  description={tx('Other organizers who can run this tournament with you.')}
                >
                  <Collaborators base={`/tournaments/${id}`} canManage={isOwnerOrAdmin} />
                </Section>
                {isOwnerOrAdmin && <RatingSection tid={id} inClub={!!tournament.club_id} />}
              </Stack>
            </Tabs.Panel>
            <Tabs.Panel flex={1} miw={0} value="scoring">
              <Stack gap="md">
                {status.league_config && (
                  <Section
                    title={tx('League standings')}
                    description={tx('Applies at once, also to walkovers already in the table.')}
                  >
                    <WalkoverWinSwitch
                      checked={status.league_config.walkover_win_counts}
                      disabled={leagueSettings.isPending}
                      onChange={(value) => leagueSettings.mutate({ walkover_win_counts: value })}
                    />
                  </Section>
                )}
                <ScoringSection
                  tid={id}
                  prefix={prefix}
                  settings={settings}
                  ladderUnit={
                    prefix === 'pozo' && status.phase === 'rounds' ? asPozo(status).unit : undefined
                  }
                />
              </Stack>
            </Tabs.Panel>
            <Tabs.Panel flex={1} miw={0} value="tv">
              <TvSection
                tid={id}
                settings={settings}
                hasCourts={(status.courts?.length ?? 0) > 0}
                hasPlayoffs={hasPlayoffs}
                mexicano={prefix === 'mex'}
                groups={prefix === 'gp'}
              />
            </Tabs.Panel>
            <Tabs.Panel flex={1} miw={0} value="courts">
              <Stack gap="md">
                {prefix === 'pozo' && status.phase === 'rounds' && (
                  <LadderSettings tid={id} status={asPozo(status)} />
                )}
                {/* A league has no courts (PATCH /mex/courts is refused). */}
                {status.mode !== 'league' && (
                  <CourtsSection tid={id} prefix={prefix} status={status} />
                )}
                {status.league_config && status.team_mode && (
                  <Section
                    title={tx('Opponents')}
                    description={tx('Applies from the next draft or regenerated round.')}
                  >
                    <LeagueSetup
                      league={status.league_config}
                      onLeague={(values) => leagueSettings.mutate(values)}
                      players={status.players?.length ?? 0}
                      rounds={status.num_rounds ?? 0}
                      // Fixed pairs in padel; tennis leagues with fixed sides are singles.
                      teams={status.sport !== 'tennis'}
                      fixedSides
                      running
                    />
                    <PairingBalance
                      value={status.league_config.pairing_closeness}
                      disabled={leagueSettings.isPending}
                      onChange={(value) => leagueSettings.mutate({ pairing_closeness: value })}
                    />
                  </Section>
                )}
                {prefix === 'mex' && <MexicanoSettings tid={id} status={status} />}
              </Stack>
            </Tabs.Panel>
            <Tabs.Panel flex={1} miw={0} value="communicate">
              <CommunicateSection kind="tournament" id={id} />
            </Tabs.Panel>
            <Tabs.Panel flex={1} miw={0} value="payments">
              {payments.isPending ? (
                <Loading />
              ) : payments.error ? (
                <ErrorState error={payments.error} retry={() => void payments.refetch()} />
              ) : (
                <Stack gap="md">
                  {payments.data.settings.fee_cents > 0 && onOpenPayments && (
                    <Notice>
                      <Group justify="space-between" gap="sm">
                        <Text size="sm">
                          {tx('Track who paid in the Payments tab of the tournament.')}
                        </Text>
                        <Button variant="default" size="compact-sm" onClick={onOpenPayments}>
                          {tx('Open payments')}
                        </Button>
                      </Group>
                    </Notice>
                  )}
                  <PaymentSettingsForm
                    key={JSON.stringify(payments.data.settings)}
                    base={`/tournaments/${id}`}
                    scope="tournament"
                    data={payments.data.settings}
                  />
                </Stack>
              )}
            </Tabs.Panel>
          </Tabs>
        </SectionHelp.Provider>
      </DialogEscapeLock.Provider>
    </Drawer>
  );
}
