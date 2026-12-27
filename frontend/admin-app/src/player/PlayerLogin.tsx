import { t as tx, useLocale, currentLanguage } from '../i18n';
import { useState } from 'react';
import {
  Anchor,
  Button,
  Center,
  Group,
  Paper,
  PasswordInput,
  Stack,
  Text,
  TextInput,
  Title,
} from '@mantine/core';
import { IconArrowRight } from '@tabler/icons-react';
import { Link } from 'react-router-dom';
import { isDemoInstance, rememberPage } from '../shell/env';
import { useMutation } from '@tanstack/react-query';
import { ApiError } from '../api';
import { playerApi } from './api';
import { forgetEntryToken, latestEntry } from './entryTokens';
import type { Resolution, Session, Space } from './types';
import { Notice } from '../ui/Notice';
export function PlayerLogin({
  initialPassphrase,
  onSession,
}: {
  initialPassphrase: string;
  onSession: (session: Session) => void;
}) {
  useLocale();
  const [passphrase, setPassphrase] = useState(initialPassphrase);
  const [resolution, setResolution] = useState<Resolution | null>(null);
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [recovering, setRecovering] = useState(false);
  const [recovered, setRecovered] = useState(false);
  const [remembered, setRemembered] = useState(() => (isDemoInstance() ? null : latestEntry()));
  const [forgotten, setForgotten] = useState(false);
  const resolve = useMutation({
    mutationFn: async (code: string) => {
      const result = await playerApi<Resolution>(
        '/player-profile/resolve',
        {
          passphrase: code,
        },
        'POST',
        null,
      );
      if (result.type === 'not_found')
        throw new Error(
          'Passphrase not recognised. Check the code from your organizer or join an event first.',
        );
      if (result.type === 'profile')
        onSession(
          await playerApi<Session>(
            '/player-profile/login',
            {
              passphrase: code,
            },
            'POST',
            null,
          ),
        );
      else {
        // The profile step reads it from state.
        setPassphrase(code);
        setResolution(result);
        setName(result.matches[0]?.player_name || '');
      }
    },
  });
  const create = useMutation({
    mutationFn: () =>
      playerApi<Space>(
        '/player-profile',
        {
          participant_passphrase: passphrase.trim(),
          name,
          email,
          lang: currentLanguage(),
        },
        'POST',
        null,
      ),
    onSuccess: onSession,
  });
  const recover = useMutation({
    mutationFn: () =>
      playerApi(
        '/player-profile/recover',
        {
          email,
        },
        'POST',
        null,
      ),
    onSuccess: () => setRecovered(true),
  });
  // Returning players who took part in an event but never made a profile: the server finds their
  // participations by email and mails a sign-in link. It always answers ok, so nothing leaks.
  const recoverByParticipation = useMutation({
    mutationFn: () =>
      playerApi('/player-profile/recover-by-participation', { email }, 'POST', null),
    onSuccess: () => setRecovered(true),
  });
  // "Continue as": the token saved at sign-up gives the passphrase, then the usual flow runs.
  const resume = useMutation({
    mutationFn: async (entry: NonNullable<typeof remembered>) => {
      try {
        return await playerApi<{ passphrase: string }>(
          `/registrations/${encodeURIComponent(entry.id)}/player-login`,
          { token: entry.token },
          'POST',
          null,
        );
      } catch (e) {
        if (!(e instanceof ApiError) || (e.status !== 401 && e.status !== 404)) throw e;
        // Only that token is dead: offer the next remembered sign-up, if there is one.
        forgetEntryToken([entry.id], entry.token);
        setRemembered(latestEntry());
        setForgotten(true);
        return null;
      }
    },
    onSuccess: (entry) => {
      if (entry) resolve.mutate(entry.passphrase);
    },
  });
  const error =
    resume.error || resolve.error || create.error || recover.error || recoverByParticipation.error;
  return (
    <>
      <Center p="xl">
        <Paper p="xl" maw={440} w="100%" className="login-card">
          <Group justify="space-between" wrap="nowrap">
            <Title order={2}>
              {recovering
                ? tx('Recover passphrase')
                : resolution
                  ? tx('Create player profile')
                  : tx('Player Hub')}
            </Title>
          </Group>
          <Text c="dimmed" mt="xs" mb="xl">
            {recovering
              ? tx('Enter the email linked to your Player Hub profile.')
              : resolution
                ? tx('Create your player profile using your event passphrase.')
                : tx('Enter your player or event passphrase to continue.')}
          </Text>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              resume.reset();
              setForgotten(false);
              if (recovering) recover.mutate();
              else if (resolution) create.mutate();
              else resolve.mutate(passphrase.trim());
            }}
          >
            <Stack>
              {error && <Notice tone="danger">{tx(error.message)}</Notice>}
              {recovered && (
                <Notice>
                  {tx(
                    'If a matching profile exists, recovery instructions will be sent to that email.',
                  )}
                </Notice>
              )}
              {!recovering && !resolution && forgotten && (
                <Notice tone="warning">
                  {tx('That saved sign-up no longer works. Enter your passphrase.')}
                </Notice>
              )}
              {!recovering && !resolution && remembered && (
                <Stack gap={4}>
                  <Button
                    variant="light"
                    size="touch"
                    loading={resume.isPending || resolve.isPending}
                    onClick={() => {
                      resolve.reset();
                      resume.mutate(remembered);
                    }}
                  >
                    {tx('Continue as {name}', { name: remembered.name })}
                  </Button>
                  {remembered.event && (
                    <Text size="xs" c="dimmed" ta="center">
                      {remembered.event}
                    </Text>
                  )}
                </Stack>
              )}
              {!recovering && !resolution && (
                <PasswordInput
                  label={tx('Player passphrase')}
                  placeholder={tx('e.g. brave-little-tiger')}
                  autoComplete="current-password"
                  required
                  value={passphrase}
                  onChange={(e) => setPassphrase(e.currentTarget.value)}
                />
              )}
              {resolution && (
                <>
                  <Notice>
                    {tx('We found you in {events}.', {
                      events: resolution.matches.map((m) => m.entity_name).join(', '),
                    })}
                  </Notice>
                  <TextInput
                    label={tx('Your name')}
                    required
                    maxLength={128}
                    value={name}
                    onChange={(e) => setName(e.currentTarget.value)}
                  />
                </>
              )}
              {(recovering || resolution) && (
                <TextInput
                  label={tx('Email address')}
                  type="email"
                  required
                  maxLength={256}
                  value={email}
                  onChange={(e) => setEmail(e.currentTarget.value)}
                />
              )}
              <Button
                type="submit"
                size="touch"
                loading={resolve.isPending || create.isPending || recover.isPending}
                disabled={recovering && recovered}
                rightSection={<IconArrowRight size={16} />}
              >
                {recovering
                  ? tx('Send recovery email')
                  : resolution
                    ? tx('Create player profile')
                    : tx('Continue')}
              </Button>
              {recovering && (
                <Button
                  variant="light"
                  loading={recoverByParticipation.isPending}
                  disabled={recovered || !email}
                  onClick={() => recoverByParticipation.mutate()}
                >
                  {tx('I played in an event but have no profile')}
                </Button>
              )}
              <Button
                variant="subtle"
                color="gray"
                onClick={() => {
                  resume.reset();
                  setForgotten(false);
                  resolve.reset();
                  recoverByParticipation.reset();
                  create.reset();
                  recover.reset();
                  if (resolution || recovering) {
                    setResolution(null);
                    setRecovering(false);
                    setRecovered(false);
                  } else setRecovering(true);
                }}
              >
                {resolution || recovering ? tx('Back to login') : tx('Forgot your passphrase?')}
              </Button>
              <Button component="a" href="/events" variant="default">
                {tx('Explore public events')}
              </Button>
              <Text c="dimmed" size="xs" ta="center">
                {tx('New here? Join an event to get your first player passphrase.')}
              </Text>
              <Anchor component={Link} to="/guide/players" size="sm" ta="center" py={4}>
                {tx('How to use the app')}
              </Anchor>
              {/* The organizer door: the header's corner is the players'. */}
              <Text c="dimmed" size="xs" ta="center">
                {tx('Organizing tournaments?')}{' '}
                <Anchor
                  component={Link}
                  to="/admin"
                  size="xs"
                  onClick={() => rememberPage('admin')}
                >
                  {tx('Admin sign in')}
                </Anchor>
              </Text>
            </Stack>
          </form>
        </Paper>
      </Center>
    </>
  );
}
