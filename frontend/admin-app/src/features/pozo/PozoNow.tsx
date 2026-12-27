// What a Pozo player needs first: the court, the way there, partner and opponents, the clock and the
// score. On the Hub card and on the event page.
import type { ReactNode } from 'react';
import { Group, Paper, Stack, Text } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import { PlayerNames } from '../../ui/PlayerName';
import type { PlayerMatch } from '../../player/types';
import type { TournamentStatus } from '../../types';
import { sideOf, type EventData, type ScoringEntry } from '../player/eventData';
import { MatchActions } from '../player/MatchActions';
import { HubRoundTimer } from '../roundtimer/ViewerTimer';
import { asPozo, entryNames, entryOf, type Move, type PozoStatus } from './model';

const HEADLINE: Record<Move, (court: string) => string> = {
  up: (court) => tx('You move up to {court}', { court }),
  down: (court) => tx('You move down to {court}', { court }),
  stay: (court) => tx('You stay on {court}', { court }),
  back: (court) => tx('You are back on {court}', { court }),
  new: (court) => tx('You join on {court}', { court }),
};

const statusOf = (data: EventData) => asPozo(data.status as unknown as TournamentStatus);

/** Whether the event has a round to show this player. A hidden schedule shows none. */
export const hasPozoNow = (data: EventData) =>
  data.context === 'pozo' &&
  !data.finished &&
  !data.withdrawn &&
  !data.tv.hide_schedule &&
  !!statusOf(data).current_round;

/** The player's match of the round in play. */
export function currentLadderMatch(data: EventData): PlayerMatch | undefined {
  const round = statusOf(data).current_round;
  return data.matches.find((m) => m.round_number === round && !data.historyIds.has(m.id));
}

export function PozoNow({
  entry,
  data,
  token,
  onPlayer,
  compact = false,
  contacts,
}: {
  entry: ScoringEntry;
  data: EventData;
  token: string | null;
  onPlayer?: (id: string) => void;
  /** Inside the Hub card: no frame of its own, and the card already names the round. */
  compact?: boolean;
  /** Contacts the players of this match shared. */
  contacts?: (match: PlayerMatch) => ReactNode;
}) {
  useLocale();
  const status: PozoStatus = statusOf(data);
  const names = entryNames(status);
  const me = entryOf(status.team_roster, entry.player_id);
  const match = currentLadderMatch(data);
  const info = status.round_players[me];
  const side = match && sideOf(match, data.expand, entry.player_id);
  const court = match?.court ?? '';
  const partner = info?.partner_id ? names.get(info.partner_id) : undefined;
  const against = match && side ? (side === 1 ? match.team2 : match.team1) : [];
  const againstIds = match && side ? (side === 1 ? match.team2_ids : match.team1_ids) : [];
  const resting = !match && status.resting.includes(me);
  const back = returnCourt(status);
  // From the player's side. A score that still waits for the other side shows too: it is what they
  // are asked to confirm.
  const score = match?.score && side ? [match.score[side - 1], match.score[2 - side]] : null;
  const result = score?.join('–') ?? '';

  const body = (
    <Stack gap="xs">
      <Group justify="space-between" align="flex-start" wrap="nowrap" gap="sm">
        {compact ? (
          <span />
        ) : (
          <Text variant="eyebrow">
            {status.num_rounds
              ? tx('Round {round} of {total}', {
                  round: status.current_round,
                  total: status.num_rounds,
                })
              : tx('Round {round}', { round: status.current_round })}
          </Text>
        )}
        <HubRoundTimer tid={entry.entity_id} status={status} />
      </Group>
      <Text
        fw={700}
        fz={compact ? 'lg' : '1.5rem'}
        lh={1.2}
        style={{ overflowWrap: 'anywhere' }}
        data-testid="pozo-headline"
      >
        {status.rounds_ended
          ? tx('The rounds are over.')
          : resting
            ? back
              ? tx('You rest this round. You return on {court}.', { court: back })
              : tx('You rest this round.')
            : match
              ? info?.move
                ? HEADLINE[info.move](court)
                : tx('You play on {court}', { court })
              : tx('You sit out this round')}
      </Text>
      {match && (
        <Stack gap={2}>
          {partner && (
            <Text fw={info?.new_partner ? 700 : 400} data-testid="pozo-partner">
              {info?.new_partner
                ? tx('New partner: {name}', { name: partner })
                : tx('Partner: {name}', { name: partner })}
            </Text>
          )}
          <Text data-testid="pozo-against" style={{ overflowWrap: 'anywhere' }}>
            {tx('Against')}
            {': '}
            <PlayerNames
              names={against}
              ids={againstIds}
              onPlayer={onPlayer ? (id) => onPlayer(id) : undefined}
            />
          </Text>
          {score && (
            <Text fw={700} data-testid="pozo-result">
              {match.status !== 'completed'
                ? tx('Submitted score: {score}', { score: result })
                : match.walkover
                  ? tx('Walkover')
                  : `${score[0]! > score[1]! ? tx('Won') : tx('Lost')} ${result}`}
            </Text>
          )}
          {match.comment && (
            <Text size="sm" c="dimmed" data-testid="match-comment">
              {match.comment}
            </Text>
          )}
        </Stack>
      )}
      {match && contacts?.(match)}
      {match && <MatchActions match={match} entry={entry} data={data} token={token} />}
      {status.next_round_shuffled && !status.rounds_ended && (
        <Text size="sm" fw={600} c="var(--mantine-color-orange-text)">
          {tx('New partners in the next round')}
        </Text>
      )}
    </Stack>
  );
  return (
    <div data-testid="pozo-now" data-match-id={match?.id}>
      {compact ? body : <Paper p="md">{body}</Paper>}
    </div>
  );
}

/** Where the resting entries come back. The next round takes the courts as they are set now. */
function returnCourt(status: PozoStatus): string {
  const position = status.return_position;
  return position ? (status.courts?.[position - 1]?.name ?? '') : '';
}
