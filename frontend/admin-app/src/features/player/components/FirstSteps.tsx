import { Button } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useMutation } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { firstStepsKey, useDismissed } from '../../../firstSteps';
import { t as tx, useLocale } from '../../../i18n';
import { playerApi } from '../../../player/api';
import { StepList, type Step } from '../../../ui';
import { usePlayerSpace } from '../context';
import { hubPushOn, pushSupported } from './PushToggle';

/** Whether the Hub shows the first steps: only to a player who has not played yet. */
export function useFirstSteps() {
  const { space, liveEntries, liveLoading } = usePlayerSpace();
  const [dismissed, dismiss] = useDismissed(firstStepsKey('player', space.profile.id));
  const { elo_padel_matches: padel, elo_tennis_matches: tennis } = space.profile;
  // The rated match counts also cover a club subdomain, where the entries are that club's only.
  const played =
    padel + tennis > 0 ||
    liveEntries.some((e) => e.status === 'finished' || e.wins + e.draws + e.losses > 0);
  return { loading: liveLoading, visible: !liveLoading && !dismissed && !played, dismiss };
}

export function FirstSteps({ onDismiss }: { onDismiss: () => void }) {
  useLocale();
  const { space, liveEntries, openLink } = usePlayerSpace();
  const { profile } = space;
  const verify = useMutation({
    mutationFn: () => playerApi('/player-profile/resend-verification', {}, 'POST'),
    onSuccess: () =>
      notifications.show({
        message: tx('Verification email requested. Check your inbox.'),
        color: 'green',
      }),
    onError: (error: Error) => notifications.show({ message: tx(error.message), color: 'red' }),
  });
  const steps: Step[] = [
    {
      id: 'join',
      label: tx('Join an event'),
      done: liveEntries.length > 0,
      action: <Button onClick={openLink}>{tx('Link an event')}</Button>,
    },
    {
      id: 'verify',
      label: tx('Verify your email'),
      done: profile.email_verified,
      action: (
        <Button loading={verify.isPending} onClick={() => verify.mutate()}>
          {tx('Resend verification')}
        </Button>
      ),
    },
    ...(pushSupported()
      ? [
          {
            id: 'alerts',
            label: tx('Turn on match alerts'),
            done: hubPushOn(profile.id),
            optional: true,
            action: (
              <Button component={Link} to="/player/me">
                {tx('Profile')}
              </Button>
            ),
          },
        ]
      : []),
    { id: 'play', label: tx('Play your first match'), done: false },
  ];
  return <StepList title={tx('First steps')} steps={steps} onDismiss={onDismiss} />;
}
