import { useEffect, useRef, useState } from 'react';
import { Button, NavLink, Slider, Stack, Text, Title } from '@mantine/core';
import { IconChevronRight } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import type { LeagueConfig } from '../../types';
import { FormActions, InfoHeading, ResponsiveSheet } from '../../ui';
import { LeagueExample, startingSize, type ExampleSize } from './LeagueExample';
import {
  LEAGUE_SITUATIONS,
  LEAGUE_STARTS,
  leagueChanges,
  leagueFact,
  leagueKey,
  leagueSituationText,
  type LeagueSituationId,
} from './leagueSituations';
import { LEAGUE_DEFAULTS, PairingBalance } from './MexicanoOptions';
import ParticipationExample from './ParticipationExample';
import { SuggestedChanges } from './SuggestedChanges';

type Step =
  | { at: 'list' }
  | { at: 'situation'; id: LeagueSituationId; knob: number }
  | { at: 'review'; id: LeagueSituationId | 'usual'; knob: number };

interface Props {
  opened: boolean;
  onClose: () => void;
  onApply: (values: Partial<LeagueConfig>) => void;
  value: LeagueConfig;
  players: number;
  rounds: number;
  teams: boolean;
}

export default function LeagueSetupSheet(props: Props) {
  useLocale();
  return (
    <ResponsiveSheet
      opened={props.opened}
      onClose={props.onClose}
      title={tx('Find your setup')}
      size="lg"
    >
      {/* Its own component, so every opening starts at the list. */}
      <Steps {...props} />
    </ResponsiveSheet>
  );
}

function Steps({ onApply, value, players, rounds, teams }: Props) {
  const [step, setStep] = useState<Step>({ at: 'list' });
  // The size of the example league. It changes the example only, never the form.
  const [size, setSize] = useState<ExampleSize>(() => startingSize(players, rounds));
  const heading = useRef<HTMLHeadingElement>(null);
  const moved = useRef(false);
  // The pressed button leaves the screen with its step: keep the keyboard inside the dialog.
  useEffect(() => {
    if (moved.current) heading.current?.focus();
    moved.current = true;
  }, [step.at]);
  const title =
    step.at === 'list'
      ? tx('Select a situation')
      : step.id === 'usual'
        ? tx('Back to usual values')
        : leagueSituationText(step.id).title;

  const suggested = (id: LeagueSituationId | 'usual', knob: number): Partial<LeagueConfig> =>
    id === 'usual'
      ? {
          pairing_closeness: LEAGUE_DEFAULTS.pairing_closeness,
          min_participation_pct: LEAGUE_DEFAULTS.min_participation_pct,
        }
      : { [leagueKey(id)]: knob };

  return (
    <Stack gap="md">
      <Title order={3} size="h5" ref={heading} tabIndex={-1} style={{ outline: 'none' }}>
        {title}
      </Title>

      {step.at === 'list' && (
        <>
          <Stack gap="xs">
            {LEAGUE_SITUATIONS.map((id) => {
              const card = leagueSituationText(id);
              return (
                <NavLink
                  key={id}
                  component="button"
                  type="button"
                  bdrs="md"
                  bd="1px solid var(--app-border)"
                  label={
                    <Text span fw={600} size="sm">
                      {card.title}
                    </Text>
                  }
                  description={card.text}
                  rightSection={<IconChevronRight size={16} aria-hidden />}
                  onClick={() => setStep({ at: 'situation', id, knob: LEAGUE_STARTS[id] })}
                />
              );
            })}
          </Stack>
          <FormActions
            start={
              <Button
                type="button"
                variant="default"
                onClick={() => setStep({ at: 'review', id: 'usual', knob: 0 })}
              >
                {tx('Back to usual values')}
              </Button>
            }
          />
        </>
      )}

      {step.at === 'situation' && (
        <>
          {step.id === 'missing' ? (
            <>
              <Stack gap={4}>
                <Text size="sm" fw={500}>
                  {tx('Minimum participation (%)')}: {step.knob}
                </Text>
                <Slider
                  min={0}
                  max={100}
                  step={5}
                  label={null}
                  thumbLabel={tx('Minimum participation (%)')}
                  value={step.knob}
                  onChange={(knob) => setStep({ ...step, knob })}
                />
              </Stack>
              <ParticipationExample minimum={step.knob} />
            </>
          ) : (
            <>
              <PairingBalance
                key={step.id}
                step={5}
                value={step.knob}
                onChange={(knob) => setStep({ ...step, knob })}
                onDrag={(knob) => setStep({ ...step, knob })}
              />
              <LeagueExample closeness={step.knob} size={size} onSize={setSize} teams={teams} />
            </>
          )}
          <FormActions sticky onCancel={() => setStep({ at: 'list' })} cancelLabel={tx('Back')}>
            <Button type="button" onClick={() => setStep({ ...step, at: 'review' })}>
              {tx('Review changes')}
            </Button>
          </FormActions>
        </>
      )}

      {step.at === 'review' && (
        <SuggestedChanges
          rows={leagueChanges(suggested(step.id, step.knob), value, LEAGUE_DEFAULTS)}
          reset={step.id === 'usual'}
          note={() => {
            if (step.id === 'usual') return null;
            const fact = leagueFact(step.id, step.knob, { players, rounds, teams });
            return (
              <>
                {fact && <Text size="sm">{fact}</Text>}
                {step.id === 'missing' && (
                  <InfoHeading title={tx('Changes after the start')}>
                    {tx('You cannot change this value after you create the league.')}
                  </InfoHeading>
                )}
              </>
            );
          }}
          onBack={() =>
            setStep(
              step.id === 'usual'
                ? { at: 'list' }
                : { at: 'situation', id: step.id, knob: step.knob },
            )
          }
          onApply={(keys) =>
            onApply(
              Object.fromEntries(
                Object.entries(suggested(step.id, step.knob)).filter(([key]) => keys.includes(key)),
              ),
            )
          }
        />
      )}
    </Stack>
  );
}
