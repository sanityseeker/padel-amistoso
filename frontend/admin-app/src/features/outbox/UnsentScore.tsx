import { useCallback, useEffect, useState } from 'react';
import { Button, Group, Loader, Stack, Text } from '@mantine/core';
import { t as tx, useLocale } from '../../i18n';
import { formatScore } from '../../admin/tournament/scoring';
import type { Match } from '../../types';
import { Notice, type NoticeTone } from '../../ui/Notice';
import type { Lifecycle } from '../player/eventData';
import { expectedOf, flush, matchChanged, reconcile, sameTeams } from './send';
import { markShown, remove, update, type OutboxItem } from './store';
import { unsentScore } from './text';
import { useBusy } from './useOutbox';

// Two taps in place, as "Clear result" does: a score is never dropped by one stray tap.
export function DiscardButton({ item }: { item: OutboxItem }) {
  useLocale();
  const [sure, setSure] = useState(false);
  return (
    <Button
      size="touch"
      color="red"
      variant={sure ? 'light' : 'subtle'}
      onClick={() => (sure ? remove(item) : setSure(true))}
    >
      {sure ? tx('Confirm: discard') : tx('Discard')}
    </Button>
  );
}

const sendNow = (item: OutboxItem) => {
  update(item, { state: 'pending', error: undefined });
  void flush(item.role);
};

// Counts the notice as on screen only while it has a layout box, so the banner returns for one that is
// hidden (an inactive tab, a closed section).
function watchShown(id: string, node: HTMLElement) {
  let unmark: (() => void) | undefined;
  const check = () => {
    const visible = node.getClientRects().length > 0;
    if (visible && !unmark) unmark = markShown(id);
    else if (!visible && unmark) {
      unmark();
      unmark = undefined;
    }
  };
  check();
  const observer = new ResizeObserver(check);
  observer.observe(node);
  return () => {
    observer.disconnect();
    unmark?.();
  };
}

/** The state of an unsent score on its match. */
export function UnsentScore({
  item,
  match,
  onEdit,
  viewer,
  lifecycle,
}: {
  item: OutboxItem;
  match: Match;
  /** Organizer: open the score form again. */
  onEdit?: () => void;
  /** The player id looking at this match. */
  viewer?: string;
  lifecycle?: Lifecycle;
}) {
  useLocale();
  const busy = useBusy(item.id);
  const onScreen = useCallback(
    (node: HTMLDivElement | null) => (node ? watchShown(item.id, node) : undefined),
    [item.id],
  );

  useEffect(() => {
    if (busy) return;
    const verdict = reconcile(item, match);
    if (verdict === 'remove') remove(item);
    else if (verdict === 'confirm') {
      update(item, {
        resent: true,
        state: 'pending',
        body: { ...item.body, expected: expectedOf(match) },
      });
      void flush(item.role);
    }
  }, [busy, item, match]);

  // The form that sends it is still open.
  if (busy === 'first') return null;

  const yours = unsentScore(item);
  const player = item.role === 'player';
  const reviewed = !!match.format_review;
  const recorded = reviewed
    ? formatScore(match.review_score ?? null, match.review_sets ?? null, item.decider)
    : match.score
      ? formatScore(match.score, match.sets, match.effective_decider ?? item.decider)
      : null;
  // The buttons wait for the refetch, so the person decides about the score that is there.
  const fresh = matchChanged(item, match);
  const edit = onEdit && (
    <Button size="touch" variant="default" onClick={onEdit}>
      {tx('Edit')}
    </Button>
  );
  const sendButton = (
    <Button size="touch" variant="light" loading={!!busy} onClick={() => sendNow(item)}>
      {tx('Send now')}
    </Button>
  );
  const useMine = (label: string) => (
    <Button
      size="touch"
      variant="light"
      disabled={!fresh}
      loading={!!busy}
      onClick={() => {
        update(item, { body: { ...item.body, expected: expectedOf(match) } });
        sendNow(item);
      }}
    >
      {label}
    </Button>
  );
  const keep = (
    <Button size="touch" variant="default" disabled={!fresh} onClick={() => remove(item)}>
      {tx('Keep the recorded score')}
    </Button>
  );

  let tone: NoticeTone = 'warning';
  let lines: string[];
  let actions;
  if (item.state === 'conflict') {
    tone = 'danger';
    lines = recorded
      ? [
          tx('Another score was recorded.'),
          tx('Recorded: {score}', { score: recorded }),
          tx('Yours: {score}', { score: yours }),
        ]
      : [tx('The match changed. It has no score now.'), tx('Yours: {score}', { score: yours })];
    if (!sameTeams(item.body.expected, match)) lines.push(tx('The teams of this match changed.'));
    if (!player)
      actions = (
        <>
          {useMine(tx('Use my score'))}
          {keep}
        </>
      );
    else if (recorded) {
      actions = keep;
      if (lifecycle === 'confirm') lines.push(tx('Correct the recorded score if it is wrong.'));
      else if (lifecycle === 'final') lines.push(tx('Ask the organizer to change it.'));
    } else
      actions = (
        <>
          {useMine(tx('Send my score'))}
          <DiscardButton item={item} />
        </>
      );
  } else if (item.state === 'login') {
    lines = [
      tx('Not sent yet: {score}', { score: yours }),
      player && viewer && viewer !== item.actor
        ? tx('Log in as the player who entered it.')
        : tx('Log in again to send it.'),
    ];
    actions = <DiscardButton item={item} />;
  } else if (item.state === 'rejected') {
    tone = 'danger';
    lines = [tx(item.error ?? ''), tx('Yours: {score}', { score: yours })];
    actions = (
      <>
        {edit}
        {sendButton}
        <DiscardButton item={item} />
      </>
    );
  } else {
    lines = [tx('Not sent yet: {score}', { score: yours })];
    actions = (
      <>
        {sendButton}
        {edit}
        <DiscardButton item={item} />
      </>
    );
  }
  return (
    <Notice ref={onScreen} tone={tone} data-testid="unsent-score" data-state={item.state}>
      <Stack gap="xs">
        <Stack gap={2}>
          {lines.map((line, i) => (
            <Group key={line} gap="xs" wrap="nowrap">
              {i === 0 && busy && <Loader size="xs" />}
              <Text size="sm" fw={i === 0 ? 600 : undefined}>
                {line}
              </Text>
            </Group>
          ))}
        </Stack>
        <Group gap="xs">{actions}</Group>
      </Stack>
    </Notice>
  );
}
