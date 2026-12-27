"""Round timer: one countdown per Pozo for the matches of the current round.

It never touches scores or rounds. A running timer is one stored end time, so nothing
is written per second and a restart does not stop it. Clients get the seconds that are
left, so a device with a wrong clock shows the same countdown. The first start also
starts the total time of the Pozo.
"""

from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response

from ..auth.deps import get_current_user
from ..auth.models import User
from ..models import PozoPhase
from ..tournaments.pozo import PozoTournament
from .db import get_db
from .helpers import _require_editor_access
from .schemas import RoundTimer, RoundTimerAction, RoundTimerRequest, RoundTimerResponse
from .sse import notify_tournament
from .state import _tournaments, bump_tournament_version, get_tournament_lock, save_tournament

router = APIRouter(prefix="/api/tournaments", tags=["round-timer"])

_now = time.time


def round_key(tournament: object) -> str | None:
    """The round a timer belongs to now, or ``None`` where there is no timer."""
    if (
        not isinstance(tournament, PozoTournament)
        or tournament.phase != PozoPhase.ROUNDS
        or tournament.rounds_ended
        or tournament.current_round < 1
    ):
        return None
    return f"pozo:{tournament.current_round}"


def view(timer: RoundTimer | None, key: str | None, now: float) -> RoundTimerResponse:
    """What the screens show for the stored *timer* while round *key* is played."""
    if key is None:
        return RoundTimerResponse(available=False, state="off")
    if timer is None:
        return RoundTimerResponse(available=True, state="off")
    state, remaining = "ready", timer.minutes * 60.0
    # A timer of an earlier round shows the full time again, not started.
    if timer.round_key == key:
        if timer.ends_at is not None:
            remaining = max(0.0, timer.ends_at - now)
            state = "running" if remaining > 0 else "finished"
        elif timer.remaining_seconds is not None:
            state, remaining = "paused", timer.remaining_seconds
    return RoundTimerResponse(
        available=True,
        state=state,
        minutes=timer.minutes,
        remaining_seconds=remaining,
        run=None if state == "ready" else timer.run,
    )


def apply(
    timer: RoundTimer | None,
    action: RoundTimerAction,
    minutes: int | None,
    key: str,
    now: float,
) -> RoundTimer | None:
    """The timer to store after *action*. An action with nothing to do returns *timer* unchanged,
    so a double tap or a second organizer is harmless.

    Raises:
        ValueError: when a timer has to be set up and no number of minutes is known.
    """
    if action == RoundTimerAction.OFF:
        return None
    current = timer if timer is not None and timer.round_key == key else None
    running = current is not None and current.ends_at is not None and current.ends_at > now
    if action == RoundTimerAction.PAUSE:
        if not running:
            return timer
        return current.model_copy(update={"ends_at": None, "remaining_seconds": current.ends_at - now})
    if action == RoundTimerAction.START:
        if running:
            return timer
        if current is not None and current.remaining_seconds is not None:
            return current.model_copy(update={"ends_at": now + current.remaining_seconds, "remaining_seconds": None})
    length = minutes or (timer.minutes if timer is not None else None)
    if length is None:
        raise ValueError("Set the minutes first")
    if action != RoundTimerAction.START:
        return RoundTimer(minutes=length, round_key=key)
    return RoundTimer(minutes=length, round_key=key, ends_at=now + length * 60, run=uuid.uuid4().hex[:8])


def _tournament(tid: str) -> object:
    data = _tournaments.get(tid)
    if data is None:
        raise HTTPException(404, "Tournament not found")
    return data["tournament"]


def load_timer(tid: str) -> RoundTimer | None:
    """The stored timer; ``None`` when the Pozo has none."""
    with get_db() as conn:
        row = conn.execute("SELECT round_timer FROM tournaments WHERE id = ?", (tid,)).fetchone()
    return RoundTimer.model_validate_json(row["round_timer"]) if row and row["round_timer"] else None


def _store(tid: str, timer: RoundTimer | None) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE tournaments SET round_timer = ? WHERE id = ?",
            (timer.model_dump_json() if timer else None, tid),
        )


def set_up_timer(tid: str, minutes: int) -> None:
    """Give a new Pozo its timer, ready for round 1.  The caller saves the tournament."""
    _store(tid, RoundTimer(minutes=minutes, round_key="pozo:1"))


def reset_timer(tid: str) -> None:
    """Stop the countdown and keep the minutes.  The caller saves, which tells the screens.

    A new round, an undo or the end of the rounds needs this: the round number alone
    does not tell an undone and redrawn round from the one that was timed.
    """
    timer = load_timer(tid)
    if timer is not None and (timer.ends_at is not None or timer.remaining_seconds is not None):
        _store(tid, timer.model_copy(update={"ends_at": None, "remaining_seconds": None}))


@router.get("/{tid}/round-timer", response_model=RoundTimerResponse)
def get_round_timer(tid: str, response: Response) -> RoundTimerResponse:
    """Public, like the TV page that shows it."""
    tournament = _tournament(tid)
    response.headers["Cache-Control"] = "no-store"
    return view(load_timer(tid), round_key(tournament), _now())


@router.post("/{tid}/round-timer", response_model=RoundTimerResponse)
async def set_round_timer(
    tid: str, req: RoundTimerRequest, user: User = Depends(get_current_user)
) -> RoundTimerResponse:
    """Start, pause, reset or switch off the countdown (editors only).

    The total time of the Pozo starts with the first start. Switching the timer off
    before that starts it too, and so does the draw of round 2.
    """
    _require_editor_access(tid, user)
    async with get_tournament_lock(tid):
        tournament = _tournament(tid)
        key = round_key(tournament)
        if key is None:
            raise HTTPException(409, "The round timer is not available now")
        stored = load_timer(tid)
        now = _now()
        try:
            timer = apply(stored, req.action, req.minutes, key, now)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if timer != stored:
            _store(tid, timer)
            starts_clock = req.action in (RoundTimerAction.START, RoundTimerAction.OFF)
            if starts_clock and tournament.started_at is None:
                tournament.start_clock(now)
                await save_tournament(tid)
            else:
                bump_tournament_version(tid)
                notify_tournament(tid)
        return view(timer, key, now)
