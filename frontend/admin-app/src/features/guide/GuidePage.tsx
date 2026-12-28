import { useState } from 'react';
import { Box, Button, Stack, Tabs } from '@mantine/core';
import { Navigate, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { clearDismissals, hasDismissal } from '../../firstSteps';
import { t as tx, useLocale } from '../../i18n';
import { PageHeader } from '../../ui';
import { ROLES, selectionParams, type Role, type Selection } from './guide';
import { GuideRole } from './GuideRole';

// The shareable address of the guide: /guide/players and /guide/organizers, both public.
export function GuidePage() {
  useLocale();
  const { role } = useParams();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  // Bumped after "Show first steps again", to read the storage anew.
  const [, setRestored] = useState(0);
  if (!ROLES.includes(role as Role)) return <Navigate to="/guide/players" replace />;
  // The open task or stage is in the address, so the phone's back button closes it.
  const task = params.get('task');
  const stage = params.get('stage');
  const selected: Selection | null = task
    ? { kind: 'task', id: task }
    : stage
      ? { kind: 'stage', id: stage, story: params.get('story') ?? undefined }
      : null;
  return (
    <Box maw={900} mx="auto" w="100%" px={{ base: 'sm', sm: 'md' }} py="md">
      <Stack gap="md">
        <PageHeader title={tx('Guide')} description={tx('How to play in and run a tournament.')} />
        <Tabs
          value={role}
          onChange={(value) => void navigate(`/guide/${value}`, { replace: true })}
        >
          <Tabs.List>
            <Tabs.Tab value="players">{tx('For players')}</Tabs.Tab>
            <Tabs.Tab value="organizers">{tx('For organizers')}</Tabs.Tab>
          </Tabs.List>
        </Tabs>
        {hasDismissal(role === 'organizers' ? 'organizer' : 'player') && (
          <Button
            variant="default"
            w="fit-content"
            onClick={() => {
              clearDismissals(role === 'organizers' ? 'organizer' : 'player');
              setRestored((n) => n + 1);
            }}
          >
            {tx('Show first steps again')}
          </Button>
        )}
        <GuideRole
          key={role}
          role={role as Role}
          selected={selected}
          onSelect={(next, replace) => setParams(next ? selectionParams(next) : {}, { replace })}
        />
      </Stack>
    </Box>
  );
}
