import { useEffect, useRef, useState } from 'react';
import { Button, NavLink, Slider, Stack, Text, Title } from '@mantine/core';
import { IconChevronRight } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../i18n';
import { FormActions, InfoHeading, Notice, ResponsiveSheet } from '../../ui';
import { ExampleEvening, simulates } from './ExampleEvening';
import { MEXICANO_DEFAULTS, type MexicanoOptions } from './MexicanoOptions';
import {
  availableSituations,
  changesFor,
  formatValue,
  KNOB_DEFAULTS,
  restPlan,
  SCORING_KEYS,
  settingLabel,
  situationText,
  sliders,
  suggestedValues,
  tradeOff,
  type Change,
  type Knobs,
  type SetupContext,
  type SetupValues,
  type SituationId,
} from './situations';
import { SuggestedChanges } from './SuggestedChanges';

type Step =
  | { at: 'list' }
  | { at: 'situation'; id: SituationId; knobs: Knobs }
  | { at: 'review'; id: SituationId | 'usual'; knobs: Knobs };

interface Props {
  opened: boolean;
  onClose: () => void;
  onApply: (values: SetupValues) => void;
  value: MexicanoOptions;
  context: SetupContext;
  fixedTeams: boolean;
  /** Opened from the settings of a running event. */
  savedScores: boolean;
}

export default function SetupSheet(props: Props) {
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

function Steps({ onApply, value, context, fixedTeams, savedScores }: Props) {
  const [step, setStep] = useState<Step>({ at: 'list' });
  const heading = useRef<HTMLHeadingElement>(null);
  const moved = useRef(false);
  // The pressed button leaves the screen with its step: keep the keyboard inside the dialog.
  useEffect(() => {
    if (moved.current) heading.current?.focus();
    moved.current = true;
  }, [step.at]);
  const rolling = !context.rounds;
  const title =
    step.at === 'list'
      ? tx('Select what to change')
      : step.id === 'usual'
        ? tx('Back to usual values')
        : situationText(step.id, fixedTeams, rolling).title;

  const valuesOf = (id: SituationId, knobs: Knobs): SetupValues => {
    if (id !== 'many')
      return suggestedValues(id, knobs, { points: context.points, fixedTeams, rolling });
    const plan = restPlan(context, fixedTeams);
    return plan.kind === 'equal' && !rolling ? { rounds: plan.rounds } : {};
  };

  return (
    <Stack gap="md">
      <Title order={3} size="h5" ref={heading} tabIndex={-1} style={{ outline: 'none' }}>
        {title}
      </Title>

      {step.at === 'list' && (
        <>
          <Stack gap="xs">
            {availableSituations(context).map((id) => {
              const card = situationText(id, fixedTeams, rolling);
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
                  onClick={() => setStep({ at: 'situation', id, knobs: KNOB_DEFAULTS[id] })}
                />
              );
            })}
          </Stack>
          <FormActions
            start={
              <Button
                type="button"
                variant="default"
                onClick={() => setStep({ at: 'review', id: 'usual', knobs: {} })}
              >
                {tx('Back to usual values')}
              </Button>
            }
          />
        </>
      )}

      {step.at === 'situation' && (
        <Detail
          key={step.id}
          id={step.id}
          knobs={step.knobs}
          onKnobs={(knobs) => setStep({ ...step, knobs })}
          context={context}
          fixedTeams={fixedTeams}
          rolling={rolling}
          onBack={() => setStep({ at: 'list' })}
          onReview={() => setStep({ ...step, at: 'review' })}
        />
      )}

      {step.at === 'review' && (
        <Review
          changes={changesFor(
            step.id === 'usual' ? MEXICANO_DEFAULTS : valuesOf(step.id, step.knobs),
            value,
            context,
          )}
          reset={step.id === 'usual'}
          savedScores={savedScores}
          onBack={() =>
            setStep(
              step.id === 'usual'
                ? { at: 'list' }
                : { at: 'situation', id: step.id, knobs: step.knobs },
            )
          }
          onApply={onApply}
        />
      )}
    </Stack>
  );
}

function Review({
  changes,
  reset,
  savedScores,
  onBack,
  onApply,
}: {
  changes: Change[];
  reset: boolean;
  /** The settings of a running event: saved scores are not counted again. */
  savedScores: boolean;
  onBack: () => void;
  onApply: (values: SetupValues) => void;
}) {
  return (
    <SuggestedChanges
      rows={changes.map((change) => ({
        key: change.key,
        label: settingLabel(change.key),
        now: formatValue(change.current),
        next: formatValue(change.suggested),
        changedByUser: change.changedByUser,
      }))}
      reset={reset}
      note={(ticked) =>
        savedScores &&
        changes.some((c) => ticked.has(c.key) && SCORING_KEYS.has(c.key)) && (
          <Notice tone="info">{tx('Saved scores do not change.')}</Notice>
        )
      }
      onBack={onBack}
      onApply={(keys) =>
        onApply(
          Object.fromEntries(
            changes.filter((c) => keys.includes(c.key)).map((c) => [c.key, c.suggested]),
          ) as SetupValues,
        )
      }
    />
  );
}

function Detail({
  id,
  knobs,
  onKnobs,
  context,
  fixedTeams,
  rolling,
  onBack,
  onReview,
}: {
  id: SituationId;
  knobs: Knobs;
  onKnobs: (knobs: Knobs) => void;
  context: SetupContext;
  fixedTeams: boolean;
  rolling: boolean;
  onBack: () => void;
  onReview: () => void;
}) {
  const { reason, cost } = tradeOff(id, knobs, fixedTeams);
  // The "Rounds" card has advice only when some number of rounds gives equal rests.
  const helps = id !== 'many' || restPlan(context, fixedTeams).kind === 'equal';
  return (
    <Stack gap="md">
      {helps && (
        <Stack gap={4}>
          {reason && <Text size="sm">{reason}</Text>}
          {cost && (
            <Text size="sm" c="dimmed">
              {cost}
            </Text>
          )}
          {id === 'social' && !fixedTeams && (
            <InfoHeading title={tx('More new partners')}>
              {tx(
                'Set the teammate repeat weight to 4. Leave the skill gap limit empty. The teams then stay as uneven as with the usual values.',
              )}{' '}
              {tx(
                'In round 1, the skill gap limit works only if the players have starting strengths.',
              )}
            </InfoHeading>
          )}
        </Stack>
      )}
      {sliders(id, context.points, fixedTeams, rolling).map((slider) => {
        const shown = slider.format(knobs[slider.knob]!);
        return (
          <Stack key={slider.knob} gap={4}>
            <Text size="sm" fw={500}>
              {slider.label}: {shown}
            </Text>
            <Slider
              min={slider.min}
              max={slider.max}
              step={slider.step}
              label={null}
              thumbLabel={slider.label}
              thumbValueText={shown}
              value={knobs[slider.knob]!}
              onChange={(v) => onKnobs({ ...knobs, [slider.knob]: v })}
            />
          </Stack>
        );
      })}
      {simulates(id, fixedTeams) && (
        <Text variant="eyebrow" component="h4">
          {id === 'social' ? tx('Example: next round') : tx('Example')}
        </Text>
      )}
      <ExampleEvening situation={id} knobs={knobs} context={context} fixedTeams={fixedTeams} />
      <FormActions sticky onCancel={onBack} cancelLabel={tx('Back')}>
        {helps && (id !== 'many' || !rolling) && (
          <Button type="button" onClick={onReview}>
            {tx('Review changes')}
          </Button>
        )}
      </FormActions>
    </Stack>
  );
}
