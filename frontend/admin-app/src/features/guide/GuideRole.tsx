import { useState } from 'react';
import {
  Anchor,
  Button,
  Group,
  Paper,
  SimpleGrid,
  Stack,
  Text,
  Title,
  UnstyledButton,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { IconArrowRight, IconDownload, IconShare } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { copyText } from '../../ui/copyText';
import { downloadRunbook } from './exportGuide';
import { GuideDeck } from './GuideDeck';
import {
  GROUPS,
  GUIDE,
  MORE_STORIES,
  STORIES,
  guideUrl,
  text,
  type Role,
  type Selection,
  type Story,
} from './guide';
import { deckOf } from './slides';
import classes from './Guide.module.css';

async function share(url: string, title: string) {
  if (!navigator.share) return copyText(url, tx('Link copied'));
  // Closing the phone's share sheet rejects too; that is not an error to report.
  await navigator.share({ url, title }).catch(() => undefined);
}

function Card({
  title,
  summary,
  onClick,
}: {
  title: string;
  summary: string;
  onClick: () => void;
}) {
  return (
    <UnstyledButton onClick={onClick} className={classes.card}>
      <Paper p="md" withBorder h="100%">
        <Text fw={600}>{title}</Text>
        <Text size="sm" c="dimmed">
          {summary}
        </Text>
      </Paper>
    </UnstyledButton>
  );
}

function StageList({ story, onOpen }: { story: Story; onOpen: (stage: string) => void }) {
  return (
    <ol className={classes.stages}>
      {story.stages.map((s, i) => (
        <li key={i}>
          <Anchor component="button" type="button" ta="start" onClick={() => onOpen(String(i + 1))}>
            {text(s.title)}
          </Anchor>
        </li>
      ))}
    </ol>
  );
}

/** The guide of one role: the first event from start to finish, then single tasks to look up. */
export function GuideRole({
  role,
  selected,
  onSelect,
}: {
  role: Role;
  selected: Selection | null;
  /** `replace` is true for a move inside the slides, which is no new step back. */
  onSelect: (selection: Selection | null, replace?: boolean) => void;
}) {
  useLocale();
  const [busy, setBusy] = useState(false);
  const deck = selected ? deckOf(role, selected) : undefined;
  const story = STORIES[role];

  const title = role === 'players' ? tx('Guide for players') : tx('Guide for organizers');
  const download = async () => {
    setBusy(true);
    try {
      await downloadRunbook(role);
    } catch (e) {
      notifications.show({ message: (e as Error).message, color: 'red' });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Stack gap="lg" data-testid={`guide-${role}`}>
      {deck && selected && (
        <GuideDeck
          key={selected.kind === 'task' ? selected.id : `story-${selected.story ?? ''}`}
          role={role}
          deck={deck}
          onStage={(n) => onSelect({ ...selected, kind: 'stage', id: String(n) }, true)}
          onShare={() => void share(guideUrl(role, selected), text(deck.title))}
          onClose={() => onSelect(null, true)}
        />
      )}
      <Group gap="sm">
        <Button
          leftSection={<IconShare size={16} />}
          onClick={() => void share(guideUrl(role), title)}
        >
          {tx('Share this guide')}
        </Button>
        <Button
          variant="default"
          leftSection={<IconDownload size={16} />}
          loading={busy}
          onClick={() => void download()}
        >
          {tx('Download runbook')}
        </Button>
      </Group>
      <Paper p="lg" withBorder data-testid="guide-story">
        <Stack gap="md" align="flex-start">
          <div>
            <Text variant="eyebrow">{tx('New here? Start with this')}</Text>
            <Title order={2}>{text(story.title)}</Title>
          </div>
          <Text>{text(story.intro)}</Text>
          <Button
            size="md"
            rightSection={<IconArrowRight size={16} />}
            onClick={() => onSelect({ kind: 'stage', id: '1' })}
          >
            {tx('Start with stage 1')}
          </Button>
          <StageList story={story} onOpen={(id) => onSelect({ kind: 'stage', id })} />
        </Stack>
      </Paper>
      {MORE_STORIES[role].map((name) => (
        <Paper p="lg" withBorder key={name} data-testid={`guide-story-${name}`}>
          <Stack gap="md" align="flex-start">
            <Title order={2}>{text(STORIES[name]!.title)}</Title>
            <Text>{text(STORIES[name]!.intro)}</Text>
            <StageList
              story={STORIES[name]!}
              onOpen={(id) => onSelect({ kind: 'stage', id, story: name })}
            />
          </Stack>
        </Paper>
      ))}
      <div>
        <Title order={2}>{tx('Look up one task')}</Title>
        <Text c="dimmed">{tx('Short steps, for when you know what you want to do.')}</Text>
      </div>
      {GROUPS.map((group) => {
        const tasks = GUIDE[role].filter((t) => t.group === group.id);
        if (!tasks.length) return null;
        return (
          <Stack gap="sm" key={group.id}>
            <Title order={3}>{tx(group.label)}</Title>
            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
              {tasks.map((t) => (
                <Card
                  key={t.id}
                  title={text(t.title)}
                  summary={text(t.summary)}
                  onClick={() => onSelect({ kind: 'task', id: t.id })}
                />
              ))}
            </SimpleGrid>
          </Stack>
        );
      })}
    </Stack>
  );
}
