import { useEffect, useState } from 'react';
import { Anchor, Box, Button, Group, Stack, Text } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useQueryClient } from '@tanstack/react-query';
import { Link, useLocation } from 'react-router-dom';
import { useAuth } from '../../auth';
import { t as tx, useLocale } from '../../i18n';
import { useFollowedTournament } from '../../shell/followTournament';
import { InfoHeading } from '../../ui/InfoHeading';
import { Notice } from '../../ui/Notice';
import { TV_SESSION_EVENT } from '../tv/useTvPlayer';
import { revealState } from './reveal';
import { flush, onOutboxResult } from './send';
import { busyOf, update, type OutboxItem, type Role } from './store';
import { unsentScore } from './text';
import { useOutboxItems, useShownIds } from './useOutbox';
import { DiscardButton } from './UnsentScore';

const RETRY_SECONDS = [5, 15, 30, 60];

const stateText = (item: OutboxItem) =>
  item.state === 'conflict'
    ? tx('Another score was recorded.')
    : item.state === 'login'
      ? tx('Log in again to send it.')
      : item.state === 'rejected'
        ? tx(item.error ?? '')
        : tx('Not sent yet');

// The unsent scores of this side of the app that no match on screen shows, also one whose match or
// tournament is gone.
function UnsentBanner({ role, items }: { role: Role; items: OutboxItem[] }) {
  useLocale();
  const [toggled, setOpen] = useState<boolean | null>(null);
  const decide = items.filter((item) => item.state === 'conflict').length;
  const waiting = items.length - decide;
  // A conflict is decided on its match, so its "Open event" link shows at once.
  const open = toggled ?? decide > 0;
  // A send run takes these states only.
  const sendable = items.some((item) => item.state === 'pending' || item.state === 'rejected');
  // The explanation is about sending: not for scores that only wait for a decision.
  const queued = items.some((item) => item.state === 'pending' || item.state === 'login');
  const title = [
    decide === 1 && tx('1 score needs your decision'),
    decide > 1 && tx('Scores that need your decision: {n}', { n: decide }),
    waiting === 1 && tx('1 score is not sent yet'),
    waiting > 1 && tx('Scores not sent yet: {n}', { n: waiting }),
  ]
    .filter(Boolean)
    .join(' · ');
  return (
    <Box maw={1100} w="100%" mx="auto" px={{ base: 'sm', md: 'md' }} pt="sm">
      <Notice tone="warning" data-testid="unsent-banner">
        <Stack gap="sm">
          <Group justify="space-between" gap="xs">
            {queued ? (
              <InfoHeading title={title} topic={tx('Unsent scores')}>
                {tx(
                  'The score is sent while this page is open. On iPhone, open the app again when you have a connection.',
                )}
              </InfoHeading>
            ) : (
              <Text size="sm" fw={600}>
                {title}
              </Text>
            )}
            <Group gap="xs">
              <Button
                size="compact-md"
                variant="subtle"
                aria-expanded={open}
                onClick={() => setOpen(!open)}
              >
                {open ? tx('Hide') : tx('Show')}
              </Button>
              {sendable && (
                <Button
                  size="compact-md"
                  variant="light"
                  onClick={() => {
                    for (const item of items)
                      if (item.state === 'rejected') update(item, { state: 'pending' });
                    void flush(role);
                  }}
                >
                  {tx('Send now')}
                </Button>
              )}
            </Group>
          </Group>
          {open &&
            items.map((item) => (
              <Group key={item.id} justify="space-between" gap="xs" data-testid="unsent-item">
                <Box miw={0} style={{ overflowWrap: 'anywhere' }}>
                  <Text size="sm" fw={600}>
                    {item.names[0]} {tx('vs')} {item.names[1]}: {unsentScore(item)}
                  </Text>
                  <Text size="sm">{stateText(item)}</Text>
                </Box>
                <Group gap="xs">
                  <Anchor
                    component={Link}
                    size="sm"
                    py={6}
                    state={revealState(item.matchId)}
                    to={
                      role === 'admin'
                        ? `/admin/t/${item.tid}`
                        : `/player/matches/tournament/${item.tid}`
                    }
                  >
                    {tx('Open event')}
                  </Anchor>
                  <DiscardButton item={item} />
                </Group>
              </Group>
            ))}
        </Stack>
      </Notice>
    </Box>
  );
}

function Outbox({ role, tid }: { role: Role; tid?: string }) {
  useLocale();
  const client = useQueryClient();
  const { hasToken, user } = useAuth();
  const all = useOutboxItems(role);
  const shown = useShownIds(role).split(' ');
  const mine = tid ? all.filter((item) => item.tid === tid) : all;
  // The organizer's scores need a stored login; the list shows without one.
  const canSend = role === 'player' || hasToken;
  const waiting = mine.some((item) => item.state === 'pending');

  useEffect(
    () =>
      onOutboxResult((item, outcome) => {
        const keys =
          item.role === 'admin'
            ? [
                ['admin', 'tournament', item.tid],
                ['admin', 'tournaments'],
              ]
            : [['player']];
        for (const queryKey of [...keys, ['public', 'tv', item.tid]])
          void client.invalidateQueries({ queryKey });
        if (outcome === 'sent')
          notifications.show({
            color: 'green',
            message: tx('Score sent: {names}', { names: item.names.join(` ${tx('vs')} `) }),
          });
      }),
    [client],
  );

  // Page load, a new login, the network or the tab coming back. `navigator.onLine` is not trusted.
  useEffect(() => {
    if (!canSend) return;
    const run = () => void flush(role, tid);
    const visible = () => document.visibilityState === 'visible' && run();
    const loggedIn = () => void flush(role, tid, true);
    loggedIn();
    window.addEventListener('online', run);
    window.addEventListener('pageshow', run);
    document.addEventListener('visibilitychange', visible);
    window.addEventListener('player-session-changed', loggedIn);
    window.addEventListener(TV_SESSION_EVENT, loggedIn);
    return () => {
      window.removeEventListener('online', run);
      window.removeEventListener('pageshow', run);
      document.removeEventListener('visibilitychange', visible);
      window.removeEventListener('player-session-changed', loggedIn);
      window.removeEventListener(TV_SESSION_EVENT, loggedIn);
    };
  }, [role, tid, canSend, user?.username]);

  useEffect(() => {
    if (!canSend || !waiting) return;
    let attempt = 0;
    let timer = 0;
    const schedule = () => {
      const seconds = RETRY_SECONDS[Math.min(attempt, RETRY_SECONDS.length - 1)]!;
      timer = window.setTimeout(() => {
        if (document.visibilityState === 'visible') {
          attempt += 1;
          void flush(role, tid);
        }
        schedule();
      }, seconds * 1000);
    };
    schedule();
    return () => window.clearTimeout(timer);
  }, [role, tid, canSend, waiting]);

  // A score on its first try is still the form's business. One that its match shows is not repeated.
  const listed = mine.filter((item) => busyOf(item.id) !== 'first' && !shown.includes(item.id));
  return listed.length ? <UnsentBanner role={role} items={listed} /> : null;
}

/** Mounted once in the shell. Which session may act follows from the address, so the organizer login
 *  is never used on the player, TV or other anonymous pages. */
export function OutboxHost() {
  const { pathname } = useLocation();
  const followed = useFollowedTournament();
  const section = pathname.split('/')[1];
  if (section === 'admin') return <Outbox role="admin" />;
  if (section === 'player') return <Outbox role="player" />;
  if (section === 'tv' && followed) return <Outbox role="player" tid={followed} />;
  return null;
}
