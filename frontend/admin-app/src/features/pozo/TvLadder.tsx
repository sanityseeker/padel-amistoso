// The courts of a Pozo round on the spectator screen: a ladder read from across a hall, top court
// first. Results stay until the next round is drawn.
import type { CSSProperties, ReactNode } from 'react';
import { Group, Stack, Text, UnstyledButton } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import type { Match, TvSettings } from '../../types';
import { StatusBadge } from '../../ui';
import { TvRoundTimer } from '../roundtimer/ViewerTimer';
import { toMatchView } from '../tournaments/adapters';
import { MoveIcon } from './CourtCard';
import { entryNames, entryOf, type LadderMatch, type PozoStatus } from './model';
import classes from './TvLadder.module.css';

/** Up to this many courts make one column; more are read down two columns. */
const ONE_COLUMN = 5;

export function TvLadder({
  tid,
  status,
  matches,
  settings,
  playerId,
  onCard,
  footer,
}: {
  tid: string;
  status: PozoStatus;
  /** The current round, completed matches included. */
  matches: LadderMatch[];
  settings: TvSettings;
  /** The signed-in player, whose court is marked. */
  playerId: string | undefined;
  onCard: (id: string) => void;
  /** Score actions of the signed-in player's own match. */
  footer: (match: Match) => ReactNode;
}) {
  useLocale();
  const names = entryNames(status);
  const mine = playerId ? entryOf(status.team_roster, playerId) : undefined;
  const courts = [...matches].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  const columns = courts.length > ONE_COLUMN ? 2 : 1;
  const resting = status.resting.map((id) => names.get(id)).join(', ');
  const back = courts.find((m) => m.position === status.return_position)?.court;

  if (!status.current_round)
    return (
      <Text c="dimmed" fz="var(--fs-tv-lg)">
        {tx('Ready to start')}
      </Text>
    );

  const team = (m: Match, side: 0 | 1) => {
    const list = side ? m.team2 : m.team1;
    const ids = (side ? m.team2_ids : m.team1_ids) ?? [];
    return (
      <div className={classes.team} data-side={side + 1} data-testid={`tv-team-${side + 1}`}>
        {list.map((name, i) => {
          const id = ids[i] ?? '';
          const move = status.round_players[id]?.move;
          return (
            <span key={id || name} className={classes.member}>
              {move && <MoveIcon move={move} />}
              <UnstyledButton className={classes.name} onClick={() => onCard(id)}>
                {name}
              </UnstyledButton>
            </span>
          );
        })}
      </div>
    );
  };

  return (
    <Stack gap="sm">
      <Group justify="space-between" align="center" gap="md">
        <Stack gap={4}>
          <Group gap="sm">
            <Text fw={700} fz="var(--fs-tv-xl)" lh={1.1} data-testid="tv-pozo-round">
              {status.num_rounds
                ? tx('Round {round} of {total}', {
                    round: status.current_round,
                    total: status.num_rounds,
                  })
                : tx('Round {round}', { round: status.current_round })}
            </Text>
            {status.round_shuffled && (
              <StatusBadge
                tone="info"
                size="xl"
                fz="var(--fs-tv-md)"
                h="auto"
                py={4}
                maw="100%"
                classNames={{ label: classes.badge }}
              >
                {tx('New partners this round')}
              </StatusBadge>
            )}
            {status.next_round_shuffled && (
              <StatusBadge
                tone="warning"
                size="xl"
                fz="var(--fs-tv-md)"
                h="auto"
                py={4}
                maw="100%"
                classNames={{ label: classes.badge }}
              >
                {tx('New partners in the next round')}
              </StatusBadge>
            )}
          </Group>
          {resting && (
            <Text fz="var(--fs-tv-md)" fw={600} data-testid="tv-resting">
              {back && !status.rounds_ended
                ? tx('Rest: {names} (next: court {court})', {
                    names: resting,
                    court: status.return_position,
                  })
                : tx('Rest: {names}', { names: resting })}
            </Text>
          )}
        </Stack>
        <TvRoundTimer tid={tid} status={status} />
      </Group>
      <ol
        className={classes.board}
        data-columns={columns}
        data-testid="tv-ladder"
        style={
          {
            '--rows': Math.max(1, Math.ceil(courts.length / columns)),
            '--cols': columns,
          } as CSSProperties
        }
      >
        {courts.map((m) => {
          const view = toMatchView(m, settings, 'pozo');
          const yours = !!mine && [...(m.team1_ids ?? []), ...(m.team2_ids ?? [])].includes(mine);
          const actions = yours ? footer(m) : null;
          return (
            <li
              key={m.id}
              className={classes.row}
              data-testid="tv-ladder-court"
              data-position={m.position}
              data-match-id={m.id}
              data-status={m.status}
              data-yours={yours ? '' : undefined}
            >
              <div className={classes.court}>
                <span className={classes.position}>{m.position}</span>
                {m.position === 1 && <span className={classes.top}>{tx('Top court')}</span>}
                <span className={classes.courtName}>{m.court}</span>
              </div>
              {team(m, 0)}
              <div className={classes.score} data-testid="tv-score">
                {m.walkover ? tx('W/O') : m.score ? `${m.score[0]}–${m.score[1]}` : tx('vs')}
              </div>
              {team(m, 1)}
              {(view.flags.length > 0 || actions || m.comment) && (
                <div className={classes.extra}>
                  <Group gap={6} justify="center">
                    {view.flags.map((f) => (
                      <StatusBadge key={f.key} tone={f.tone} variant={f.variant ?? 'light'}>
                        {f.label}
                      </StatusBadge>
                    ))}
                  </Group>
                  {m.comment && (
                    <Text size="sm" c="dimmed" data-testid="match-comment">
                      {m.comment}
                    </Text>
                  )}
                  {actions}
                </div>
              )}
            </li>
          );
        })}
      </ol>
    </Stack>
  );
}
