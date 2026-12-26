import { Anchor, Button, Group } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { IconPlus } from '@tabler/icons-react';
import { Link } from 'react-router-dom';
import { demoLink, type PublicConfig } from '../../admin/AdminLogin';
import { t as tx, useLocale } from '../../i18n';
import { StepList, type Step } from '../../ui';
import { useDemoAccount } from '../../useDemoAccount';
import { publicApi } from '../../events/api';

// The empty admin home of a new organizer: how the first event goes, and where to start.
export function OrganizerFirstSteps({ onDismiss }: { onDismiss: () => void }) {
  useLocale();
  const demo = useDemoAccount();
  const config = useQuery({
    queryKey: ['public', 'config'],
    queryFn: () => publicApi<PublicConfig>('/config'),
    staleTime: 5 * 60_000,
    retry: false,
  });
  const sandbox = config.data?.demo_url ? demoLink(config.data.demo_url) : null;
  const steps: Step[] = [
    {
      id: 'create',
      label: tx('Create a tournament'),
      done: false,
      action: (
        <Button component={Link} to="/admin/new?type=mexicano" leftSection={<IconPlus size={16} />}>
          {tx('Create a tournament')}
        </Button>
      ),
    },
    { id: 'start', label: tx('Start round 1'), done: false },
    { id: 'score', label: tx('Save the first score'), done: false },
    { id: 'finish', label: tx('Finish the tournament'), done: false },
  ];
  return (
    <StepList title={tx('Run your first event')} steps={steps} onDismiss={onDismiss}>
      <Group gap="md">
        {!demo && (
          <Anchor component={Link} to="/admin/new?type=lobby" size="sm" py={4}>
            {tx('Open a sign-up page')}
          </Anchor>
        )}
        <Anchor component={Link} to="/guide/organizers" size="sm" py={4}>
          {tx('Read the guide')}
        </Anchor>
        {sandbox && (
          <Anchor href={sandbox.href} rel="nofollow" size="sm" py={4}>
            {tx('Practise on the demo site')}
          </Anchor>
        )}
      </Group>
    </StepList>
  );
}
