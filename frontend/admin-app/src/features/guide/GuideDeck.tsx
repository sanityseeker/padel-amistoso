import { useEffect, useState } from 'react';
import { Carousel } from '@mantine/carousel';
import '@mantine/carousel/styles.css';
import {
  Accordion,
  ActionIcon,
  Button,
  Group,
  Modal,
  Paper,
  SimpleGrid,
  Stack,
  Text,
  Title,
  UnstyledButton,
  VisuallyHidden,
} from '@mantine/core';
import { useReducedMotion } from '@mantine/hooks';
import {
  IconArrowLeft,
  IconArrowRight,
  IconCheck,
  IconEye,
  IconShare,
  IconX,
} from '@tabler/icons-react';
import type { EmblaCarouselType, EmblaOptionsType } from 'embla-carousel';
import { Link } from 'react-router-dom';
import { t as tx, useLocale } from '../../i18n';
import { ZoomableImage } from '../../ui/ZoomableImage';
import { GuidePicture } from './GuidePicture';
import { GuideText } from './GuideText';
import { othersLabel, shotUrl, text, type Role, type Stage } from './guide';
import type { Deck, Slide } from './slides';
import classes from './Guide.module.css';

// A mouse selects text; only a finger drags the slides.
const EMBLA: Partial<EmblaOptionsType> = {
  duration: 18,
  watchDrag: (_, e) => e.type !== 'mousedown',
};

function GoalSlide({ stage, label }: { stage: Stage; label: string }) {
  return (
    <Stack gap="md" className={classes.goal}>
      <Text variant="eyebrow">{label}</Text>
      <Title order={2} className={classes.goalTitle}>
        {text(stage.title)}
      </Title>
      <Text size="lg">
        <GuideText value={stage.goal} />
      </Text>
    </Stack>
  );
}

function EndSlide({ role, stage }: { role: Role; stage: Stage }) {
  return (
    <Stack gap="lg" className={classes.end}>
      <SimpleGrid cols={{ base: 1, sm: 2 }}>
        <Paper p="md" withBorder>
          <Group gap="xs" mb={4}>
            <IconCheck size={18} aria-hidden />
            <Text fw={600}>{tx('It worked if')}</Text>
          </Group>
          <Text>
            <GuideText value={stage.done} />
          </Text>
        </Paper>
        <Paper p="md" withBorder>
          <Group gap="xs" mb={4}>
            <IconEye size={18} aria-hidden />
            <Text fw={600}>{othersLabel(role)}</Text>
          </Group>
          <Text>
            <GuideText value={stage.others} />
          </Text>
        </Paper>
      </SimpleGrid>
      <Stack gap="xs">
        <Title order={3}>{tx('Questions at this stage')}</Title>
        <Accordion variant="separated">
          {stage.questions.map(({ q, a }, i) => (
            <Accordion.Item key={i} value={String(i)}>
              <Accordion.Control>
                <GuideText value={q} />
              </Accordion.Control>
              <Accordion.Panel>
                <GuideText value={a} />
              </Accordion.Panel>
            </Accordion.Item>
          ))}
        </Accordion>
      </Stack>
    </Stack>
  );
}

function StepsSlide({
  role,
  slide,
  open,
  onNext,
  onEnlarge,
}: {
  role: Role;
  slide: Slide;
  open?: string;
  onNext: () => void;
  onEnlarge: () => void;
}) {
  const shot = slide.steps[0]!.shot;
  return (
    <div className={classes.steps}>
      <Stack gap="sm" className={classes.words}>
        <ol start={slide.from} className={classes.list}>
          {slide.steps.map((step, i) => (
            <li key={i}>
              <Text className={classes.step}>
                <GuideText value={step.text} />
              </Text>
              {step.note && (
                <Text size="sm" c="dimmed" mt={4}>
                  <GuideText value={step.note} />
                </Text>
              )}
            </li>
          ))}
        </ol>
        {open && (
          <Button component={Link} to={open} variant="light" style={{ alignSelf: 'flex-start' }}>
            {tx('Open this page')}
          </Button>
        )}
      </Stack>
      {shot && (
        <GuidePicture
          role={role}
          shot={shot}
          alt={tx('Screenshot of step {n}', { n: slide.from })}
          onNext={onNext}
          onEnlarge={onEnlarge}
        />
      )}
    </div>
  );
}

