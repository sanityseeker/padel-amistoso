/** Nobody who may send this score is signed in on this device. */
export class LoginNeeded extends Error {}

export interface Reply {
  ok: boolean;
  review?: boolean;
}
