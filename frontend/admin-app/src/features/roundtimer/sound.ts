// The signals of the round countdown, made with Web Audio: a tone at the start, one minute before the
// end and at zero. Browsers play nothing until someone taps the page, so the wish to hear them is kept
// per device and the sound itself is unlocked again after every reload.
import { useEffect, useRef, useSyncExternalStore } from 'react';
import type { RoundTimer } from './useRoundTimer';

export type SoundPlace = 'tv' | 'organizer';
type Signal = 'test' | 'start' | 'minute' | 'zero';

const KEYS: Record<SoundPlace, string> = {
  tv: 'amistoso-tv-sound',
  organizer: 'amistoso-timer-sound',
};
/** Pitch in hertz and length in seconds. */
const TONES: Record<Signal, [number, number]> = {
  test: [880, 0.15],
  start: [660, 0.5],
  minute: [880, 0.25],
  zero: [880, 1.5],
};
/** A signal that is more seconds late than this is not played: the page slept through it. */
const LATE = 5;

const audioContext = (): typeof AudioContext | undefined =>
  window.AudioContext ??
  (window as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;

let context: AudioContext | null = null;
const listeners = new Set<() => void>();
const notify = () => listeners.forEach((listener) => listener());
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

function stored(place: SoundPlace): boolean {
  try {
    return localStorage.getItem(KEYS[place]) === '1';
  } catch {
    return false;
  }
}
function store(place: SoundPlace, wanted: boolean) {
  try {
    if (wanted) localStorage.setItem(KEYS[place], '1');
    else localStorage.removeItem(KEYS[place]);
  } catch {
    /* Only remembered for next time. */
  }
  notify();
}

/** Only works from a tap. */
export async function unlockSound() {
  const Context = audioContext();
  if (!Context) return;
  context ??= new Context();
  context.onstatechange = notify;
  // Called before the first await, while the browser still counts this as the tap.
  await context.resume().catch(() => {});
  notify();
}

function play(signal: Signal) {
  // A tone given to a locked context would sound later, at the next tap.
  if (context?.state !== 'running') return;
  const [pitch, length] = TONES[signal];
  const oscillator = context.createOscillator();
  const gain = context.createGain();
  const at = context.currentTime;
  oscillator.frequency.value = pitch;
  gain.gain.setValueAtTime(0.5, at);
  gain.gain.setValueAtTime(0.5, at + length - 0.05);
  gain.gain.linearRampToValueAtTime(0, at + length);
  oscillator.connect(gain);
  gain.connect(context.destination);
  oscillator.start(at);
  oscillator.stop(at + length);
}

/** The switch of one place. `on`: tones will be heard. `wanted` alone: a tap is still needed. */
export function useSoundSwitch(place: SoundPlace) {
  const wanted = useSyncExternalStore(subscribe, () => stored(place));
  const running = useSyncExternalStore(subscribe, () => context?.state === 'running');
  const on = wanted && running;
  return {
    supported: !!audioContext(),
    wanted,
    on,
    toggle: () => {
      if (on) return store(place, false);
      store(place, true);
      void unlockSound().then(() => play('test'));
    },
  };
}

// Kept outside the components: a new render, a remount or a second clock must not repeat a signal.
const counting = new Map<string, { run: string; deadline: number; length: number }>();
const given = new Set<string>();

function follow(tid: string, timer: RoundTimer) {
  const run = timer.run ?? '';
  if (timer.deadline)
    counting.set(tid, { run, deadline: timer.deadline, length: (timer.minutes ?? 0) * 60 });
  // The server may call it finished a moment before this device reaches zero.
  else if (timer.state !== 'finished' || counting.get(tid)?.run !== run) counting.delete(tid);
}

/** The signal that is due now, returned once per run of the countdown. */
function due(tid: string): Signal | null {
  const clock = counting.get(tid);
  if (!clock) return null;
  const left = (clock.deadline - Date.now()) / 1000;
  let signal: Signal | null = null;
  if (left <= 0) signal = left > -LATE ? 'zero' : null;
  else if (clock.length - left < LATE) signal = 'start';
  else if (clock.length > 60 && left <= 60 && left > 60 - LATE) signal = 'minute';
  const key = `${tid}:${clock.run}:${signal}`;
  if (!signal || given.has(key)) return null;
  given.add(key);
  return signal;
}

/** Play the signals of *timer*. A signal that falls due while *wanted* is off is dropped. */
export function useTimerSignals(tid: string, timer: RoundTimer | null, wanted: boolean) {
  const want = useRef(wanted);
  want.current = wanted;
  useEffect(() => {
    if (!timer) return;
    follow(tid, timer);
    const check = () => {
      const signal = due(tid);
      if (signal && want.current) play(signal);
    };
    check();
    const interval = window.setInterval(check, 250);
    return () => window.clearInterval(interval);
  }, [tid, timer]);
}
