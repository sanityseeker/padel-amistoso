import { useEffect, useRef, useState } from 'react';
import {
  Badge,
  Button,
  Flex,
  Group,
  NavLink,
  Radio,
  ScrollArea,
  Stack,
  Text,
  VisuallyHidden,
} from '@mantine/core';
import { IconBuilding, IconChevronDown, IconCreditCard, IconUsersGroup } from '@tabler/icons-react';
import { t as tx, useLocale } from '../../../i18n';
import type { Entry } from '../../../player/types';
import { ResponsiveSheet, StatusBadge } from '../../../ui';
import { openPaymentOf, usePayments } from '../payments';
import { inScope, isLive } from '../scopes';

// The player's communities and clubs as one row of pills, one tap each. The picked one narrows every Hub
// page, so each pill also counts what waits there: tournaments in progress and fees to pay. On a phone
// the row scrolls sideways, and the button at its end opens the full list. Wider screens wrap the pills.
export function ScopePicker({
  scope,
  options,
  onScope,
  liveEntries,
}: {
  scope: string;
  options: { value: string; label: string }[];
  onScope: (scope: string) => void;
  /** Every entry, whatever is picked: the counts are for the other pills too. */
  liveEntries: Entry[];
}) {
  useLocale();
  const payments = usePayments();
  const [listing, setListing] = useState(false);
  const [overflows, setOverflows] = useState(false);
  const viewport = useRef<HTMLDivElement>(null);
  const row = useRef<HTMLDivElement>(null);
  const rows = options.map((o) => {
    const entries = liveEntries.filter((e) => !e.entity_deleted && inScope(e, o.value));
    // A fee shared by several events is one debt.
    const fees = new Set(
      entries
        .map((e) => openPaymentOf(payments.data, e))
        .filter((p) => p?.status === 'unpaid')
        .map((p) => p!.key),
    );
    return { ...o, active: entries.filter(isLive).length, fees: fees.size };
  });
  // What waits for the player comes first, so the scrolling row does not hide it. Picking a pill does
  // not move it.
  const pills = [
    ...rows.filter((r) => r.active || r.fees),
    ...rows.filter((r) => !r.active && !r.fees),
  ];
  const order = pills.map((r) => r.value).join();

  useEffect(() => {
    const view = viewport.current;
    if (!view || !row.current) return;
    const measure = () => setOverflows(view.scrollWidth > view.clientWidth + 1);
    const observer = new ResizeObserver(measure);
    observer.observe(view);
    observer.observe(row.current);
    return () => observer.disconnect();
  }, []);

  // Bring the picked pill into the row. Sideways only: scrollIntoView could also move the page.
  useEffect(() => {
    const view = viewport.current;
    const pill = row.current?.querySelector<HTMLElement>('[data-picked]');
    if (!view || !pill) return;
    const box = view.getBoundingClientRect();
    const at = pill.getBoundingClientRect();
    if (at.left < box.left || at.right > box.right) view.scrollLeft += at.left - box.left;
  }, [scope, order, overflows]);

  return (
    <>
      <Group wrap="nowrap" gap="xs" align="flex-start">
        <Radio.Group
          value={scope}
          onChange={onScope}
          label={<VisuallyHidden>{tx('Community or club')}</VisuallyHidden>}
          // Only for screen readers: out of the flow, or the empty label leaves a blank line.
          labelProps={{ pos: 'absolute' }}
          flex={1}
          miw={0}
        >
          <ScrollArea type="never" scrollbars="x" viewportRef={viewport}>
            <Flex ref={row} gap={6} wrap={{ base: 'nowrap', sm: 'wrap' }}>
              {pills.map((r) => {
                const on = r.value === scope;
                return (
                  <Radio.Card
                    key={r.value}
                    value={r.value}
                    data-picked={on || undefined}
                    radius="xl"
                    w="auto"
                    flex="0 0 auto"
                    px="sm"
                    mih={44}
                    bg={on ? 'var(--mantine-primary-color-light)' : 'var(--mantine-color-default)'}
                    bd={`1px solid var(--mantine-${on ? 'primary-color-filled' : 'color-default-border'})`}
                  >
                    <Group wrap="nowrap" gap={6}>
                      <Text size="sm" fw={on ? 700 : 500} style={{ whiteSpace: 'nowrap' }}>
                        {r.label}
                      </Text>
                      {r.active > 0 && (
                        <Badge variant="light" color="court" px={7}>
                          <span aria-hidden>{r.active}</span>
                          <VisuallyHidden>{tx('Active: {n}', { n: r.active })}</VisuallyHidden>
                        </Badge>
                      )}
                      {r.fees > 0 && (
                        <Badge
                          variant="light"
                          color="red"
                          px={7}
                          leftSection={<IconCreditCard size={13} aria-hidden />}
                        >
                          <span aria-hidden>{r.fees}</span>
                          <VisuallyHidden>{tx('To pay: {n}', { n: r.fees })}</VisuallyHidden>
                        </Badge>
                      )}
                    </Group>
                  </Radio.Card>
                );
              })}
            </Flex>
          </ScrollArea>
        </Radio.Group>
        {overflows && (
          <Button
            variant="default"
            radius="xl"
            h={44}
            px="sm"
            style={{ flexShrink: 0 }}
            rightSection={<IconChevronDown size={16} aria-hidden />}
            aria-label={tx('Show all ({n})', { n: rows.length })}
            onClick={() => setListing(true)}
          >
            {rows.length}
          </Button>
        )}
      </Group>
      <ResponsiveSheet
        opened={listing}
        onClose={() => setListing(false)}
        title={tx('Community or club')}
      >
        <Stack gap={4}>
          {rows.map((r) => {
            const Icon = r.value.startsWith('club:') ? IconBuilding : IconUsersGroup;
            return (
              <NavLink
                key={r.value}
                component="button"
                type="button"
                mih={48}
                active={r.value === scope}
                aria-current={r.value === scope || undefined}
                label={r.label}
                leftSection={<Icon size={18} aria-hidden />}
                rightSection={
                  <Group wrap="nowrap" gap={4}>
                    {r.active > 0 && (
                      <StatusBadge tone="info">{tx('Active: {n}', { n: r.active })}</StatusBadge>
                    )}
                    {r.fees > 0 && (
                      <StatusBadge tone="danger">{tx('To pay: {n}', { n: r.fees })}</StatusBadge>
                    )}
                  </Group>
                }
                onClick={() => {
                  onScope(r.value);
                  setListing(false);
                }}
              />
            );
          })}
        </Stack>
      </ResponsiveSheet>
    </>
  );
}
