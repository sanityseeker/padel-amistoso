import { useEffect, useRef, useState } from 'react';
import { Button, NavLink, Slider, Stack, Text, Title } from '@mantine/core';
import { IconChevronRight } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { FormActions, InfoHeading, ResponsiveSheet } from '../../ui';
import { LeagueExample, startingSize, type ExampleSize } from './LeagueExample';
import {
  LEAGUE_KEYS,
  LEAGUE_STARTS,
  LEAGUE_USUAL,
  leagueCards,
  leagueCardText,
  leagueChanges,
  leagueFact,
  type LeagueCard,
  type LeagueSetupValues,
} from './leagueSituations';
import { PairingBalance } from './MexicanoOptions';
import ParticipationExample from './ParticipationExample';
import { formatNumber } from './situations';
import { SuggestedChanges } from './SuggestedChanges';

const RANGES = {
  gap: { min: 1, max: 3, step: 1 },
  repeat: { min: 1, max: 5, step: 0.5 },
  participation: { min: 0, max: 100, step: 5 },
};

type Step =
  | { at: 'list' }
  | { at: 'card'; id: LeagueCard; knob: number }
  | { at: 'review'; id: LeagueCard | 'usual'; knob: number };

interface Props {
  opened: boolean;
  onClose: () => void;
  onApply: (values: Partial<LeagueSetupValues>) => void;
  value: LeagueSetupValues;
  players: number;
  rounds: number;
  teams: boolean;
  /** Singles or fixed pairs. */
  fixedSides: boolean;
  /** Opened from the settings of a league that exists. */
  running: boolean;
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

function Steps({ onApply, value, players, rounds, teams, fixedSides, running }: Props) {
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
      ? tx('Select what to change')
      : step.id === 'usual'
        ? tx('Back to usual values')
        : leagueCardText(step.id).title;

  const suggested = (id: LeagueCard | 'usual', knob: number): Partial<LeagueSetupValues> =>
    id === 'usual'
      ? Object.fromEntries(
          leagueCards(fixedSides, running).map((card) => [
            LEAGUE_KEYS[card],
            LEAGUE_USUAL[LEAGUE_KEYS[card]],
          ]),
        )
      : { [LEAGUE_KEYS[id]]: knob };

  return (
    <Stack gap="md">
      <Title order={3} size="h5" ref={heading} tabIndex={-1} style={{ outline: 'none' }}>
        {title}
      </Title>

      {step.at === 'list' && (
        <>
          <Stack gap="xs">
            {leagueCards(fixedSides, running).map((id) => {
              const card = leagueCardText(id);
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
                  onClick={() => setStep({ at: 'card', id, knob: LEAGUE_STARTS[id] })}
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

      {step.at === 'card' && (
        <>
          {step.id === 'balance' ? (
            <>
              <PairingBalance
                step={5}
                value={step.knob}
                onChange={(knob) => setStep({ ...step, knob })}
                onDrag={(knob) => setStep({ ...step, knob })}
              />
              <LeagueExample closeness={step.knob} size={size} onSize={setSize} teams={teams} />
            </>
          ) : (
            <>
              <Text size="sm">{leagueCardText(step.id).text}</Text>
              <Stack gap={4}>
                <Text size="sm" fw={500}>
                  {title}: {formatNumber(step.knob)}
                </Text>
                <Slider
                  {...RANGES[step.id]}
                  label={null}
                  thumbLabel={title}
                  thumbValueText={formatNumber(step.knob)}
                  value={step.knob}
                  onChange={(knob) => setStep({ ...step, knob })}
                />
              </Stack>
              {step.id === 'gap' && (
                <Text size="sm" c="dimmed">
                  {tx(
                    'The gap is in league points per match, about 0 to 3. The limit is not strict.',
                  )}
                </Text>
              )}
              {step.id === 'participation' && <ParticipationExample minimum={step.knob} />}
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
          rows={leagueChanges(suggested(step.id, step.knob), value)}
          reset={step.id === 'usual'}
          note={() => {
            if (step.id === 'usual') return null;
            const fact = leagueFact(step.id, step.knob, { players, rounds, teams });
            return (
              <>
                {fact && <Text size="sm">{fact}</Text>}
                {step.id === 'participation' && (
                  <InfoHeading title={tx('Changes after the start')}>
                    {tx('You cannot change this value after you create the league.')}
                  </InfoHeading>
                )}
              </>
            );
          }}
          onBack={() =>
            setStep(
              step.id === 'usual' ? { at: 'list' } : { at: 'card', id: step.id, knob: step.knob },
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
