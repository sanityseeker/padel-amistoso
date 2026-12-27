import { currentLanguage, t as tx, type Language } from '../../i18n';
import data from './guide.json';
import stories from './stories.json';

// The one source of the guide: the Guide page, the Info tabs and the downloaded runbook all read it.
// `[[Label]]` in a text is the English key of a button or tab, shown in the reader's language, so the
// guide always names a control exactly as the app does (tests/test_guide_content.py checks them).
export type Role = 'players' | 'organizers';
/** English is always there; a missing translation shows the English text. */
export type Text = { en: string } & Partial<Record<Language, string>>;
export interface Step {
  text: Text;
  /** A longer explanation, shown under the step. */
  note?: Text;
  /** Screenshot name; `npm run guide:shots` makes one per language. */
  shot?: string;
}
export interface Task {
  id: string;
  group: Group;
  title: Text;
  summary: Text;
  steps: Step[];
  /** An app page where the reader can do the task. */
  open?: string;
}

export type Group = 'before' | 'during' | 'after';
export const GROUPS: { id: Group; label: string }[] = [
  { id: 'before', label: 'Before the event' },
  { id: 'during', label: 'During the event' },
  { id: 'after', label: 'After the matches' },
];
/** One stage of a first event: why, what to do, what the others see, and how to know it worked. */
export interface Stage {
  title: Text;
  goal: Text;
  steps: Step[];
  others: Text;
  done: Text;
  questions: { q: Text; a: Text }[];
}
/** A whole event told from start to finish, for a reader who never used the app. */
export interface Story {
  title: Text;
  intro: Text;
  stages: Stage[];
}
/** What is open: a task by its id, or a stage of a story by its number (from 1). */
export interface Selection {
  kind: 'task' | 'stage';
  id: string;
  /** A story other than the role's first one. */
  story?: string;
}

export const ROLES: Role[] = ['players', 'organizers'];
export const GUIDE = data as Record<Role, Task[]>;

export const STORIES: Record<string, Story> & Record<Role, Story> = stories;
/** Further stories of a role, under its first one: a whole event in one format. */
export const MORE_STORIES: Record<Role, string[]> = { players: [], organizers: ['pozo'] };
/** The story a selection belongs to; undefined when the role has no story of that name. */
export const storyOf = (role: Role, name?: string): Story | undefined =>
  !name ? STORIES[role] : MORE_STORIES[role].includes(name) ? STORIES[name] : undefined;

export const othersLabel = (role: Role) =>
  role === 'players' ? tx('What the others see') : tx('What the players see');

export const text = (value: Text) => value[currentLanguage()] || value.en;

export interface Part {
  text: string;
  /** A name of a button or tab. */
  label: boolean;
}

export function parts(value: Text): Part[] {
  // Numbered placeholders in labels show the first round, as the screenshots do.
  const vars = { n: 1, round: 1 };
  return text(value)
    .split(/\[\[(.*?)\]\]/)
    .map((piece, i) =>
      i % 2 ? { text: tx(piece, vars), label: true } : { text: piece, label: false },
    )
    .filter((part) => part.text);
}

const SHOTS = import.meta.glob<string>('./shots/*/*.webp', {
  query: '?url',
  import: 'default',
  eager: true,
});

export const shotUrl = (name: string) =>
  SHOTS[`./shots/${currentLanguage()}/guide-${name}.webp`] ??
  SHOTS[`./shots/en/guide-${name}.webp`];

/** Where the ring is in a picture: left, top, width and height, in percent. */
export type Spot = [number, number, number, number];
const SPOTS = import.meta.glob<Record<string, Spot>>('./shots/*/spots.json', {
  import: 'default',
  eager: true,
});

export const shotSpot = (name: string): Spot | undefined =>
  (SPOTS[`./shots/${currentLanguage()}/spots.json`] ?? SPOTS['./shots/en/spots.json'])?.[name];

/** The address of a role, or of one task or stage of it, to send to another person. */
export const guideUrl = (role: Role, selected?: Selection) =>
  `${window.location.origin}/guide/${role}${
    selected ? `?${new URLSearchParams(selectionParams(selected))}` : ''
  }`;

/** The query of the address that opens `selected`. */
export const selectionParams = ({ kind, id, story }: Selection): Record<string, string> => ({
  ...(story ? { story } : {}),
  [kind]: id,
});
