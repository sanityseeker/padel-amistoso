import { useEffect, useState } from 'react';
import { Divider, Stack, Switch } from '@mantine/core';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, write } from '../../api';
import { useAuth } from '../../auth';
import { Loading } from '../../components';
import { currentLanguage, t as tx, useLocale } from '../../i18n';
import { pushSupported } from '../../pwa/push';
import { InfoHeading } from '../../ui/InfoHeading';
import { MutationError } from '../../ui/MutationError';
import { Notice } from '../../ui/Notice';
import { ResponsiveSheet } from '../../ui/ResponsiveSheet';
import { useAdminMutation } from '../../useAdminMutation';
import {
  organizerDeviceOn,
  organizerDeviceTurnOff,
  organizerDeviceTurnOn,
  syncOrganizerDevice,
} from './organizerPush';

const KINDS = [
  ['score_disputed', 'Disputed scores'],
  ['signup', 'New sign-ups'],
  ['signup_cancelled', 'Cancelled sign-ups'],
  ['payment_reported', 'Reported payments'],
  ['league_unavailable', 'Dynamic League: cannot play'],
] as const;

type Kind = (typeof KINDS)[number][0];

interface Alerts {
  push_available: boolean;
  alerts: Record<Kind, boolean>;
}

const ALERTS_KEY = ['admin', 'alerts'];
const DEVICE_KEY = ['admin', 'alerts', 'device'];

function DeviceSwitch({ username, available }: { username: string; available: boolean }) {
  useLocale();
  const language = currentLanguage();
  const client = useQueryClient();
  const usable = available && pushSupported();
  const device = useQuery({
    queryKey: DEVICE_KEY,
    queryFn: () => organizerDeviceOn(username),
    enabled: usable,
    gcTime: 0,
  });
  const toggle = useAdminMutation({
    request: (on: boolean) =>
      on ? organizerDeviceTurnOn(username, language) : organizerDeviceTurnOff(),
    onSuccess: (_result, on) => client.setQueryData(DEVICE_KEY, on),
  });
  // A device that is on follows the language it is used in.
  const on = device.data === true;
  useEffect(() => {
    if (on) void syncOrganizerDevice(username, language, true).catch(() => undefined);
  }, [on, username, language]);
  if (!pushSupported())
    return (
      <Notice tone="neutral">{tx('This browser does not support push notifications.')}</Notice>
    );
  if (!available)
    return <Notice tone="neutral">{tx('Notifications are not set up on this server.')}</Notice>;
  return (
    <Stack gap="xs">
      <Switch
        label={tx('Send alerts to this device')}
        checked={on}
        disabled={device.isPending || toggle.isPending}
        onChange={(e) => toggle.mutate(e.currentTarget.checked)}
      />
      <MutationError error={toggle.error ?? device.error} />
    </Stack>
  );
}

function AlertSwitches() {
  useLocale();
  const { user } = useAuth();
  const client = useQueryClient();
  const alerts = useQuery({
    queryKey: ALERTS_KEY,
    queryFn: () => api<Alerts>('/organizer/alerts'),
  });
  const save = useAdminMutation({
    request: (patch: Partial<Record<Kind, boolean>>) =>
      write<Alerts>('/organizer/alerts', patch, 'PATCH'),
    onSuccess: (result) => client.setQueryData(ALERTS_KEY, result),
  });
  if (alerts.isPending) return <Loading />;
  if (alerts.error) return <MutationError error={alerts.error} />;
  return (
    <Stack gap="md">
      {user && <DeviceSwitch username={user.username} available={alerts.data.push_available} />}
      <Divider />
      {KINDS.map(([kind, label]) => (
        <Switch
          key={kind}
          label={tx(label)}
          checked={alerts.data.alerts[kind]}
          disabled={save.isPending}
          onChange={(e) => save.mutate({ [kind]: e.currentTarget.checked })}
        />
      ))}
      <MutationError error={save.error} />
    </Stack>
  );
}

/** The organizer's push alerts: the switch of this device and one switch per kind of alert. */
export function OrganizerAlertsModal({
  opened,
  onClose,
}: {
  opened: boolean;
  onClose: () => void;
}) {
  useLocale();
  // Mounted after the first opening, so a closing sheet keeps its content.
  const [used, setUsed] = useState(opened);
  if (opened && !used) setUsed(true);
  return (
    <ResponsiveSheet
      opened={opened}
      onClose={onClose}
      title={
        <InfoHeading title={tx('Alerts')}>
          {tx(
            'Alerts go to the owner and the co-editors of an event. The alert types apply to all your devices. The first switch applies only to this device. Several sign-ups or payments that arrive together come in one message.',
          )}
        </InfoHeading>
      }
    >
      {used && <AlertSwitches />}
    </ResponsiveSheet>
  );
}
