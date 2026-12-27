import { ActionIcon, Button, Menu } from '@mantine/core';
import {
  IconBell,
  IconChevronDown,
  IconLockPassword,
  IconLogout,
  IconUserCircle,
  IconWorld,
} from '@tabler/icons-react';
import { useAuth } from '../auth';
import { t as tx, useLocale } from '../i18n';
import { useShellUi } from './ShellUi';
import { useSubdomainClub } from './subdomainClub';

// "Account menu": the signed-in organizer, Alerts, Change password and Log out (and, on a club subdomain, the
// platform admin on the apex domain). Icon-only on tablets.
export function AccountMenu({ compact = false }: { compact?: boolean }) {
  useLocale();
  const { hasToken, username, user, logout } = useAuth();
  const { setPasswordOpen, setAlertsOpen } = useShellUi();
  const host = useSubdomainClub();
  if (!hasToken) return null;
  const name = user?.username || username || tx('Admin');
  return (
    <Menu position="bottom-end" withinPortal>
      <Menu.Target>
        {compact ? (
          <ActionIcon size="touch" aria-label={tx('Account menu')} title={name}>
            <IconUserCircle size={20} />
          </ActionIcon>
        ) : (
          <Button
            variant="subtle"
            color="gray"
            size="compact-md"
            h="var(--tap-md)"
            leftSection={<IconUserCircle size={18} />}
            rightSection={<IconChevronDown size={14} />}
            aria-label={tx('Account menu')}
          >
            {name}
          </Button>
        )}
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Label>{name}</Menu.Label>
        <Menu.Item leftSection={<IconBell size={16} />} onClick={() => setAlertsOpen(true)}>
          {tx('Alerts')}
        </Menu.Item>
        <Menu.Item
          leftSection={<IconLockPassword size={16} />}
          onClick={() => setPasswordOpen(true)}
        >
          {tx('Change password')}
        </Menu.Item>
        {host && (
          <Menu.Item component="a" href={host.apexUrl} leftSection={<IconWorld size={16} />}>
            {tx('Open platform admin')}
          </Menu.Item>
        )}
        <Menu.Item leftSection={<IconLogout size={16} />} onClick={logout}>
          {tx('Log out')}
        </Menu.Item>
      </Menu.Dropdown>
    </Menu>
  );
}
