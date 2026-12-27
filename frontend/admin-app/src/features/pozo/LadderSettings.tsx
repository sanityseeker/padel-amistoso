// The settings of a running Pozo. Only changed values are sent, so two organizers do not undo each
// other; the minutes per match belong to the round timer.
import { useState } from 'react';
import { Button, Input, NumberInput, SegmentedControl, Stack, Switch } from '@mantine/core';
import { write } from '../../api';
import { t as tx, useLocale } from '../../i18n';
import { FormActions, MutationError, Section } from '../../ui';
import { useAdminMutation } from '../../useAdminMutation';
import { useRoundTimerAction } from '../roundtimer/RoundTimerPanel';
import { timerPossible, useRoundTimer } from '../roundtimer/useRoundTimer';
import { MAX_ROUNDS, type PozoStatus } from './model';

export function LadderSettings({ tid, status }: { tid: string; status: PozoStatus }) {
  useLocale();
  const timer = useRoundTimer(tid, timerPossible(status));
  const setTimer = useRoundTimerAction(tid);
  const [rounds, setRounds] = useState<number | string>(status.num_rounds || 8);
  const [rolling, setRolling] = useState(!status.num_rounds);
  const [every, setEvery] = useState<number | string>(status.shuffle_every);
  const [total, setTotal] = useState<number | string>(status.time_limit_minutes ?? '');
  const [unit, setUnit] = useState(status.unit);
  const [typed, setTyped] = useState<number | string | null>(null);
  const minutes = typed ?? timer?.minutes ?? '';
  const counting = timer?.state === 'running' || timer?.state === 'paused';
  // A result exists, so what a score counts is fixed.
  const scored = status.leaderboard.some((r) => r.wins + (r.losses ?? 0) > 0);

  const save = useAdminMutation({
    request: async () => {
      const changes: Record<string, number | string | null> = {};
      const numRounds = rolling ? 0 : Number(rounds);
      if (numRounds !== status.num_rounds) changes.num_rounds = numRounds;
      if (!status.team_mode && every !== '' && Number(every) !== status.shuffle_every)
        changes.shuffle_every = Number(every);
      const limit = total === '' ? null : Number(total);
      if (limit !== status.time_limit_minutes) changes.time_limit_minutes = limit;
      if (unit !== status.unit) changes.unit = unit;
      if (Object.keys(changes).length)
        await write(`/tournaments/${tid}/pozo/settings`, changes, 'PATCH');
      if (timer && typed !== null && !counting) {
        if (typed === '') {
          if (timer.state !== 'off') await setTimer.mutateAsync({ action: 'off' });
        } else if (Number(typed) !== timer.minutes)
          await setTimer.mutateAsync({ action: 'reset', minutes: Number(typed) });
      }
    },
    invalidate: [['admin', 'tournament', tid]],
    success: 'Settings saved',
    onSuccess: () => setTyped(null),
  });

  return (
    <Section title={tx('Rounds')} description={tx('Changes apply from the next round.')}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <Stack gap="sm">
          <NumberInput
            label={tx('Rounds')}
            min={Math.max(1, status.current_round)}
            max={MAX_ROUNDS}
            allowDecimal={false}
            clampBehavior="none"
            required={!rolling}
            disabled={rolling}
            value={rounds}
            onChange={setRounds}
          />
          <Switch
            label={tx('Rolling rounds')}
            checked={rolling}
            onChange={(e) => setRolling(e.currentTarget.checked)}
          />
          {!status.team_mode && (
            <NumberInput
              label={tx('New partners every … rounds')}
              min={0}
              max={100}
              allowDecimal={false}
              allowNegative={false}
              required
              value={every}
              onChange={setEvery}
            />
          )}
          <NumberInput
            label={tx('Total time (minutes)')}
            placeholder={tx('No limit')}
            min={15}
            max={600}
            allowDecimal={false}
            allowNegative={false}
            clampBehavior="none"
            value={total}
            onChange={setTotal}
          />
          <Input.Wrapper
            label={tx('Score in')}
            description={scored ? tx('Fixed after the first score.') : undefined}
          >
            <SegmentedControl
              fullWidth
              mt={4}
              disabled={scored}
              aria-label={tx('Score in')}
              value={unit}
              onChange={(value) => setUnit(value === 'points' ? 'points' : 'games')}
              data={[
                { value: 'games', label: tx('Games') },
                { value: 'points', label: tx('Points') },
              ]}
            />
          </Input.Wrapper>
          {timer && (
            <NumberInput
              label={tx('Minutes per match')}
              description={counting ? tx('Reset the timer to change it.') : undefined}
              placeholder={tx('No timer')}
              min={1}
              max={180}
              allowDecimal={false}
              allowNegative={false}
              disabled={counting}
              value={minutes}
              onChange={setTyped}
            />
          )}
          <MutationError error={save.error} />
          <FormActions>
            <Button type="submit" loading={save.isPending}>
              {tx('Save')}
            </Button>
          </FormActions>
        </Stack>
      </form>
    </Section>
  );
}
