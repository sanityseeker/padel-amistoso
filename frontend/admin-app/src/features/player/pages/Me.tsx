import { useState } from 'react';
import { Button, Group, Paper, Stack, Text, Title, useMatches } from '@mantine/core';
import { IconLogout, IconSettings } from '@tabler/icons-react';
import { Link } from 'react-router-dom';
import { t as tx, useLocale } from '../../../i18n';
import { useAuth } from '../../../auth';
import { usePlayerSession } from '../../../player/session';
import { PlayerAccount } from '../components/Account';
import { DeleteProfile } from '../components/DeleteProfile';
import { HubPushToggle } from '../components/PushToggle';
import { PageHeader, StatusBadge } from '../../../ui';
import { usePlayerSpace } from '../context';

// Me: profile, email verification, passphrase, notifications and the advanced tools.
// Install, language and theme live in the top bar, not here. Log out of the Player Hub lives here and
// in the header's player menu.
export default function Me() {
  const gap = useMatches({ base: 'md', sm: 'lg' });
  useLocale();
  const { space, liveEntries } = usePlayerSpace();
  const { logout } = usePlayerSession();
  const auth = useAuth();
  const [editing, setEditing] = useState(false);
  const profile = space.profile;
  return (
    <Stack gap={gap}>
      <PageHeader
        title={profile.name}
        description={profile.email}
        keepDescription
        meta={
          <StatusBadge tone={profile.email_verified ? 'success' : 'warning'}>
            {tx(profile.email_verified ? 'Verified' : 'Pending')}
          </StatusBadge>
        }
        actions={
          editing ? undefined : (
            <Button size="xs" variant="default" onClick={() => setEditing(true)}>
              {tx('Edit')}
            </Button>
          )
        }
      />
      <PlayerAccount
        key={profile.id + profile.name + profile.email + profile.contact + String(editing)}
        profile={profile}
        editing={editing}
        onDone={() => setEditing(false)}
      />
      <Paper p="md">
        <Title order={2} size="h3" mb="xs">
          {tx('Notifications')}
        </Title>
        <Text size="sm" c="dimmed" mb="sm">
          {tx('Matches, scores, announcements and payments, on this device.')}
        </Text>
        <HubPushToggle profileId={profile.id} />
      </Paper>
      <Group justify="space-between">
        {auth.hasToken ? (
          <Button
            component={Link}
            to="/admin"
            variant="subtle"
            leftSection={<IconSettings size={16} />}
          >
            {tx('Admin')}
          </Button>
        ) : (
          <span />
        )}
        <Button
          color="red"
          variant="light"
          leftSection={<IconLogout size={16} />}
          aria-label={tx('Log out of Player Hub')}
          onClick={logout}
        >
          {tx('Log out')}
        </Button>
      </Group>
      <DeleteProfile names={[profile.name, ...liveEntries.map((entry) => entry.player_name)]} />
    </Stack>
  );
}
