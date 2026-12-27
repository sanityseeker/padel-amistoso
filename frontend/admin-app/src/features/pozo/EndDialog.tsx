// "End rounds": one dialog for what follows. A final starts from here; for more teams the choice is
// step 1 of a play-off start, whose seeding and start are those of every format.
import { useState, type ReactNode } from 'react';
import { Badge, Button, Group, Radio, SegmentedControl, Stack, Switch, Text } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { write } from '../../api';
import { PlayoffsDialog } from '../../admin/tournament/PlayoffsDialog';
import { t as tx, useLocale } from '../../i18n';
import type { TvSettings } from '../../types';
import { FormActions, InfoHeading, Notice, ResponsiveSheet } from '../../ui';
import { entryNames, serverMessage, type PozoStatus } from './model';
import { useRefresh } from './steps';

const CHOICES: Record<number, () => string> = {
  1: () => tx('Final'),
  2: () => tx('Semi-finals'),
  4: () => tx('Quarter-finals'),
};

function Choice({
  value,
  label,
  badge,
  children,
}: {
  value: string;
  label: string;
  badge?: string;
  children: ReactNode;
}) {
  return (
    <Radio.Card value={value} p="sm" radius="md" data-testid={`end-choice-${value}`}>
      <Group wrap="nowrap" align="flex-start" gap="sm">
        <Radio.Indicator />
        <Stack gap={2} miw={0}>
          <Group gap="xs">
            <Text fw={600}>{label}</Text>
            {badge && (
              <Badge variant="light" size="sm">
                {badge}
              </Badge>
            )}
          </Group>
          <Text size="sm" c="dimmed" component="div" style={{ overflowWrap: 'anywhere' }}>
            {children}
          </Text>
        </Stack>
      </Group>
    </Radio.Card>
  );
}

export function EndDialog({
  tid,
  status,
  settings,
  onClose,
}: {
  tid: string;
  status: PozoStatus;
  settings: TvSettings;
  onClose: () => void;
}) {
  useLocale();
  const refresh = useRefresh(tid);
  const client = useQueryClient();
  const courts = status.playoff_court_choices ?? [];
  const storedMode = settings.score_mode['pozo-playoff'] ?? 'points';
  const [chosen, setChosen] = useState<string>(courts.includes(1) ? '1' : 'finish');
  const [thirdPlace, setThirdPlace] = useState(false);
  const [mode, setMode] = useState<string>(storedMode);
  const [seeding, setSeeding] = useState(false);
  const playoffs = chosen !== 'finish';
  const count = playoffs ? Number(chosen) : 0;
  const thirdOn = thirdPlace && count > 1;
  // A final has two teams: there is nothing to seed.
  const direct = count === 1;

  const names = entryNames(status);
  const teamName = (ids: string[]) => ids.map((id) => names.get(id)).join(' & ');
  const teams = status.playoff_teams ?? [];
  const champions = teamName(
    status.leaderboard.filter((r) => r.rank === 1).map((r) => r.player_id),
  );
  const body = {
    advancing_player_ids: teams.slice(0, 2 * count).flat(),
    third_place: thirdOn,
  };

  const confirm = useMutation({
    mutationFn: async () => {
      if (!playoffs) return write(`/tournaments/${tid}/pozo/finish`);
      // The seeding preview needs ended rounds; "Undo end of rounds" takes this back.
      const ended =
        !status.rounds_ended &&
        (await write<{ ended_now: boolean }>(`/tournaments/${tid}/pozo/end`)).ended_now;
      try {
        if (mode !== storedMode)
          await write(
            `/tournaments/${tid}/tv-settings`,
            { score_mode: { 'pozo-playoff': mode } },
            'PATCH',
          );
        // The pairs as shown: the server refuses when they are not the current ones.
        if (direct)
          await write(`/tournaments/${tid}/pozo/start-playoffs`, {
            ...body,
            seed_order: teams.slice(0, 2),
          });
      } catch (error) {
        // "Start final" was one tap: a refused start must not leave the rounds ended.
        // The server refuses this once the play-offs run.
        if (direct && ended) await write(`/tournaments/${tid}/pozo/undo-end`).catch(() => {});
        throw error;
      }
    },
    onSuccess: () => {
      if (playoffs && !direct) return setSeeding(true);
      notifications.show({
        message: direct ? tx('Play-offs started') : tx('Tournament updated'),
        color: 'green',
      });
      void client.invalidateQueries({ queryKey: ['admin', 'tournaments'] });
      onClose();
    },
    onSettled: refresh,
  });

  if (seeding)
    return (
      <PlayoffsDialog
        tid={tid}
        title={tx('End rounds')}
        prefix="pozo"
        preset={{ body, thirdPlace: thirdOn, onBack: () => setSeeding(false) }}
        onClose={onClose}
      />
    );

  return (
    <ResponsiveSheet opened onClose={onClose} title={tx('End rounds')}>
      <Stack data-testid="end-dialog">
        {courts.length > 0 && (
          <InfoHeading title={tx('What comes next?')} topic={tx('Play-offs')}>
            {status.team_mode
              ? tx(
                  'The last result moves the teams once more. The final is between the two teams then on court 1: the winners of court 1 and of court 2.',
                )
              : tx(
                  'The last result moves the players once more. The final is between the winners of court 1 and of court 2. Pairs of the last round stay together. If a partner has left, the player gets the one who rested longest, else the last of the table.',
                )}
          </InfoHeading>
        )}
        <Radio.Group value={chosen} onChange={setChosen} aria-label={tx('What comes next?')}>
          <Stack gap="xs">
            {courts.map((n) => (
              <Choice
                key={n}
                value={String(n)}
                label={CHOICES[n]?.() ?? ''}
                badge={n === 1 ? tx('Recommended') : undefined}
              >
                {n === 1
                  ? teams
                      .slice(0, 2)
                      .map(teamName)
                      .join(` ${tx('vs')} `)
                  : teams.slice(0, 2 * n).map((team) => (
                      <div key={team[0]} data-testid="end-team">
                        {teamName(team)}
                      </div>
                    ))}
              </Choice>
            ))}
            <Choice value="finish" label={tx('Finish without play-offs')}>
              {tx('Champions: {names}', { names: champions })}
            </Choice>
          </Stack>
        </Radio.Group>
        {count > 1 && (
          <Switch
            label={tx('Third-place match')}
            checked={thirdPlace}
            onChange={(e) => setThirdPlace(e.currentTarget.checked)}
          />
        )}
        {playoffs && (
          <Group justify="space-between" gap="xs">
            <Text size="sm" fw={500}>
              {tx('Score in')}
            </Text>
            <SegmentedControl
              value={mode}
              onChange={setMode}
              aria-label={tx('Score in')}
              data={[
                { value: 'points', label: tx('Points') },
                { value: 'sets', label: tx('Sets') },
              ]}
            />
          </Group>
        )}
        {confirm.error && <Notice tone="danger">{serverMessage(confirm.error.message)}</Notice>}
        <FormActions sticky onCancel={onClose}>
          <Button loading={confirm.isPending} onClick={() => confirm.mutate()}>
            {!playoffs ? tx('Finish tournament') : direct ? tx('Start final') : tx('Next: seeding')}
          </Button>
        </FormActions>
      </Stack>
    </ResponsiveSheet>
  );
}