/** The guide as slides: the stages stay at the top, and each slide moves in from the side. */
export function GuideDeck({
  role,
  deck,
  onStage,
  onShare,
  onClose,
}: {
  role: Role;
  deck: Deck;
  /** The reader went to another stage (from 1). */
  onStage: (number: number) => void;
  onShare: () => void;
  onClose: () => void;
}) {
  useLocale();
  const { sections, slides, stages } = deck;
  // The address changes with the stage, so the deck keeps the slide that it opened with.
  const [start] = useState(deck.start);
  const [index, setIndex] = useState(start);
  const [embla, setEmbla] = useState<EmblaCarouselType | null>(null);
  const [large, setLarge] = useState<string | null>(null);
  const still = useReducedMotion();
  const slide = slides[index]!;
  const section = sections[slide.section]!;
  const last = index === slides.length - 1;
  const total = sections.length;

  const go = (to: number) => {
    const next = slides[to];
    if (!next || to === index) return;
    setIndex(to);
    if (stages && next.section !== slide.section) onStage(next.section + 1);
  };
  const next = () => (last ? onClose() : go(index + 1));

  useEffect(() => {
    const from = embla?.selectedScrollSnap() ?? index;
    // A jump to another stage does not run through all the slides between.
    if (from !== index) embla?.scrollTo(index, still || Math.abs(from - index) > 1);
  }, [embla, index, still]);

  useEffect(() => {
    if (large) return;
    const key = (e: KeyboardEvent) => {
      if (e.key === 'ArrowRight' && !last) go(index + 1);
      if (e.key === 'ArrowLeft') go(index - 1);
    };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  });

  const label = stages
    ? tx('Stage {n} of {total}', { n: slide.section + 1, total })
    : tx('Step {n} of {total}', { n: slide.section + 1, total });
  const position = `${index - section.first + 1} / ${section.length}`;
  const nextLabel = last
    ? tx('Done')
    : slides[index + 1]!.section !== slide.section && stages
      ? tx('Next stage')
      : tx('Next');

  return (
    <Modal.Root opened onClose={onClose} fullScreen closeOnEscape={!large}>
      <Modal.Content classNames={{ content: classes.content }}>
        <Modal.Body className={classes.deck} data-testid="guide-deck">
          <header className={classes.header}>
            <Modal.Title className={classes.title}>{text(deck.title)}</Modal.Title>
            <Group gap="xs" wrap="nowrap">
              <ActionIcon
                variant="default"
                size="lg"
                aria-label={tx('Share this page')}
                onClick={onShare}
              >
                <IconShare size={18} aria-hidden />
              </ActionIcon>
              <ActionIcon variant="default" size="lg" aria-label={tx('Close')} onClick={onClose}>
                <IconX size={18} aria-hidden />
              </ActionIcon>
            </Group>
          </header>
          <nav aria-label={stages ? tx('Stages') : tx('Steps')}>
            <ol className={classes.bar}>
              {sections.map((s, i) => {
                const seen = Math.min(1, Math.max(0, (index - s.first + 1) / s.length));
                return (
                  <li key={i}>
                    <UnstyledButton
                      className={classes.section}
                      aria-current={i === slide.section ? 'step' : undefined}
                      aria-label={
                        stages
                          ? `${i + 1}. ${text(s.title)}`
                          : tx('Step {n} of {total}', { n: i + 1, total })
                      }
                      onClick={() => go(s.first)}
                    >
                      <span className={classes.track}>
                        <span style={{ width: `${seen * 100}%` }} />
                      </span>
                      {stages && (
                        <span className={classes.sectionTitle}>
                          {i + 1}. {text(s.title)}
                        </span>
                      )}
                    </UnstyledButton>
                  </li>
                );
              })}
            </ol>
          </nav>
          <Text size="sm" fw={600} className={stages ? classes.phoneOnly : undefined}>
            {stages ? `${slide.section + 1}. ${text(section.title)}` : label}
          </Text>
          <VisuallyHidden aria-live="polite">{`${label}, ${position}`}</VisuallyHidden>
          <Carousel
            getEmblaApi={setEmbla}
            initialSlide={start}
            onSlideChange={go}
            withControls={false}
            withKeyboardEvents={false}
            height="100%"
            slideGap={0}
            emblaOptions={EMBLA}
            className={classes.carousel}
          >
            {slides.map((s, i) => (
              <Carousel.Slide key={i} inert={i !== index} className={classes.slide}>
                {/* The neighbours are ready for a swipe; the other slides load no pictures. */}
                {Math.abs(i - index) <= 1 &&
                  (s.kind === 'goal' ? (
                    <GoalSlide
                      stage={stages![s.section]!}
                      label={tx('Stage {n} of {total}', { n: s.section + 1, total })}
                    />
                  ) : s.kind === 'end' ? (
                    <EndSlide role={role} stage={stages![s.section]!} />
                  ) : (
                    <StepsSlide
                      role={role}
                      slide={s}
                      open={i === slides.length - 1 ? deck.open : undefined}
                      onNext={next}
                      onEnlarge={() => setLarge(s.steps[0]!.shot!)}
                    />
                  ))}
              </Carousel.Slide>
            ))}
          </Carousel>
          <footer className={classes.footer}>
            <Button
              variant="default"
              leftSection={<IconArrowLeft size={16} />}
              disabled={index === 0}
              onClick={() => go(index - 1)}
            >
              {tx('Back')}
            </Button>
            {stages && (
              <Text size="sm" c="dimmed" aria-hidden>
                {position}
              </Text>
            )}
            <Button
              rightSection={last ? <IconCheck size={16} /> : <IconArrowRight size={16} />}
              onClick={next}
            >
              {nextLabel}
            </Button>
          </footer>
          <Modal
            opened={!!large}
            onClose={() => setLarge(null)}
            fullScreen
            title={tx('Screenshot of step {n}', { n: slide.from })}
            closeButtonProps={{ 'aria-label': tx('Close') }}
          >
            {large && (
              <ZoomableImage
                src={shotUrl(large)}
                alt={tx('Screenshot of step {n}', { n: slide.from })}
                maxHeight="calc(100dvh - 6rem)"
              />
            )}
          </Modal>
        </Modal.Body>
      </Modal.Content>
    </Modal.Root>
  );
}
