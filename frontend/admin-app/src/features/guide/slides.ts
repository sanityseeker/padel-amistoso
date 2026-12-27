import {
  GUIDE,
  storyOf,
  type Role,
  type Selection,
  type Stage,
  type Step,
  type Text,
} from './guide';

/** One screen of the deck. */
export interface Slide {
  section: number;
  kind: 'goal' | 'steps' | 'end';
  /** One step with a picture, and the steps without a picture that follow it. */
  steps: Step[];
  /** The number of the first step on this slide. */
  from: number;
}
/** One part of the bar at the top: a stage of the story, or a slide of a task. */
export interface Section {
  title: Text;
  first: number;
  length: number;
}
export interface Deck {
  title: Text;
  stages?: Stage[];
  sections: Section[];
  slides: Slide[];
  /** The slide to open first. */
  start: number;
  /** An app page where the reader can do the task. */
  open?: string;
}

function stepSlides(steps: Step[], section: (i: number) => number): Slide[] {
  const slides: Slide[] = [];
  steps.forEach((step, i) => {
    const last = slides.at(-1);
    if (!step.shot && last) last.steps.push(step);
    else
      slides.push({ section: section(slides.length), kind: 'steps', steps: [step], from: i + 1 });
  });
  return slides;
}

/** The slides of a stage or a task; undefined when the address names one that does not exist. */
export function deckOf(role: Role, { kind, id, story }: Selection): Deck | undefined {
  if (kind === 'task') {
    const task = GUIDE[role].find((t) => t.id === id);
    if (!task) return undefined;
    const slides = stepSlides(task.steps, (i) => i);
    return {
      title: task.title,
      sections: slides.map((_, first) => ({ title: task.title, first, length: 1 })),
      slides,
      start: 0,
      open: task.open,
    };
  }
  const found = storyOf(role, story);
  if (!found) return undefined;
  const { title, stages } = found;
  const slides: Slide[] = [];
  const sections = stages.map((stage, section): Section => {
    const first = slides.length;
    slides.push(
      { section, kind: 'goal', steps: [], from: 0 },
      ...stepSlides(stage.steps, () => section),
      { section, kind: 'end', steps: [], from: 0 },
    );
    return { title: stage.title, first, length: slides.length - first };
  });
  const start = sections[Number(id) - 1]?.first;
  return start === undefined ? undefined : { title, stages, sections, slides, start };
}
