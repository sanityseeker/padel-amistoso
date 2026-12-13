---
paths:
  - "backend/tournaments/**"
  - "backend/models.py"
  - "backend/viz/**"
---

# Tournament engine (`backend/tournaments/`, `backend/models.py`)

Pure logic. No FastAPI or HTTP code here. Routes in `backend/api/routes_*.py` call into
these modules.

- `models.py`: core dataclasses/enums that every tournament type shares (`Player`, `Match`,
  `Court`, `Sport`, `TournamentType`, phase enums, etc.).
- `group_stage.py`: round-robin groups. `playoff.py` / `playoff_tournament.py`: single
  and double elimination brackets. `group_playoff.py`: runs groups, then play-offs.
- `mexicano/`: `grouping.py` (pairing, skill gap, repeat avoidance), `scoring.py` (win
  bonus, strength weighting, loss discount), `sit_outs.py`. The README explains the
  tuning knobs.
- `pairing.py`: shared 2v2 pairing + partner/opponent history utilities.
- `set_format.py`: set-score arithmetic, including the third-set decider (full set or
  match tie-break to 10).
- `live_courts.py`: live court queue. `assign_courts` makes the first plan, and
  `refill_courts` plans again after every change (a result, a cleared result, a
  withdrawal, new matches, a court edit).
- `court_preferences.py`: preferred (not reserved) courts per group or per Espejo bracket
  side.
- `withdrawal.py`: withdraws a participant (route: `api/routes_withdrawals.py`).
- `player_secrets.py`: passphrase/QR generation for player self-scoring.
- `elo.py`: the margin-aware ELO formula (see `ratings-elo.md`).
- `errors.py`: shared engine exceptions.
- `backend/viz/bracket_schema.py`: draws bracket diagrams with networkx/matplotlib.
