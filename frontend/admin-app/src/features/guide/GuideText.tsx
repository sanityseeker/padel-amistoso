import { parts, type Text } from './guide';

/** A guide sentence with the names of buttons and tabs in bold. */
export function GuideText({ value }: { value: Text }) {
  return parts(value).map((part, i) =>
    part.label ? <strong key={i}>{part.text}</strong> : part.text,
  );
}
