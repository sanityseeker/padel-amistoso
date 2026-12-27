/** Nobody who may send this score is signed in on this device. */
export class LoginNeeded extends Error {}

export interface Reply {
  ok: boolean;
  review?: boolean;
  /** Pozo: a corrected result left the next round drawn from the old one. */
  next_round_can_be_redrawn?: boolean;
}
