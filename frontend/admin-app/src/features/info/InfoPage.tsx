import { useState } from 'react';
import { Anchor, Box, Group, Paper, Stack, Tabs, Text, Title, VisuallyHidden } from '@mantine/core';
import { IconBrandGithub, IconBug } from '@tabler/icons-react';
import { currentLanguage, t as tx, useLocale } from '../../i18n';
import { isDemoInstance } from '../../shell/env';
import { PageHeader } from '../../ui';
import type { Selection } from '../guide/guide';
import { GuideRole } from '../guide/GuideRole';
import { BracketSchemaTool } from './BracketSchemaTool';
import { CATALOG, SECTIONS, catalogFor } from './catalog';
import { EloCalculator } from './EloCalculator';
import { InfoContent } from './InfoContent';

const GITHUB = 'https://github.com/sanityseeker/padel-amistoso';
const TOC: [string, string][] = [
  ['info-at-a-glance', 'txt_txt_info_toc_glance'],
  ['info-demo', 'txt_txt_info_toc_demo'],
  ['info-main-features', 'txt_txt_info_toc_main_features'],
  ['info-communities-clubs', 'txt_txt_info_toc_communities_clubs'],
  ['info-formats', 'txt_txt_info_toc_formats'],
  ['info-elo', 'txt_txt_info_toc_elo'],
  ['info-po-transition', 'txt_txt_info_toc_po_transition'],
  ['info-schema', 'txt_txt_tournament_bracket_schema'],
  ['info-help', 'txt_txt_info_help_title'],
];

// The guide tabs replace these sections. Their text stays in the catalog, so this is easy to undo.
const REPLACED = ['info-quickstart', 'info-player-flow', 'info-admin-flow'];

// What the app does and where each function lives: the legacy Info tab, with the same text in both
// languages, plus the bracket schema generator. It sits next to the player and organizer runbooks. The text is a static first-party catalog (catalog.ts).
export function InfoPage() {
  useLocale();
  const words = catalogFor(currentLanguage());
  const demo = isDemoInstance();
  const text = (key: string) => words[key] ?? CATALOG.en[key] ?? key;
  // A link to a section of the reference text (#info-elo) opens that tab.
  const [tab, setTab] = useState<string | null>(() =>
    window.location.hash.startsWith('#info-') ? 'reference' : 'players',
  );
  const [selected, setSelected] = useState<Selection | null>(null);
  return (
    <Stack gap="lg" data-testid="info-page">
      <PageHeader title={text('txt_txt_info')} description={text('txt_txt_info_tab_desc')} />
      <Tabs
        value={tab}
        onChange={(value) => {
          setSelected(null);
          setTab(value);
        }}
        keepMounted={false}
      >
        <Tabs.List mb="lg">
          <Tabs.Tab value="players">{tx('For players')}</Tabs.Tab>
          <Tabs.Tab value="organizers">{tx('For organizers')}</Tabs.Tab>
          <Tabs.Tab value="reference">{tx('Reference')}</Tabs.Tab>
        </Tabs.List>
        <Tabs.Panel value="players">
          <GuideRole role="players" selected={selected} onSelect={(next) => setSelected(next)} />
        </Tabs.Panel>
        <Tabs.Panel value="organizers">
          <GuideRole role="organizers" selected={selected} onSelect={(next) => setSelected(next)} />
        </Tabs.Panel>
        <Tabs.Panel value="reference">
          <Stack gap="lg">
            <Paper p="md" component="nav" aria-label={text('txt_txt_info_toc_title')}>
              <VisuallyHidden>{text('txt_txt_info_toc_title')}</VisuallyHidden>
              <Group gap="md" component="ol" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
                {TOC.map(([id, key]) => (
                  <li key={id}>
                    <Anchor href={`#${id}`} size="sm">
                      {text(key)}
                    </Anchor>
                  </li>
                ))}
              </Group>
            </Paper>
            {SECTIONS.filter(
              (s) => s.title && s.id !== 'info-intro' && !REPLACED.includes(s.id),
            ).map((section) => (
              <Paper key={section.id} id={section.id} p="lg" component="section">
                <Title order={2} mb="sm">
                  {text(section.title!)}
                </Title>
                {section.id === 'info-elo' && (
                  <Box mb="lg">
                    <EloCalculator />
                  </Box>
                )}
                <InfoContent section={section} demo={demo} />
              </Paper>
            ))}
            <Paper p="lg" id="info-schema" component="section">
              <Title order={2} mb="xs">
                {text('txt_txt_tournament_bracket_schema')}
              </Title>
              <Text c="dimmed" mb="md">
                {tx('Generate a diagram of the tournament structure before you create the event.')}
              </Text>
              <BracketSchemaTool />
            </Paper>
            <Paper p="lg" id="info-help" component="section">
              <Title order={2} mb="sm">
                {text('txt_txt_info_help_title')}
              </Title>
              <Stack gap="xs">
                <Anchor href={GITHUB} target="_blank" rel="noopener">
                  <Group gap={6}>
                    <IconBrandGithub size={16} />
                    {text('txt_txt_info_github_link')}
                  </Group>
                </Anchor>
                <Text size="sm" c="dimmed">
                  {text('txt_txt_info_issue_prefix')}{' '}
                  <Anchor href={`${GITHUB}/issues/new`} target="_blank" rel="noopener">
                    <IconBug size={14} style={{ verticalAlign: '-2px' }} />{' '}
                    {text('txt_txt_info_issue_link')}
                  </Anchor>
                  .
                </Text>
              </Stack>
            </Paper>
          </Stack>
        </Tabs.Panel>
      </Tabs>
    </Stack>
  );
}
