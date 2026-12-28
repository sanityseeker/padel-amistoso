# Torneos Amistosos

Torneos Amistosos is an app to organize **padel** and **tennis** events. With this app, you can:

- Run tournaments in three formats.
- Open registration lobbies with custom questions.
- Share a live public view with all players.

Did you find a bug or unexpected behavior, or do you have a suggestion? [Open an issue on GitHub](https://github.com/sanityseeker/padel-amistoso/issues/new).

The app supports five tournament formats:

| Format | Description |
| --- | --- |
| **Group + Play-off** | Round-robin groups, then a single-elimination or double-elimination bracket |
| **Mexicano** | New pairings each round from the ratings, a fixed total of points per match, and optional seeded play-offs |
| **Dynamic League** | Rounds over many weeks with full matches in sets; new opponents each round from the standings |
| **Pozo** | Short matches on a ladder of courts for one evening: winners move up, losers move down, with a round timer and an optional final |
| **Direct Play-offs** | No group stage: seed the players and play a bracket immediately |

You can try the app on two demo sites:

**Quick demo:** [demo.amistoso.club](https://demo.amistoso.club). Use this site to test the match generation: create a tournament, enter scores, and see how the app makes the next rounds and the brackets. When you arrive, the site creates a **temporary demo account** for you. You do not have to sign up. The login screen of the main site also has the button **Open the demo sandbox**, which opens this site. The account has these limits:

- It can have only **one active tournament** at a time.
- It has a limited set of admin functions.
- The app **deletes the account and all its data automatically after 3 days**.

**Full sandbox:** [padel-amistoso.onrender.com](https://padel-amistoso.onrender.com). Log in with `admin` / `admin` to use all features (lobbies, clubs, communities, Player Hub, custom addresses, and more).

> The full sandbox runs on a free tier. After a period with no use, the app can need approximately 30 s to start. **Do not use the demo sites for real tournaments.**

## Project status

This project is a prototype and it continues to change. One data scientist with basic frontend knowledge built it, with much help from AI tools. Bugs and API changes are possible.

---

## Contents

**If you are a new user, read [Quick start](#quick-start) first. Then read [Using the app](#using-the-app). The detailed settings and formulas are in [Reference](#reference).**

- [Quick start](#quick-start) — requirements, local installation, stop and restart
- [Using the app](#using-the-app) — the usual workflow for organizers and players
  - [For organizers](#for-organizers)
  - [For players](#for-players)
- [Reference](#reference) — the detailed settings and formulas
  - [Mexicano advanced settings](#mexicano-advanced-settings)
  - [Dynamic League](#dynamic-league)
  - [Pozo](#pozo)
  - [Starting seeding (new tournaments)](#starting-seeding-new-tournaments)
  - [Seeding logic (play-offs)](#seeding-logic-play-offs)
  - [ELO rating system](#elo-rating-system)
  - [Authentication & API](#authentication--api)
- [Deployment & operations](#deployment--operations)
- [Development](#development)
- [License](#license)

> Tip: the app has an **Info** tab in the top navigation. This tab gives the same information as steps for players and for organizers. It is frequently the fastest way to learn the app.

---

## Quick start

### Prerequisites

- **Python 3.12+** — to see your version, run `python3 --version`.
- **[uv](https://docs.astral.sh/uv/)** — a fast Python package manager.

If you do not have `uv`, install it:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### Run it locally

```bash
# 1. Clone the repo (or download and unzip)
git clone <repo-url>
cd padel-amistoso

# 2. Install dependencies (creates .venv automatically)
uv sync

# 3. Build the React admin (Node.js 22.12+; Node 24 recommended)
npm --prefix frontend/admin-app ci
npm --prefix frontend/admin-app run build

# 4. Start the server
uv run uvicorn backend.api:app --reload --port 8000
```

1. Open <http://localhost:8000> in your browser.
2. Log in as `admin` with the initial password printed in the server terminal
   (or the value of `PADEL_ADMIN_PASSWORD`, if set). To change this account,
   see [Authentication](#authentication--api).

The interactive API documentation is at `/docs` (Swagger) and `/redoc`. With the `--reload` flag, the server restarts automatically when you change a Python file.

### Stopping and restarting

To stop the server, push **Ctrl+C**.

The app saves all tournament data to `data/padel.db` (SQLite) automatically. It saves after each score entry, each new round, and each play-off action. When you restart the server, all tournaments continue from the same point. Open the app and click the tournament that you want to continue.

To use a different data directory, set **`PADEL_DATA_DIR`**:

```bash
PADEL_DATA_DIR=/path/to/my/data uv run uvicorn backend.api:app --reload --port 8000
```

If you do not set this variable, the app uses `data/` in the project root.

To **delete all data** and start again with an empty app, delete the database file in your data directory:

```bash
rm data/padel.db          # default location
# or
rm /path/to/my/data/padel.db
```

---

## Using the app

## For organizers

### Creating a tournament

When you create a tournament, select a **format** and a **sport** (Padel or Tennis). The engine is the same for the two sports. Only the labels change: Team mode and Player mode become Doubles and Singles.

**Group + Play-off:**

1. The app puts the players or teams into groups. Each group plays a round-robin. With individual padel entries the partners change every round, so a group has no fixed number of matches.
2. The top N of each group go to a bracket (single elimination or double elimination).
3. In double elimination, a team is out after two losses. The champion of the winners' bracket and the champion of the losers' bracket play a Grand Final.

**Mexicano:**

1. In each round, the app makes new pairings from the current rankings.
2. After each round, the scores update a cumulative leaderboard.
3. The app proposes the pairings for the next round automatically. You can change them.
4. After a set number of rounds, the tournament goes to a seeded play-off. In rolling mode, you decide when this happens.
5. In individual mode, the app puts the top players into teams (#1+#2, #3+#4, …) before the bracket starts.

Mexicano has many settings for scoring and pairing. See [Mexicano advanced settings](#mexicano-advanced-settings) in the Reference section.

**Dynamic League:** a league over many weeks. Each round is a match day with a deadline, the players play full matches in sets, and the standings give league points (3/1/0). See [Dynamic League](#dynamic-league).

**Pozo:** short matches on a ladder of courts. After each round the winners move one court up and the losers one court down. A round timer can stop all courts together. See [Pozo](#pozo).

**Direct Play-offs:** there is no group stage. Seed the players in the order that you want, and play the bracket immediately.

**Date and place:** a tournament can have a start, an end (optional) and a place. Set them in the create form, or later in Tournament settings → **General**. A tournament made from a lobby takes the lobby's date and place, and then keeps its own copy. Every date shows in the time zone of the event, which is the time zone of the organizer's browser.

**Repeat event:** the menu of a tournament opens the create form with the same settings. The players and teams stay empty. The form suggests the same time a week later, the next one that is ahead. The date stays empty when the old tournament had none. After the create, the app also copies the TV, message and payment settings and the co-editors.

### Registration lobbies

1. Create a sign-up lobby.
2. Send the link to the players. Players register themselves with their name and answer the custom questions that you set.
3. When the registration closes, convert the lobby into a tournament with one click. The player passphrases stay the same. In a team tournament, each team member keeps their own passphrase.

You can also add **co-editors** (collaborators) to a registration lobby. Then more than one organizer can manage the registrations.

**Date, place and player limit:** a lobby can have a start, an end, a place and a limit of players (2 to 1000). The sign-up page, the Events page, the club page and the Player Hub show them, with a count such as "12 / 16". At the limit, the sign-up page refuses new players ("This sign-up is full."). An organizer can still add a player. There is no waiting list.

**Partner sign-up:** a switch in the lobby settings (off by default). A player can name a partner in the sign-up form or later. The partner does not have to be signed up yet.

- A pair exists only after the partner confirms, or after the organizer sets it (player menu → **Set partner**). Two players who name each other are a pair at once.
- A player without a partner is always fine. A named partner holds no place in a player limit. Each player pays their own fee.
- The public page does not show who is paired. The app sends push (or email, without push) to a signed-up player about a request, a confirmation, a refusal or the end of a pair. It never writes to a partner who has not signed up, and it sends at most 5 such messages per player per hour.
- When you convert the lobby, confirmed pairs are the teams, and **Auto pair** keeps them together.

**Calendar and reminder:** a dated event has an "Add to calendar" link (an `.ics` file; 2 hours when there is no end time). The day before, the app reminds the players. A lobby has the switch in **Email → Reminder**. A tournament has the method **Event reminder** in Settings → **Notifications**. If the date changes after the reminder went out, the app sends a new one the day before the new date. A change of date or place sends no message by itself.

**Repeat event:** the menu of a lobby makes a new lobby with the same settings, a week later. Players and payments are not copied. A join code is replaced by a new one.

Tip for organizers: tell players to link their registrations to the passphrase of their **Player Hub** profile, or to use the same email. Then the events show automatically on their `/player` dashboard.

### Collecting payments

The app does not process money. It only records which players paid the organizer or the club directly.

1. **Set the fee** on a lobby (Settings > Payments), or on a tournament without a lobby (Settings > Payments). The fee is per player, and it is the same for all players. To give a discount or a waiver, change the amount on the row of that player.
2. **Add the payment methods** that players must use: Bizum phone number, IBAN, Revolut or PayPal.me link, cash at the court, or free text. By default, a player sees the methods only after registration. This is because otherwise each person with the lobby link can see a phone number or an IBAN. To show the methods on the public page, select "always".
3. **Monitor the status** in the Payments panel. Each player has one status: unpaid, reported, paid, waived, refund due, or refunded. To change a status, use the "Mark paid" chips (cash, Bizum, transfer, other) or the status drop-down list. A summary badge shows the number of players who paid and the total amount. The app records each change in an audit log, with the name of the organizer.
4. **Remind unpaid players.** With a due date, the app reminds each unpaid player once, the day before it (turn this off in the payment settings). You can also send a reminder with one click. A player who reported a payment gets no reminder. Players with notifications on get a push message, also for a lobby. The message contains the amount, the methods, and the transfer reference of the player. The panel lists players without an email as unreachable.

Each player gets a short **transfer reference**, for example `PADEL-SUMMER-ANA`. The player writes it on the Bizum payment or the bank transfer. Then the lines on your bank statement match the names in the panel.

Payment data stays valid for the full life of an event:

- When you convert a lobby into a tournament, the fee and all statuses stay the same. The two views show the same list.
- In these cases, a paid row changes to **refund due**: you delete a registered player, a player cancels, or you delete the lobby. The app does not delete the row. It shows the row in a "Refunds pending" section.
- Many groups pay after the event. Thus players can see and report payments in their Player Hub, also after the registration link stops working.

### Communities and clubs

The app has two levels of scope:

- **Community**: the base scope of tournaments and registration lobbies.
- **Club**: an optional level on top of a community. A club adds branding, player-list tools, tiers, seasons, and tools for club teams.

Recommended setup:

1. Create one community for each venue, league, or group of events.
2. Set your default community. Then the app assigns new events to the correct community.
3. When an active community needs a logo and long-term progression, change it into a club.
4. Put the events into club seasons. Then the standings stay meaningful over time.

Operational notes:

- When you move a tournament or a lobby to a different community, the change is immediate. Use this function to clean up or migrate data.
- Use clubs for organizer teams that run regular events, for player tier ladders, and for club communications.

### Player codes

The app gives each player a unique **passphrase** (for example, `brave-little-tiger`) and a **QR code** automatically. On the tournament page, the Players tab shows the codes. There you can see, copy, print, or generate again the passphrase of each player. The same tab has the **Withdraw** action (see [Withdrawing a participant](#withdrawing-a-participant)).

### During the tournament

- **Record scores** as points or as best-of-3 sets (if the format supports it).
- **Scoring format of each match**: each match row has a format chip. The chip opens a popover with these settings:
  - The input mode (points or sets).
  - The points target (for Mexicano rounds). The app scales the standings to the total of the tournament.
  - The **third-set decider**: a full set, or a **match tie-break**. A match tie-break is a super tie-break to 10, with a 2-point lead to win. You enter it in the third-set boxes, and the app shows it as `6-4 3-6 [10-8]`. In the standings, the ELO margins, and the Player Hub, a match tie-break counts as one game, not as its points.

  The default decider of the tournament is in Tournament settings → Scoring. A match with its own format keeps that format. If you change the target or the decider of a finished match, you must enter its score again.
- **Confirmation of player scores**: select how the app processes scores from players:
  - **Immediate**: the app applies the score immediately.
  - **Required**: the score stays pending until the opponent team does one of these actions: it accepts the score, it sends a correction, or it sends the score to the organizer.
- **Scores without a connection**: a score that cannot be sent stays on the device and the app sends it later, while a page of the app is open. The match and a banner show it until the server has it. If someone recorded another score in the meantime, nothing is overwritten: you see both and choose **Use my score** or **Keep the recorded score**. Corrections, confirmations, disputes, clearing and new rounds are not stored: they need a connection. A page must have loaded online first.
- **Match comments**: add a short note to a match (for example, "Moved to Court 2"). The public screen shows the note.
- **Announcement banner**: show a message to all players on the public screen and on their Player Hub event page.
- **Announcements**: post short Markdown messages during play from the tournament's **Announcements** tab (up to 1000 characters each; the app keeps the 20 newest, pinned ones are kept first). They show on each player's Player Hub event page and on the TV screen, newest first with the posting time, and update live. Pin a post to keep it on top, or delete it. With **Notify players** (on by default), players who turned notifications on get a push notification that opens their event page. The Hub card shows an *Announcement* badge, marked *New announcement* until the player opens the event page or marks it as seen.
- **Co-editing**: share a tournament with other registered users as co-editors. Co-editors can manage rounds and scores. Only the owner or an admin can delete the tournament or manage the collaborators.
- **Player list changes**: you can add players during the tournament (in Mexicano and Pozo, and in Group + Play-off during the group phase). In Mexicano and Pozo rounds, you can also remove a player if the player has no pending match. In the other cases, use [Withdraw](#withdrawing-a-participant).
- **Player contacts and email**: record the contact data and email of each player. If SMTP is configured, the app can send these emails: passphrase reminders, round schedules, organizer announcements, and final results.

### Withdrawing a participant

On the tournament page, in the **Players** tab, each row has a **Withdraw** button (Withdraw team for a team member). The confirm dialog shows what changes before you confirm. The app selects the rule from the format and the phase:

| Where | What happens | Undo |
|---|---|---|
| Group stage, fixed teams or singles | **The 50% rule.** If the entry played fewer than half of its group matches, all its group results are **annulled** and it leaves the group. If it played half or more, the played results stand and its remaining matches become **walkovers (W/O)** for the opponents. | Yes, during the group stage, while the group roster does not change |
| Group stage, rotating partners | The person is **left out of all following rounds**. Played matches stay. If the person has an unplayed match in the current round, that match is removed and its other three players sit out this round (they play first in the next round). | Yes, until the next round is generated |
| Any play-off bracket (Group + Play-off, Play-offs, Mexicano and Pozo play-offs) | **Forfeit.** The pending match becomes a walkover and the opponent advances. If the opponent is not known yet, the walkover is recorded as soon as it is known. In double elimination, the entry does not play in the losers bracket: that opponent also advances by walkover. The same applies to a 3rd-place match. | No |
| Mexicano or Pozo rounds | Use the existing remove button. | No |

Rules for all cases:

- Withdrawing a member of a team withdraws the **whole team**.
- The **walkover score** is entered winner first. The defaults are 6-0 (points) and 6-0 6-0 (sets). You can edit it; the app checks it against the match format (for example, a match tie-break must be won 10-8 or better).
- **Walkovers count in the standings but are never ELO-rated.** Annulled results are removed from the ELO history (the app recalculates the tournament and the club ratings).
- A withdrawal is blocked while one of the entry's scores waits for confirmation, is disputed, or waits for a format review. Settle that score first.
- Withdrawn entries stay in the standings (struck through, last, with a "Withdrawn" badge) and cannot be selected for the play-offs. Annulled entries disappear from the table and leave a note under the group.
- The withdrawn player's login code stays active. The app sends no push notification about the withdrawal. If a walkover decides the final, the usual champion notification is sent.
- If you clear or change the result of a match that fed a walkover, the app clears that walkover first and records it again once the new opponent is known. A match that was really played after it still blocks the clear.
- A walkover score is captured when you withdraw. If you change a stage's score mode later, walkovers that are created later still use the captured mode (unless the match has its own format).

### TV display

Each tournament has a public TV view at `/tv/<id>`, or at a custom alias, for example `/tv/summer-cup`. In Tournament settings → **TV screen**, you can set:

- The sections that the page shows (standings, bracket, match list).
- The refresh mode.
- The bracket rendering.
- The confirmation mode of player scores.

Until the start time, the TV page also shows the date and place of the tournament.

### Exporting results

When the tournament has a champion, you can export a self-contained HTML or PDF summary. The summary contains a bracket diagram and, optionally, all match results.

## For players

### Self-registration

If the organizer opened a registration lobby, open the link from the organizer and enter your name to register. The page shows the date and place, when the organizer set them. When all places are taken, you cannot register. You can still open and change your own entry.

**Playing with a partner:** when the organizer turned on partner sign-up, name your partner in the form or on your sign-up page. Your partner must confirm it on their own sign-up page. If your partner did not sign up yet, send them the sign-up link. You can change or remove your partner while the sign-up is open.

A shared link to a sign-up page, a tournament or a club shows a preview in chat apps: the name, date, place and club. An unlisted lobby and a private tournament tell search engines not to index the page.

**Did you play before but you do not have your code?** On the registration page, the "Played before?" section gives three ways to identify yourself:

1. Your passphrase or QR code.
2. A magic link that the app sends to your email.
3. If you have neither: a search by name in the past players of the same club or community.

A name match does not link automatically, because names are not unique and not secret. Instead, the search sends a claim to the organizer. The organizer approves the claim in the admin panel of the lobby. After approval, the app merges the participation (and its ELO and history) into your Player Hub profile.

### Paying for an event

If the organizer set a fee, the registration confirmation and your returning-player view show:

- The amount and the due date.
- The accepted methods, with copy buttons.
- Your personal transfer reference.

Pay the organizer directly. Then click **I've paid**. Your entry shows as reported until the organizer confirms it. Open payments also show in your Player Hub, with the amount and the due date, so you can pay after the event. You get a notification when the organizer confirms the payment.

### Public TV view

The TV view (`/tv/<tournament-id-or-alias>`) shows live standings, the bracket, and match results. You do not have to log in to see it. The page is good for a large screen. Players can also use it to log in: see [Self-scoring](#self-scoring).

### Self-scoring

Players can enter the scores of their own matches without an admin account:

1. On the public view, click **Login**. Enter your passphrase, or scan the QR code from the organizer.
2. After you log in, a "Record Score" form shows on your pending matches.
3. If score confirmation is **Required**, the opponent team examines the score. The team can accept it, send a correction, or send it to the organizer for a decision.

With no connection, the score stays on the phone and is sent later, while a page of the app is open (on iPhone, open the app again). If the other team or the organizer recorded a score first, the player sees both and nothing is overwritten.

The organizer can disable self-scoring at any time in Tournament settings → Scoring → Player scoring.

### Player Hub

Each player can use a personal **Player Hub** at `/player`. The Hub shows all the linked events of the player in one place.

- **Access**: log in with your profile passphrase. If configured, you can also use a magic link by email.
- **Dashboard**: see your active and finished tournaments and registrations, with a link to each event.
- **Career stats**: total wins, losses, and draws, points for and against, your best teammates, and your strongest rivals.
- **Participant lookup**: find a player that you played with or against. See your records as partners and as opponents, and your win rate in each case.
- **Linking events**: link an event with its passphrase from the registration, or use "Link existing" in the Player Hub. The app can link registrations with the same email automatically.
- **Deleting the profile**: see below.

#### Delete a profile

A player can delete their own Player Hub profile with **Profile → Delete my profile**. It cannot be undone. The app asks for the profile passphrase again (the code of one event is not enough) and sends a confirmation to a verified email.

- **Not possible** while the player is in a running event. The organizer must remove or withdraw the player first, or the event must end. An event without any activity for 60 days does not count.
- **Open sign-ups** are cancelled, and the organizers get an alert.
- **Unsettled payments** (reported, to refund, or paid for a sign-up that is cancelled) need a second confirmation.
- **What stays**: match results, standings, rating numbers, and the amount, status, method and dates of payments. In all events the player gets one new name, `Anon` and four characters.
- **What goes**: the name, email, contact, passphrase, sign-in links, sign-up answers, club memberships, participation claims, push subscriptions and "I can't play" notes.
- **Not reached**: text that other people wrote (announcements, comments, organizer notes, custom team names that do not contain the exact name), emails already sent and mail logs, exported files, server logs and backups.

An organizer account is separate from a player profile and stays.

---

## Reference

This section gives the detailed settings and formulas. You do not need this section to run a basic event. Use it to tune Mexicano, to understand seeding, to read the ELO calculation, or to write scripts for the API.

### Mexicano advanced settings

You can set all the settings below when you create the tournament. You can change them later in **Tournament settings → Courts and pairing** or with the `PATCH /{tid}/mex/settings` API. The default values are in parentheses.

#### Structural

| Setting | Default | Description |
| --- | --- | --- |
| `total_points_per_match` | `32` | The fixed total of points in each match. The two teams share this total (for example, 21-11 or 16-16). |
| `num_rounds` | `8` | The number of Mexicano rounds before the play-offs. Set `0` for **rolling mode**: the rounds continue until the organizer starts the play-offs. |

#### Grouping & court balance

**`skill_gap`** (default: `null` — disabled)

This setting sets the maximum difference in estimated score between two players on the same court.

- `null` — the app groups players with a **snake draft**, which mixes levels on each court. With 8 players, the courts are ranks 1, 4, 5, 8 and ranks 2, 3, 6, 7. The score difference has no effect.
- Example: `skill_gap = 10` — the engine tries to put two players on the same court only if the difference between their estimated scores is 10 points or less. If the top player has 75 points and a different player has 60 points, the engine tries to keep them on different courts. The limit is soft: when too few players fit inside the gap, the engine takes the next players in the ranking.

> Sometimes many players are near the top and some players are far behind. In this case, a `skill_gap` prevents matches between beginners and much stronger players in the later rounds.

**`balance_tolerance`** (default: `0.2`)

The cross-group optimizer moves players between courts to decrease repeated pairings. This setting limits the score imbalance that the optimizer can add to get new pairings.

The limit for the total court imbalance is `initial × (1 + balance_tolerance) + 2` points. The 2 extra points always apply.

- `0.2` — the imbalance can increase by 20% above the initial proposal, plus 2 points.
- `0.0` — the imbalance can increase by 2 points only (very conservative).
- `1.0` — the imbalance can increase by 100%, plus 2 points.

#### Scoring modifiers

**`win_bonus`** (default: `0`)

A fixed number of points that the app adds to the total of the winning team. The margin has no effect.

Example with `total_points_per_match = 32` and `win_bonus = 3`:

| Result | Winner credited | Loser credited |
| --- | --- | --- |
| 20-12 | 20 + 3 = **23** | 12 |
| 17-15 | 17 + 3 = **20** | 15 |

> A win bonus gives more value to a close win than the point difference alone. Thus the win is important, not only the points.

**`strength_weight`** (default: `0.0`, range `0.0–1.0`)

This setting increases the points for a match against stronger opponents. The multiplier is `1.0 + strength_weight × relative_strength × outcome_factor` (see the factors below). The relative strength is `(opponent average − your team average) / best average in the event`, where each average is in points per match. It is 0 when the opponents are not stronger.

- `0.0` — disabled. The app uses the points without change.
- `0.5` — if the gap between your opponents and your team is half of the best average in the event, a win multiplies your points by 1.25.
- `1.0` — maximum effect. The same win multiplies your points by 1.5. The multiplier is never more than 2.

> Use this setting in open-level events to give more value to unexpected wins. Without it, players who play weaker opponents can get an advantage.

**`strength_min_matches`** (default: `4`, range `0+`)

The app applies the strength multiplier only when each player in the match played this number of matches or more. Skipped matches do not count.

- `0` — always enabled, from round 1.
- `4` — the multiplier starts when the ratings are more stable.

> This setting prevents large changes in the early rounds, especially when players join late or sit out.

**`strength_win_factor` / `strength_draw_factor` / `strength_loss_factor`** (defaults: `1.0` / `0.75` / `0.5`, range `0.0-1.0`)

These factors set the part of the strength effect that the app applies for each result:

- Win: `strength_win_factor`
- Draw: `strength_draw_factor`
- Loss: `strength_loss_factor`

Applied multiplier:

`1.0 + strength_weight × relative_strength × outcome_factor`

Example with `strength_weight = 0.6` and `relative_strength = 0.5`:

| Outcome | Outcome factor | Multiplier |
| --- | --- | --- |
| Win | `1.0` | `1 + 0.6 × 0.5 × 1.0 = 1.30` |
| Draw | `0.75` | `1 + 0.6 × 0.5 × 0.75 = 1.225` |
| Loss | `0.5` | `1 + 0.6 × 0.5 × 0.5 = 1.15` |

> A usual setup is `1.0 / 0.75 / 0.5`: the full effect on wins, a medium effect on draws, and a smaller effect on losses.

**`loss_discount`** (default: `1.0`, range `0.0–1.0`)

A multiplier for the points of the losing team. The app never decreases the points of the winning team.

- `1.0` — no change. The losing team gets all its points.
- `0.5` — the leaderboard counts only 50% of the points of the losing team.
- `0.0` — the losing team gets 0 points, for all scores.

Example with `total_points_per_match = 32`, `loss_discount = 0.5`:

| Result | Winner credited | Loser credited |
| --- | --- | --- |
| 20-12 | 20 | round(12 × 0.5) = **6** |
| 17-15 | 17 | round(15 × 0.5) = **8** |

> If you use `win_bonus` together with `loss_discount < 1.0`, the difference between winners and losers increases. The leaderboard then rewards wins much more than points.

#### Repeat-avoidance weights

The engine records the partner history and the opponent history. When it proposes the next round, it gives a penalty to repeated pairings.

**`teammate_repeat_weight`** (default: `2.0`)  
**`opponent_repeat_weight`** (default: `1.0`)

These settings set the penalty for a repeated **partnership** or a repeated **opponent matchup**. With higher values, the engine tries harder to prevent these repeats. With the defaults 2.0 / 1.0, the penalty for the same partner is two times the penalty for the same opponent.

**`repeat_decay`** (default: `0.5`)

This setting makes old repeats count less than recent repeats. A repeat from K rounds before has the weight `1 / (1 + decay × K)`.

- `0.0` — no fading. All past repeats have the same penalty, at all ages.
- `0.5` — a repeat from 1 round before has the weight 0.67, and a repeat from 4 rounds before has 0.33.
- A higher value fades old repeats faster.

> With many players (12 or more), repeats are less important, so you can decrease these weights. With 8 players and many rounds, these weights are very important. Without them, the same players often play on the same court.

**`partner_balance_weight`** (default: `0.0`)

An extra penalty for two partners of very different strength in one team. An example is the tournament leader as the partner of the last-place player.

- `0.0` — disabled. The engine uses only the balance between the teams and the repeat history.
- `0.5` — in the pairing quality score, the partner balance in each team has 50% of the weight of the balance between the teams.
- `2.0` — a strong preference for partners of similar strength.

> This setting has no effect in team mode, because the partners are fixed. In individual mode, it adds to `skill_gap`. `skill_gap` is a soft limit on court assignment: when too few players fit, the engine goes over it. `partner_balance_weight` is a soft preference for partners of equal strength on a court.

### Dynamic League

A **Dynamic League** runs over weeks, not over one evening. (In the code and the API it is a variant of Mexicano: "Mexicano League".) Each round is a match day with a time window. The players arrange their matches themselves and play full matches in sets. The pairings change every round from the league standings. A league works for padel and tennis, in singles (1v1) and doubles (2v2, individual players or fixed teams). To create one, select the **Dynamic League** format in the create form (`"league": true` in `POST /api/tournaments/mexicano`). A league has no courts and no points target. You must close the last round before you end the league rounds.

#### Rounds: draft, publish, close

1. **Draft.** The organizer drafts the next round, optionally with a window (start and deadline). The app proposes pairings. You can choose another proposal. Players, the TV and the Player Hub do not see a draft. You cannot enter scores in a draft.
2. **Publish.** The round becomes visible. The players of each match get a "match ready" alert (push, email or both; see [Email notifications](#email-notifications-disabled-by-default)). You can change the window of a draft or a published round.
3. **Close.** When the window ends, the organizer closes the round. Each unplayed match needs one decision:
   - **Postpone**: the match stays open. Its score can be entered later (by the organizer or its players), also after the next rounds. It does not block the next round, and it counts in the repeat history.
   - **Walkover**: the chosen team wins 6-0 6-0. The side that did not play gets a loss. By default the walkover does not change the winner's record or average (see `walkover_win_counts`). A walkover does not count in ELO or in the strength estimate for pairings.
   - **Annul**: the match is deleted. It counts nowhere.

   You can also postpone an unplayed match while its round is open. You must close round N before you draft round N+1.

**Automatic leave-out.** The pool of a round is the active players who are not flagged as unavailable. When the pool does not fill whole matches (for example 9 players in 2v2), the app leaves out the extra players: first the players with the most matches played, then the lowest-ranked. The workspace shows the left-out players of each round. Nothing else is recorded; a left-out player has one match fewer, and the per-match averages compensate.

**Pairing.** In singles (1v1) and with fixed pairs, each round is paired as a whole (Swiss system). By default, new opponents come first. The rules apply in this order:

1. Two sides that have already been paired do not meet again while the round can be paired without rematches. Postponed matches and walkovers count as a meeting. Annulled matches do not.
2. If a rematch cannot be avoided (for example in round 8 with 8 players), the app selects the sides with the fewest meetings, then the meeting that is the longest ago. The same match in two consecutive rounds is the last resort.
3. The app prevents violations of `skill_gap`, if it is set.
4. The opponents are as near as possible in strength. The strength estimate of a player is (league points + `pairing_game_diff_weight` × game difference) ÷ matches played, without walkovers. A player with no played match uses ELO.

The app also looks ahead: it prevents a pairing that would force a rematch in a later round. Thus 8 players can play 7 rounds without a rematch. Absences can still force one. All proposals and the regenerated rounds obey these rules, so there can be fewer proposals when few pairings are left. Opponents are a little further apart in the standings than with rematches.

**New opponents or similar level.** In singles and with fixed pairs, the organizer sets the balance with a slider (`pairing_closeness`, 0 to 100). It is in the create form and in **Tournament settings → Pairing**. A change applies from the next draft or regenerated round.

- `0` (the default): the rules above. A rematch occurs only when it cannot be avoided.
- Between `0` and `100`: a rematch has a price. The app selects the pairing with the lowest total of `c × strength difference ÷ win points + (1 − c) × rematch price`, with `c` = `pairing_closeness` ÷ 100. The rematch price is the sum of `1 ÷ rounds since the meeting` for all earlier meetings. Thus a rematch of the last round is expensive, and an old one is cheap. At `50`, a rematch of the last round must make the strength difference smaller by one win per match.
- `100`: only the strength counts. The same match can occur in consecutive rounds.

Above `0`, `skill_gap` applies before the balance, and the app does not look ahead. In simulated leagues of 12 players and 8 rounds (48 matches), the mean number of rematches was 0 at `0`, 2 at `25`, 5 at `50`, 8 at `75` and 14 at `100`.

In 2v2 with individual players, the app uses the Mexicano grouping and its repeat weights. The same two pairs do not play against each other again while the round can avoid it.

**"I can't play".** In the Player Hub, a player can flag "I can't play" for the current round or the next round, with an optional note. The call uses the player's tournament token, never an organizer token. A flag is not possible after the player has a score in that round. When a player sets a flag, the owner and the co-editors with an email address get an email, and a push alert if they turned alerts on. The workspace shows the flags, and each match with a flagged player gets a "A player can't play" mark. A flag for the next round is applied when that round is drafted: the player is not in the pool. Organizers can set or clear flags for a player too.

**Regenerate.** The organizer can pair the latest draft or published round again:
- **Full**: pair all available players again. This is possible only when no match of the round has a score, a pending score or a postponement.
- **Affected**: pair again only the players of unlocked matches that contain a flagged player (without the flagged players), plus optional extra players. All other matches stay. The leave-out rule applies to this group.

In a published round, the players of the new matches get a "match ready" alert.

#### Standings

| Result | League points (default) |
| --- | --- |
| Win | 3 |
| Loss in the deciding set | 1 |
| Other loss | 0 |

The points are configurable. The ranking order is:

1. Players below the minimum participation rank below all others (if it is enabled).
2. League points **per match**. When all players have the same number of matches, the totals are used instead of the averages (also in step 4).
3. The matches between the level players (see [Group and league tie-breaks](#group-and-league-tie-breaks)). A walkover counts here only when `walkover_win_counts` is on.
4. Set difference per match, then game difference per match.
5. Buchholz (the sum of the opponents' league points), then the pairing estimate.

A league that had already ended its rounds before step 3 existed keeps its old order (without step 3).

Per-match averages make the ranking fair when players miss rounds or are left out. **Minimum participation** (`min_participation_pct`, default 0 = off): a player with fewer matches than this percentage of the matches of the busiest player ranks below the players who qualify.

The standings are always derived again from the matches. A corrected, cleared or late score therefore changes the standings correctly.

#### ELO

League matches are full matches in sets, so they get the full ELO weight (no points-length factor). Walkovers are never rated. A postponed match is rated when its score is entered. It goes into the rating chain at that time, not at the time of its round.

#### League settings

| Setting | Default | Description |
| --- | --- | --- |
| `win_points` | `3` | League points for a win. |
| `third_set_loss_points` | `1` | League points for a loss in the deciding set. Not used in best of 1. |
| `loss_points` | `0` | League points for any other loss. |
| `best_of` | `3` | Sets per match: 1 or 3. |
| `games_per_set` | `6` | Games to win a set (7-5 and 7-6 are valid at 6). |
| `decider` | `full_set` | The deciding set: `full_set` or `match_tiebreak` (to 10). |
| `min_participation_pct` | `0` | See above. `0` disables it. |
| `walkover_win_counts` | `false` | `false`: a walkover does not change the winner's points, record or average, but it counts for the minimum participation. `true`: it is a normal 6-0 6-0 win in the standings. You can change it at any time in **Tournament settings → Scoring**. |
| `pairing_closeness` | `0` | Singles and fixed pairs only: `0` = new opponents first, `100` = nearest strength only. See **Pairing**. You can change it at any time in **Tournament settings → Pairing**. |
| `pairing_game_diff_weight` | `0.1` | Weight of the game difference per match in the strength estimate used for pairings. |

`num_rounds` sets the number of rounds (`0` = open-ended). The pairing settings of [Mexicano advanced settings](#mexicano-advanced-settings) apply to leagues with individual 2v2 players. In singles and with fixed pairs, only `skill_gap` and `pairing_closeness` change the pairings; `balance_tolerance`, the repeat weights, `repeat_decay` and `partner_balance_weight` do not. Courts, `total_points_per_match` and the sit-out rotation do not apply.

#### League endpoints

All paths are under `/api/tournaments`. "Editor" means the owner or a co-editor (organizer JWT).

| Method | Path | Who | Purpose |
| --- | --- | --- | --- |
| `POST` | `/mexicano` with `league: true`, `league_config` | Organizer | Create a league. |
| `POST` | `/{tid}/mex/rounds/draft` | Editor | Draft the next round (`option_id`, `window_start`, `deadline`, unix seconds). Returns the matches and `left_out_ids`. |
| `PATCH` | `/{tid}/mex/rounds/{n}/window` | Editor | Set or clear the window of a draft or published round. |
| `POST` | `/{tid}/mex/rounds/{n}/publish` | Editor | Publish a draft round. |
| `POST` | `/{tid}/mex/rounds/{n}/close` | Editor | Close a published round. `resolutions`: `{match_id: {action: postpone \| walkover \| annul, winner_team}}`. |
| `POST` | `/{tid}/mex/matches/{mid}/postpone` | Editor | Postpone an unplayed match of an open round (`postponed: false` undoes it). |
| `POST` | `/{tid}/mex/rounds/{n}/regenerate` | Editor | Pair the latest round again (`scope: full \| affected`, `extra_ids`). |
| `PATCH` | `/{tid}/mex/league-settings` | Editor | Change `walkover_win_counts` or `pairing_closeness` (a field that you leave out keeps its value). The standings are rebuilt. |
| `POST` | `/{tid}/mex/rounds/{n}/flags` | Editor | Set or clear a player's "can't play" flag (`player_id`, `available`, `note`). |
| `POST` | `/{tid}/mex/rounds/{n}/unavailable` | Player token | The player flags themselves (`available`, `note`). An organizer JWT gets 403. Rate-limited. |
| `GET` | `/{tid}/mex/rounds/my-availability` | Player token | The player's flags for the current and the next round. |
| `POST` | `/{tid}/mex/record-tennis` | Editor or player | Record a set score (`sets`). Players use it with their tournament token. |
| `GET` | `/{tid}/mex/status` | Anyone | Status with `mode: "league"`, `league_config`, `round_info`, `current_round_info`, the standings. Editors also get `league_flags` and `affected_match_ids`. |

**Find your setup.** The button above the league settings shows one card for each setting: the pairing balance (singles and fixed pairs), the skill gap limit and the teammate repeat weight (rotating partners), and the minimum participation. The settings of a running league have the button too, without the minimum participation. For the pairing balance, an example shows made-up leagues of 6 to 32 players and 2 to 16 rounds: the average number of rematches, the average level difference between opponents, and the season of one player. It uses the real pairing engine (`POST /api/explain/league`, organizer login). The app simulates 5 leagues with fixed seeds, or 3 when players × rounds is more than 200. The example never changes the form. The minimum participation has a small example table (`POST /api/explain/league/participation`).


### Pozo

A **Pozo** is one evening of short matches on a ladder of courts. The first court in the list is the top court (position 1). To create one, select **Pozo (ladder)** in the create form (`POST /api/tournaments/pozo`). A Pozo needs at least 2 courts, and 8 players or 4 fixed teams. Tennis can also be singles (1 v 1): then 4 players are enough.

#### Rules

- Round 1 puts the entries on the courts at random. **First round → By rating** puts the strongest on the top court instead. A strength that you type counts first, then the rating of a linked player, then 1000. With individual entry, 1st and 4th then play 2nd and 3rd on each court. A fixed team counts with the strength of its members.
- With individual entry, you can set **Starting pairs** for some or all players. They are partners in round 1, and the draw finds a partner for everyone else. Later rounds treat them as any other pair.
- With starting pairs or a start by rating, round 1 shows the starting number of each team: numbers 1 and 2 play on the top court.
- After each round the winners move one court up and the losers one court down. Winners on the top court and losers on the bottom court stay.
- With individual entry, partners change on a schedule: the two teams that meet on a court exchange players. Fixed teams and 1 v 1 never change.
- When not all entries fit, only entries due on the bottom court rest, and they come back there.
- A late player joins the players who rest. A player who leaves can cause a resting player to take the place, or the bottom court to close.
- The next round needs every score. **Undo** removes a round that has no score. The same data gives the same draw, thus undo cannot draw different courts.
- A corrected winner does not move the players of a later round. While the latest round has no score, the app offers to draw it again.
- A walkover (W/O) moves the winners up and is never rated.

#### Settings

| Setting | Values | While the event runs |
| --- | --- | --- |
| Entry | Individual or fixed teams; in tennis also singles | No |
| First round | Random or by rating | No |
| Starting pairs | Pairs of players; individual entry only | No |
| Rounds | 1 to 100, or rolling | Yes, not below the current round |
| New partners every … rounds | 0 to 100 (0 = never); individual entry only | Yes, from the next draw |
| Score in | Games or points | Yes, in Settings, **Scoring**; also for the scores already entered (ratings are calculated again) |
| Minutes per match | 1 to 180, or empty for no timer | Yes, in the timer panel |
| Total time | 15 to 600 minutes, or empty | Yes |
| Courts | Ordered list, top court first | Yes, from the next draw |

The app never ends an event by itself. When the rounds or the total time are used up, **End rounds** becomes the main action.

#### Scoring and places

A match has one score, two whole numbers from 0 to 99. It cannot end level: play a golden point. Players can enter and confirm scores as in the other formats.

The place is the court that the last result leads to. On the same court, the entry that comes from the higher court is first. With changing partners, the two partners share a place. Entries that rest come after the courts, and entries that left have no place. There is no points total.

#### Rating

A ladder match counts by the points really played: $F = 0.6 \cdot \min(1,\ \text{points} / 32)$, and one game counts as 6 points. The usual change of at least 1 ELO does not apply to these matches: the smallest change is $F$. Play-off matches use the normal score format weight.

#### Final and play-offs

**End rounds** offers only what fits the courts in play: a final (court 1), semi-finals (courts 1–2) or quarter-finals (courts 1–4), with an optional third-place match, or the finish without play-offs. The pairs of the last round stay together. External participants cannot join. The export lists the final places, the ladder table, each round and the play-offs.

#### Round timer

Only a Pozo has a round timer: one countdown for all courts. The organizer starts, pauses and resets it. A new round shows the full time, not started. It never closes a match or blocks a score. The total time starts with the first start of the timer (without a timer: with the draw of round 1).

The TV page and the organizer's timer panel have a sound switch: a tone at the start, one minute before the end and at zero. Browsers play no sound before a tap, thus tap the switch again after a reload. A locked phone stays silent.

#### Notifications

A new Pozo sends **Match ready** by push notification only, because an email for each short round is too much. The organizer can change this in **Settings → Notifications**.

#### Pozo endpoints

All paths are under `/api/tournaments`. "Editor" means the owner or a co-editor (organizer JWT). With a hidden schedule, other callers get no matches that are still to play.

| Method | Path | Who | Purpose |
| --- | --- | --- | --- |
| `POST` | `/pozo` | Organizer | Create a Pozo. No round is drawn. |
| `GET` | `/{tid}/pozo/status`, `/{tid}/pozo/matches` | Anyone | Settings, courts, movement, table; ladder matches with `position`. |
| `POST` | `/{tid}/pozo/next-round`, `/undo-round`, `/redraw-round` | Editor | Draw, remove or redraw a round (`expected_round`; 409 when it changed). |
| `POST` | `/{tid}/pozo/record` | Editor or player | Record a ladder score (`score1`, `score2`). |
| `POST` | `/{tid}/pozo/matches/{mid}/walkover` | Editor | Give the match to team `winner` (1 or 2). |
| `PATCH` | `/{tid}/pozo/settings`, `/{tid}/pozo/courts` | Editor | Change settings or courts. |
| `POST` | `/{tid}/pozo/end`, `/undo-end`, `/finish` | Editor | End the rounds, take that back, or finish without play-offs. |
| `POST` | `/{tid}/pozo/playoff-preview`, `/start-playoffs` | Editor | Preview and start the play-offs. `GET`/`PUT /{tid}/pozo/playoff-seeding` edits the seeding. |
| `GET` | `/{tid}/pozo/playoffs`, `/playoffs-schema` | Anyone | Play-off matches and bracket image. |
| `POST` | `/{tid}/pozo/record-playoff`, `/record-playoff-tennis` | Editor or player | Play-off score in points or sets. |
| `GET` | `/{tid}/round-timer` | Anyone | The countdown, as seconds left. |
| `POST` | `/{tid}/round-timer` | Editor | `action`: `start`, `pause`, `reset` or `off`; `minutes` (1–180). |

### Group and league tie-breaks

A group table ranks by wins, then by fewer losses. A Dynamic League table ranks by league points. Players who are level are then ordered by the matches between them:

1. Only matches in which the level players were opponents count. With three or more level players, this is a small table of these matches.
2. The order is: share of matches won (a draw counts as half), set difference per match, then game or point difference per match.
3. If two of the level players have not played each other, or the matches between them do not decide, the overall set difference, game or point difference and games or points won decide (in a league: see the list above).
4. Each time a step separates some players, the app starts again at step 1 for each group that is still level.
5. If everything is equal, the order in which the players entered the tournament decides.

Withdrawn entries rank last. A regular (session) Mexicano does not use this rule. Events whose group stage was already over before this rule existed keep their old order.

The list across groups (play-off selection, results email, history) merges the group tables: the best remaining group leader comes next, by wins, set difference, point difference and points. Thus the second of a group never comes before its winner.

### Starting seeding (new tournaments)

The create form has a **Seeding** choice. It sets the starting strength of each player. The starting strength is on the ELO scale.

- **By rating** (the default): each player linked to a profile gets their club rating (in a club event), else their community rating. The form fills in these values, and you can change any value.
- **Manual**: only the strengths that you enter count.
- **No seeding**: the app ignores ratings and strengths.

A player without a value starts at 1000. A fixed team of two gets `0.4 × stronger + 0.6 × weaker`, because the weaker partner limits a pair more than the stronger one lifts it. The starting strengths divide players into balanced Group + Play-off groups (snake draft) and set the order of a Direct Play-off bracket. In Mexicano they set the groups and partners of round 1 only. For that round, the app changes each value into the points the player can expect in one match against the average player (`total_points_per_match × ELO expected score`). Thus `skill_gap` and the pairing balance use match points, as in later rounds. From round 2, only the points of the event count.

### Seeding logic (play-offs)

- **Group + Play-off seeding** uses the finishing position in each group first: a 1st place gets a higher seed than a 2nd place. Then it uses performance tie-breakers.
- If more than one group goes into the bracket, the first-round pairings try to prevent matches between players of the same group.
- **Mexicano seeding** uses the leaderboard at the time when the play-offs start.
  - If players played different numbers of matches (for example, because of sit-outs), the ranking uses **average points per match** first. Then it uses total points and Buchholz.
  - If all players played the same number of matches, the ranking uses **total points** first. Then it uses average points and Buchholz.
- In Mexicano **individual mode**, the app puts the selected players into teams of adjacent seeds (#1+#2, #3+#4, …). Then it puts the teams into the bracket in the order of their combined seed strength.
- Organizers can replace the automatic selection: they can select the play-off participants manually. They can also add external participants with a seed score.
- **Starting the play-offs works the same for Group + Play-off, Mexicano and Dynamic League.** Step 1: select the participants and the bracket type (single elimination, double elimination, Mirror or Gold / Silver split). Step 2: examine the seeding.
- **External participants after Mexicano or a Dynamic League:** the app compares the score with points. The participant goes above the first player with fewer points. If players played different numbers of matches, it uses their projected points.
- **External participants after a group stage:** the app compares the score with group wins. The participant gets the seed above the first entry with fewer wins. If the wins are equal, the entry from the group goes first. A score of 0 gives the last seed.
  - API clients must send `external_placement: "score"` for this rule. Without it, external participants get the last seeds.
- **Manual seeding:** before the start, the dialog shows the recommended order and the organizer can change it. The app uses the manual order as it is. After a group stage, it does not keep players of the same group apart, it only marks these matches.
- **After the start**, the organizer can use **Edit seeding** until the first play-off result. This includes a direct play-off. The app then makes the bracket again with new matches, assigns the courts again, and (except in a direct play-off) notifies the players whose match changed. A withdrawal during the play-offs also locks the seeding.

### ELO rating system

An ELO rating measures the relative skill of each player across tournaments. The rating changes after each completed match. The **Player Hub** shows it in the career stats.

**Calculator.** "About ELO ratings" in the Player Hub and the ELO section of `/admin/info` show what one score would do to a rating. It calls `POST /api/explain/elo`, which needs no login and reads no data: it rates the numbers in the request with the formula below. The partner and the opponents count as established players. A third set that reaches 10 is a match tie-break. The calculator does not use a personal K value, and it does not use the Mexicano points-length factor. The limit is 240 requests per minute for each client address.


#### Core formula

The engine uses a **margin-aware** version of classic ELO. The actual result is not only a win or a loss. It combines a binary value with a continuous score ratio:

$$S = \alpha \cdot W + (1 - \alpha) \cdot R$$

| Symbol | Meaning |
| --- | --- |
| $W$ | Binary result: 1 (win), 0.5 (draw), 0 (loss) |
| $R$ | Continuous ratio: $0.5 + (a - b) \;/\; (2 \cdot (a + b))$ |
| $\alpha$ | Blend weight (default **0.5**). A higher value gives more weight to the result. A lower value gives more weight to the margin. |

The expected score uses the standard ELO formula:

$$E = \frac{1}{1 + 10^{(R_{opp} - R_{player}) \;/\; 400}}$$

New players start at **1000**.

#### K-factor tiers

The K-factor sets how fast a rating changes. The ratings of new players change faster. The ratings of experienced players are more stable.

| Matches played | K |
| --- | --- |
| ≤ 20 | 40 |
| ≤ 40 | 20 |
| > 40 | 10 |

#### Score format weight

Real set and game scores are stronger signals than points rounds. The app multiplies each rating change by a weight $F$ from the score format:

| Score format | $F$ |
| --- | --- |
| Two or more sets (a match tie-break counts as a set) | 1.0 |
| One set | 0.8 |
| Points (every tournament type) | 0.6 |

The app never reads a points score as a set score. In a **Mexicano** round scored in points, $F$ is also multiplied by $\min(1,\ \text{points target} / 32)$. The points target is the configured target of the match, not the points played. A Mexicano match scored in sets (for example a play-off) has no length factor. A [Pozo](#pozo) ladder match is weighted by the points played instead. The club rating chain uses the same weight.

For a match with two or more sets, the margin mixes the sets and the games in equal parts: $\text{margin} = 0.5 \cdot \text{set share} + 0.5 \cdot \text{game share}$, where each share is $(a - b) / (a + b)$, and $R = 0.5 + \text{margin} / 2$. A match tie-break counts as one game. One-set and points matches use the plain ratio $R$ above. At equal ratings, a first match with $K = 40$ moves the rating by these shares of $K$ (weight included): 6-0 6-0 about 0.50, 6-4 6-3 about 0.41, 7-6 7-6 about 0.39, one set 6-4 about 0.24, a Mexicano round 13-11 with a 24-point target about 0.12.

#### 1v1 update

$$R'_{player} = R_{player} + F \cdot K \cdot (S - E)$$

#### 2v2 update (partner-adjusted)

In doubles, the expected score uses the average rating of each team:

$$E = E\!\left(\frac{R_{player} + R_{partner}}{2},\; \frac{R_{opp1} + R_{opp2}}{2}\right)$$

A **partner-strength adjustment** corrects for partners with different ratings:

$$\text{adj} = \text{clamp}\!\left(1.0 - 0.50 \cdot \frac{R_{partner} - R_{player}}{400},\;\; 0.5,\;\; 1.5\right)$$

- Weaker partner: adj > 1. Wins give more points, and losses cost fewer points.
- Stronger partner: adj < 1.

$$\Delta = F \cdot K \cdot \text{adj} \cdot (S - E)$$

#### Reliability dampening

When a player has 20 or more matches and an opponent has fewer, the player's change is multiplied by the opponent's reliability. Reliability goes from 0.3 at 0 matches to 1.0 at 20 matches. In doubles the lower of the two opponents is used. Players with fewer than 20 matches always get the full change.

#### Minimum delta clamping

Except in a Pozo ladder match (see [Pozo](#pozo)), a winner always gets at least **+1** ELO. A loser always loses at least **−1** ELO. This rule applies for all margins and expected scores. Thus each result changes the rating.

#### Tennis matches

For tennis (scoring by sets), the app adds the games of all sets into one score pair and also counts the sets won. See the score format weight above. The match winner is always the side that won the match, also when it won fewer games.

#### Where the displayed numbers come from

The app calculates the match counts and the current ratings from the ELO log of each match. These numbers show in the admin **Players** tab, in the headers and chips of the Player Hub, and on all leaderboards. Thus the numbers are always the same in all places.

- **Community** scope uses one rating for each community. The app rates all the matches of the community's tournaments in the order they were played, also when two tournaments run at the same time (for example two leagues of one season). Each match starts from the rating after the player's previous match in the community, in any of its tournaments. A player's first match in a community starts from 1000. Communities never change each other's ratings. The Player Hub always shows one community (or one club) at a time.
- A new score is rated from the players' current ratings. A corrected score, a score older than a player's latest rated match, a changed Hub link, a merge, and a tournament that moves to another community or is deleted, make the app replay the whole community. **Recalculate all** replays every community.
- **Club** scope uses a separate rating for each club. The app replays all the matches of the club's tournaments in the order they were played. A player's first club match starts from their community rating at that time. After that, only matches in that club change the club rating. Club ratings never change the community ratings. To rebuild them, use **Recalculate club ELO** in the club's leaderboard card. It replays the club's community and then the club.
- A manual club ELO override, or the base ELO of a tier, becomes the current club rating of the player immediately. The next club match of the player starts from it, also when the player has not played in the club yet. The ELO history of the player shows it as a manual adjustment. It does not count as a match. It does not change the community ratings.

### Authentication & API

All actions that change tournaments need authentication. Examples are: create a tournament, record a score, and start the next round. Read-only endpoints are public. Examples are: view a tournament, and get the standings.

#### Safe retries of scores

The score endpoints (`.../gp/record-*`, `.../mex/record*`, `.../po/record*`) accept two optional fields:

- `submission_id` (8 to 64 characters): the same sender can send the request again. A score that is already recorded answers `{"ok": true, "replayed": true}` and changes nothing.
- `expected` (`activity_at`, `team1_ids`, `team2_ids`): the match as the sender saw it (`last_activity_at` and the team ids). If the match changed, the answer is `409` and nothing is written.

#### Default credentials

At the first start, the app creates a default admin user automatically:

- **Username**: `admin`
- **Password**: `admin`

**Warning: in production, change this password immediately.**

#### Logging in

**In the web UI**: when you try to do an action that needs authentication (for example, create a tournament), a login dialog opens automatically. Enter your credentials. The browser keeps the JWT token in localStorage.

You can also click the **Login** button in the top navigation bar at any time.

**With the API**: send the credentials with POST to `/api/auth/login`:

```bash
curl -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "admin"}'
```

Response:

```json
{
  "access_token": "eyJhbGciOi...",
  "token_type": "bearer",
  "username": "admin"
}
```

**Use the token**: for protected endpoints, put the token in the `Authorization` header:

```bash
curl -X POST http://localhost:8000/api/tournaments/group-playoff \
  -H "Authorization: Bearer eyJhbGciOi..." \
  -H "Content-Type: application/json" \
  -d '{ ... }'
```

By default, a token expires after **7 days**.

**Logging out**: click the **Logout** button in the top navigation bar. The app deletes your authentication token, and you are logged out.

#### Managing users

Admin users can create users, delete users, and change the passwords of other users:

```bash
# List all users
GET /api/auth/users

# Get current user info
GET /api/auth/me

# Create a new user
POST /api/auth/users
{
  "username": "referee",
  "password": "secure-password-123"
}

# Change a user's password
PATCH /api/auth/users/{username}/password
{
  "new_password": "new-secure-password"
}

# Delete a user (cannot delete yourself)
DELETE /api/auth/users/{username}
```

All user-management endpoints need authentication. Only admins can use them.

#### Password reset by email

If SMTP is configured, users can reset a forgotten password without help from an admin:

```bash
# Request reset link (always returns 204)
POST /api/auth/forgot-password
{
  "email": "user@example.com"
}

# Use token from email to set a new password
POST /api/auth/reset-password/{token}
{
  "new_password": "new-secure-password"
}
```

You can use a reset link only one time. The link expires automatically.

#### Security notes

- The app hashes passwords with **bcrypt** before it saves them.
- The app signs JWT tokens with **HS256**.
- The app reads the JWT secret from the `PADEL_JWT_SECRET` environment variable. If this variable is not set, the app generates a secret at the first start and saves it to `data/.jwt_secret`.
- The app saves user data in `data/padel.db` (the same SQLite database as the tournaments).
- Backups in `<data dir>/backups` (one a day, 7 kept) still hold a profile that a player deleted. If you restore a backup, the profile comes back: delete it again.
- For production:
  - Set a strong `PADEL_JWT_SECRET` in the environment.
  - `AMISTOSO_CREATE_RATE_LIMIT` (default: `20`) caps tournament and lobby creation per client IP per minute.
  - `AMISTOSO_TIMEZONE` (default: `UTC`) is the time zone for an event time that an API caller sends without one, for example `Europe/Madrid`. The app itself sends the zone of the organizer's browser.
  - Change the default admin password immediately.
  - Use HTTPS through a reverse proxy (for example, nginx or Caddy).
  - Examine `ACCESS_TOKEN_EXPIRE_MINUTES` in `backend/auth/security.py`.
  - Use **one app worker or process** for each instance. The state is local to the process.
  - To tune how SQLite handles lock contention, use these variables:
    - `PADEL_SQLITE_TIMEOUT_SECS` (default: `15`)
    - `PADEL_SQLITE_BUSY_TIMEOUT_MS` (default: `15000`)
    - `PADEL_SQLITE_SYNCHRONOUS` (`NORMAL` by default)

#### Event date, calendar and repeat endpoints

Create, update and convert requests take `starts_at`, `ends_at`, `timezone` and `location`. A time without an offset is local time in `timezone`. Responses give UTC times that end in `Z`, plus `timezone`. In a `PATCH`, a field that you leave out keeps its value and `null` clears it. Lobbies also take `max_players`.

| Method | Path | Who | Purpose |
| --- | --- | --- | --- |
| `PATCH` | `/api/tournaments/{tid}/event-details` | Editor | Set the date and place of a tournament. |
| `GET` | `/api/registrations/{rid}/calendar.ics` | Anyone with the link | The calendar file of a dated lobby. |
| `GET` | `/api/tournaments/{tid}/calendar.ics` | Anyone with the link | The calendar file of a dated tournament. |
| `POST` | `/api/registrations/{rid}/repeat` | Editor | Make a new lobby with the same settings (`name` and the date fields are optional). |
| `GET` | `/api/tournaments/{tid}/repeat-settings` | Editor | The create-form settings of a tournament, without players. |
| `POST` | `/api/tournaments/{tid}/copy-settings` | Editor of both | Copy TV, message and payment settings and co-editors from `source_id`. |

#### Partner endpoints

Player endpoints take the entry `token` of the player in the body, under `/api/registrations/{rid}`. A passphrase is not accepted.

| Method | Path | Who | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/registrations/{rid}/player-partner/status` | Player | The own partner choice and the requests. |
| `PUT` | `/api/registrations/{rid}/player-partner` | Player | Name a partner (`partner_name`). |
| `POST` | `/api/registrations/{rid}/player-partner/answer` | Player | Confirm or decline a request (`player_id`, `accept`). |
| `POST` | `/api/registrations/{rid}/player-partner/remove` | Player | Remove the own partner. |
| `PUT` | `/api/registrations/{rid}/registrant/{player_id}/partner` | Editor | Pair two players (`partner_id`, or `null` to end the pair). |

#### Payment endpoints

Organizer endpoints need a JWT of a lobby editor or of the tournament owner. They are available under `/api/registrations/{rid}` and under `/api/tournaments/{tid}`:

- `GET`/`PATCH .../payment-settings` — fee, currency, due date, instructions, methods, and visibility.
- `GET .../payments` — the rows with their status, and a summary.
- `PATCH .../payments/{player_id}` — set the status, method, amount override, or note.
- `POST .../payments/remind-unpaid` — send a reminder to each player with the status unpaid (email, and push to players with notifications on).

Player endpoints:

- `POST /api/registrations/{rid}/player-payment-report` — needs the lobby passphrase or token. It changes the status from unpaid to reported.
- `GET`/`POST /api/player-profile/payments[/{key}/report]` — needs the JWT of the Player Hub profile.

Public and TV payloads never contain the payment data of a player.

---

## Deployment & operations

### Email notifications (disabled by default)

Email notifications are **disabled by default**. They work when the Resend API, SMTP, or both are configured.

- In `.env.example` and in the two Docker Compose files, the email values are `None` placeholders.
- `backend/config.py` treats `None`, `null`, and empty values as not set. Thus email stays disabled.

#### What players get, and how

Each notification type of a tournament has its own method (**Settings → Notifications**):

- **Notification and email**: both, for players who have them.
- **Notification first**: a notification to players who turned notifications on, an email to the rest.
- **Notification only** or **Email only**.
- **Do not send** (automatic notifications only).

| Type | Sent | Default |
| --- | --- | --- |
| Match ready, score to review, score disputed | Automatically | Notification and email |
| Score confirmed, tournament finished, payment confirmed | Automatically | Notification only |
| Announcements | When you post one with **Notify players** on | Notification only |
| Event reminder | Automatically, the day before the start | Notification and email |
| Tournament started, next round, final results, message to players, payment reminder | When you press **Send** | Notification and email |
| Login codes | When you press **Send** | Always email |

If email is not configured on the server, automatic notifications that are not off go by push.

A player turns notifications on once per device in the Player Hub (Profile, or any event page). The switch covers all their events, also future ones. A notification opens the event in the Player Hub; players without a Hub account turn it on for one tournament on its TV page, and it opens that page.

#### Alerts for organizers

The owner and the co-editors of an event can get push alerts. Turn them on for each device in the account menu, **Alerts**. Each account chooses the types of alert, for all its devices.

| Alert | When |
| --- | --- |
| Disputed score | A player corrects a score or escalates it |
| New sign-up, cancelled sign-up | A player signs up for a lobby or cancels |
| Reported payment | A player reports that they paid |
| Cannot play | A Dynamic League player cannot play a round |

The first sign-up, cancellation or payment of an event is sent at once. Those that follow in the next 10 minutes come in one summary. Alerts contain no email, amount or note.

#### Email transports

The app has two email transports. It tries them in this order:

1. **Resend HTTP API**, when `AMISTOSO_RESEND_API_KEY` is set. It uses HTTPS (port 443), so it also works on hosts that block SMTP ports. Bulk sends (registration announcements, payment reminders) use Resend's batch API, up to 100 emails per request.
2. **SMTP**, when `AMISTOSO_SMTP_HOST` is set. With Resend configured, SMTP is the automatic backup. Without it, SMTP is the only transport.

Recommended setup, [Resend](https://resend.com) with Gmail as the backup:

```bash
AMISTOSO_RESEND_API_KEY=re_your_resend_api_key
AMISTOSO_RESEND_FROM_EMAIL=noreply@your-domain.com
AMISTOSO_SMTP_HOST=smtp.gmail.com
AMISTOSO_SMTP_PORT=587
AMISTOSO_SMTP_USE_TLS=true
AMISTOSO_SMTP_USER=you@gmail.com
AMISTOSO_SMTP_PASS=your_google_app_password
AMISTOSO_FROM_EMAIL=you@gmail.com
AMISTOSO_SITE_URL=https://your-domain.com
```

Resend setup:

1. In Resend, add your domain (Domains → Add domain).
2. Add the DKIM, MX and SPF records that Resend shows to your DNS. On Cloudflare, set each record to **DNS only**, not proxied.
3. Wait until Resend shows the domain as verified. Resend rejects a `From` address on a domain that is not verified.
4. Create an API key with **Sending access**, and use it as `AMISTOSO_RESEND_API_KEY`.

Failover:

| Resend error | What the app does |
| --- | --- |
| Daily or monthly quota exceeded (`429`), email above quota (`403`) | Sends through SMTP and skips Resend for `AMISTOSO_EMAIL_QUOTA_COOLDOWN_S` (default 3600 s) |
| Rate limit (`429`) | Sends that email through SMTP; Resend stays in use |
| Invalid `to` address (`400`/`422`) | No fallback: the backup would refuse it too |
| Other invalid request (`400`/`422`) | Sends that email through SMTP; Resend stays in use |
| Auth error, server error, network error, timeout | Sends through SMTP and skips Resend for `AMISTOSO_EMAIL_ERROR_COOLDOWN_S` (default 300 s) |

- After the cooldown the app tries Resend again by itself. The log shows which transport sent each email, and why one failed.
- In a bulk send, a Resend batch is all-or-nothing. When Resend rejects a batch as invalid (one bad address), the app resends it one email at a time through Resend, so only the bad email fails. When a batch fails for a quota or provider reason, the rest of the emails go through SMTP one at a time, two in parallel.
- If every transport fails, the email is not sent. The failure is in the log, and bulk sends count it as failed.
- `AMISTOSO_EMAIL_TIMEOUT_S` (default 20) limits each send attempt.

Notes:

- `AMISTOSO_RESEND_FROM_EMAIL` can be any address on the verified domain. It does not need a mailbox. When it is not set, `AMISTOSO_FROM_EMAIL` is used. Replies go to the organizer, because the app sets `Reply-To`.
- For the Gmail backup, use your Gmail address as `AMISTOSO_SMTP_USER` **and** `AMISTOSO_FROM_EMAIL`, and a **Google App Password** (it needs 2-step verification). Do not use your own domain as the Gmail `From`: the message would fail your domain's SPF/DMARC checks and go to spam. Gmail allows about 500 recipients per day (about 2000 with Google Workspace).
- SMTP only: Resend's SMTP relay also works (`smtp.resend.com`, user `resend`, the API key as password), but then there is no backup.
- Use port 587 (or 2587). Port 465 does not work, because the app only supports STARTTLS. `AMISTOSO_SMTP_USE_TLS` is on unless you set it to `false`.
- Some hosts block outbound SMTP ports (for example, Render free web services). There, only the Resend API works.

Docker Compose notes:

- `docker-compose.yml` uses `${VAR:-None}` defaults. Thus SMTP stays disabled until you set real values in your shell or in the `.env` file.
- `docker-compose.nas.yml` also has `"None"` placeholders, for the same reason.

### Running in a detached screen session

If you close the terminal, the server stops. To prevent this, run the server in a [GNU screen](https://www.gnu.org/software/screen/) session:

```bash
screen -dmS padel uv run python -m uvicorn backend.api:app --reload --port 8000
```

Useful screen commands:

| Action | Command |
| --- | --- |
| Attach to the session | `screen -r padel` |
| Detach (keep running) | **Ctrl+A** then **D** |
| Stop the server | `screen -XS padel quit` |
| List sessions | `screen -ls` |

### Production run notes (concurrency)

- Run one server process for each instance. **Do not** use more than one uvicorn worker for one data directory.
- The app keeps the state of active tournaments in process memory, and it saves the state to SQLite.
- This setup is usually sufficient for approximately 50 concurrent users if the polling intervals stay moderate.
- If the traffic increases, run more isolated instances (each with a different `PADEL_DATA_DIR`). Do not add workers to the same process.

### Running multiple independent instances in parallel

Each server process has its own state in memory. But by default, all processes use the same file `data/padel.db`. To run two or more fully isolated instances, give each instance a different data directory with the `PADEL_DATA_DIR` environment variable:

```bash
# Instance A — port 8000, data in data/instance_a/
PADEL_DATA_DIR=data/instance_a uv run python -m uvicorn backend.api:app --port 8000

# Instance B — port 8001, data in data/instance_b/
PADEL_DATA_DIR=data/instance_b uv run python -m uvicorn backend.api:app --port 8001
```

You can also run them as detached screen sessions:

```bash
screen -dmS padel_a bash -c 'PADEL_DATA_DIR=data/instance_a uv run python -m uvicorn backend.api:app --port 8000'
screen -dmS padel_b bash -c 'PADEL_DATA_DIR=data/instance_b uv run python -m uvicorn backend.api:app --port 8001'
```

Each instance saves and restores its own tournaments.

### Running a demo instance

Demo mode is a second, fully isolated instance. It gives temporary sandbox accounts to visitors. The procedure is:

1. On the core instance, the login dialog has the link "Open the demo sandbox". This link opens the admin page of `AMISTOSO_DEMO_URL` (`/admin` is added when the URL has no path), so the visitor goes directly to the "Start a sandbox" dialog. A note gives the name of the separate host, so the visitor knows that the demo does not change the core site. There is no automatic login. Thus a visitor can always log out and log in again on the demo instance.
2. On the demo instance, the visitor sees a short "Your demo sandbox" explanation and a "Start a N-day sandbox" button.
3. When the visitor clicks the button, the app creates a `demo-xxxxxx` account and opens the Admin home page. A banner shows the generated passphrase. This passphrase is the account password. The visitor can use it to log in from other devices.
4. Returning demo users and the instance admin use "Already have a demo login? Log in" to open the username and password form.
5. A device that created or logged in to a sandbox shows the username of the visitor in the dialog, and puts the cursor in the password field. If the sandbox expired, the dialog tells the visitor. The device keeps only the username, never the passphrase.

A sandbox can run one tournament at a time, and it has a limited set of admin functions. It has no lobbies, clubs, communities, custom addresses, or Player Hub profiles. The demo instance hides all Player Hub entry points (page selector, login links, "create a profile" offers), greys out the Hub link buttons, and redirects `/player` to `/events`.

The app permanently deletes the demo account and all its data 3 days after it creates the account. The variable `AMISTOSO_DEMO_TTL_DAYS` sets this period. The frontend gets the value as `demo_ttl_days` from `/api/config`. The demo instance has its own data directory, so the delete job never changes the core database.

The demo instance also has these limits:

- It sends `X-Robots-Tag: noindex` on its HTML pages.
- Club subdomains are fully disabled:
  - Changes to the slug and the landing page return 403.
  - `by-slug` lookups return 404.
  - A `{slug}.{domain}` request for the root page goes to the apex. All other `{slug}.{domain}` requests return 404.

```bash
# Core — port 8000; the login dialog links to the demo instance
AMISTOSO_DATA_DIR=data/core AMISTOSO_DEMO_URL=https://demo.example.com \
  uv run python -m uvicorn backend.api:app --port 8000

# Demo — port 8001, isolated data dir, purge job enabled
AMISTOSO_DATA_DIR=data/demo AMISTOSO_DEMO_INSTANCE=1 PADEL_ADMIN_PASSWORD=... \
  uv run python -m uvicorn backend.api:app --port 8001
```

Note: the endpoint that creates demo accounts has a rate limit for each client IP: 5 sandboxes per hour. A 429 response contains `Retry-After`. Behind a reverse proxy, the client address is the address of the proxy, unless the proxy forwards the client headers correctly. The login rate limit has the same limitation.

Then open <http://localhost:8000>.

---

## Development

### In-app guide

`/guide/players` and `/guide/organizers` are public step-by-step runbooks with screenshots. The same
content is on the Info page (`/admin/info`). Each role has a share link and a one-file HTML download.
Each role starts with a story: one event from sign-up to the final table, stage by stage. Organizers
also have a Pozo story. After the stories come single tasks to look up. A story or a task opens as slides: the stages stay at the top, and the
reader goes on with a button, a swipe, an arrow key or a tap on the ringed control. In a small space,
the picture shows the area around that control.

- The text is in `frontend/admin-app/src/features/guide/guide.json`, in English, Spanish and Russian.
  The stories are in `stories.json` next to it. A text without a translation shows in English.
  Write a button name as `[[English label]]`. The app shows its translation.
- Before a release, take the screenshots again: run `npm run guide:shots` in `frontend/admin-app`.
  The script uses an empty temporary database and sample names.

### React admin, Player Hub, and Events

The admin at `/` and `/admin`, the Player Hub at `/player`, public Events at `/events`,
the TV screen at `/tv/{slug}`, the guide at `/guide`, sign-up at `/register/{slug}`, and the club page at `/club/{slug}`
use **React, TypeScript, Vite, and Mantine**. They call the FastAPI API and
use the same SQLite database. FastAPI serves the built app from `frontend/admin-app/dist`;
without a build, every page shows a short "not built" notice.

For frontend development, run the Python server above, then in another terminal:

```bash
cd frontend/admin-app
npm ci
npm run dev
```

Open <http://localhost:5173> for admin, <http://localhost:5173/player> for the
Player Hub, or <http://localhost:5173/events> for public Events. Vite proxies API requests to port 8000 and reloads
the UI when source files change. To update the UI served directly by FastAPI,
run `npm run build` in `frontend/admin-app`. Docker builds it automatically.
The development proxy forwards public-page links to FastAPI as well.

React colors are defined in the `frontend/admin-app/src/theme/` folder (`palette.ts`,
`tokens.ts`, `resolver.ts`). They use the **Hardcourt Nights** palette: court blue,
cool concrete surfaces, Penn-ball green, and semantic success/warning/error
colors. Mantine components use the `court`, `tennis`, `success`, `warning`, and
`danger` palettes; custom CSS uses the shared `--app-*` tokens. Headers and login
screens include a light/dark toggle. The preference is stored as `amistoso-theme`,
and the older `padel-theme` key is migrated. With no saved
preference, the UI follows the OS.

An **EN / ES / RU** language selector sits beside the theme button in React headers
and login screens. React uses i18next, `src/i18n.ts`, and `src/locales/es.json` and `ru.json`.
The English text is the translation key. The preference is stored as
`amistoso-lang`, with migration from `padel-lang`.
Language changes update the interface without resetting forms or sessions.
Dates and amounts follow the selected locale; event names and API enum values
remain unchanged.

The React admin covers every organizer workflow: login (including the one-click demo
sandbox and the invite / password-reset links), tournament and lobby lists and creation (fixed
teams, group draws, Mexicano tuning, club rosters), scoring (points and sets, match tie-break
deciders, per-match formats, disputes and review queues), round progression and play-off setup,
exports, e-mail, collaborators, payments, withdrawals, player codes and Player Hub links,
communities, clubs, seasons, tiers, rosters and user management. Without a React build, FastAPI
falls back to the original pages.

The React Player Hub supports player/event passphrase login, profile creation,
email login and verification links, recovery requests, event linking, active
events and history, own-match scores and opponent confirmation, ratings and
leaderboards by club/community, outstanding payments and payment reporting,
and profile editing. Player sessions use `padel-player-profile` and remain
independent of organizer login. Tournament scoring exchanges an entry's token
for its own player credential; it never uses an organizer token. Score entry
respects organizer settings and match format overrides, including set deciders.
Full event views retain corrections, disputes, and bracket tools. The Hub also shows
career totals per sport, best teammates and toughest rivals, a searchable list of everyone
the player has met, best results, per-event records and a rating history with both teams.

Public Events uses the anonymous `/api/public-events` feed, without organizer
or player credentials. It includes live/upcoming tournaments, public sign-up
lobbies, finished results, sport/club/community filters, search, and exact
ID/alias lookup. Filters are shareable through the URL. SSE and a 30-second
poll keep listings fresh. Private events and unlisted lobbies stay out of the
directory. Existing `/tv/{slug}` and `/register/{slug}` links still open their
event views; old `/events?tid=...` and `?t=...` links redirect to the TV route.
The original directory remains the fallback when there is no React build. Demo
Events keeps its no-index behavior.

Frontend checks:

```bash
cd frontend/admin-app
npm run typecheck
npm run format:check
npx playwright install chromium
npm run test:e2e
```

Browser tests use an isolated temporary database and a separate server on port
8011. They do not modify your local data. Install Python dependencies first;
the browser test server uses the repo's `.venv`.

### Project structure

The app now has much more than tournaments: registration lobbies, a community and club hierarchy, a Player Hub with ELO, live TV views, and more. A file-by-file tree in this README becomes incorrect quickly. The file **[`CLAUDE.md`](CLAUDE.md)** in the repo root has the current description of each backend and frontend module. Summary:

```text
backend/
  models.py, auth/, tournaments/, api/, viz/  — engine, auth, REST layer, bracket diagrams
data/
  padel.db          – auto-generated SQLite database (tournaments, users, players)
frontend/
  admin-app/        – React + TypeScript + Vite + Mantine app (admin, Player Hub, Events, TV, sign-up, club page)
  manifest.json, service-worker.js, *.png – PWA manifest, service worker and icons
tests/
  pytest suite against the real app via FastAPI's TestClient — see tests/conftest.py for fixtures
```

### Linting & formatting

This project uses [`ruff`](https://docs.astral.sh/ruff/) for linting and for formatting.

```bash
# Check for lint errors
uv run ruff check .

# Fix auto-fixable lint errors
uv run ruff check . --fix

# Check formatting
uv run ruff format --check .

# Apply formatting
uv run ruff format .
```

The project includes a **pre-commit hook**. The hook runs these checks automatically before each commit:

```bash
# Install the hook (one-time setup after cloning)
uv run pre-commit install

# Run manually against all files
uv run pre-commit run --all-files
```

After you install the hook, `ruff` lints and formats your staged files at each `git commit`. If `ruff` cannot fix a problem automatically, the commit stops.

### Running tests

The test suite uses `pytest`. It tests the full API, the tournament logic, and the authentication flows with FastAPI's `TestClient`. You do not have to start a server.

```bash
# Run all tests
uv run pytest tests/

# Verbose output (shows each test name)
uv run pytest tests/ -v

# Run a specific test file
uv run pytest tests/test_api.py -v

# Run a specific test class or function
uv run pytest tests/test_api.py::TestGroupPlayoffAPI -v
uv run pytest tests/test_api.py::TestGroupPlayoffAPI::test_create -v

# Run with coverage report
uv run pytest tests/ --cov=backend --cov-report=term-missing

# Stop on first failure
uv run pytest tests/ -x
```

**Test files:** there are more than 30 files in `tests/`. Each file has the name of the feature that it tests, not the name of one source module. For example, `test_registration_recovery.py` and `test_convert_registration.py` each test more than one `routes_*.py` file. Before you add a new fixture, look at the shared fixtures in `tests/conftest.py`.

### Releasing a new version

This project uses [`commitizen`](https://commitizen-tools.github.io/commitizen/). Commitizen increases the version, updates the changelog, and creates the git tag automatically.

Write your commits in the [Conventional Commits](https://www.conventionalcommits.org/) format:

```bash
# Interactive commit prompt (guides you through the format)
uv run cz commit

# Or write manually: feat:, fix:, chore:, docs:, refactor:, etc.
git commit -m "feat: add round-robin scheduling"
```

To make a release:

```bash
# Preview what version and tag would be created
uv run cz bump --dry-run

# Bump version in pyproject.toml, update CHANGELOG.md, and create a git tag
uv run cz bump

# Push the commit and the tag — this triggers the CI release pipeline
git push && git push --tags
```

The version increases by semver rules, from the commit history:

- `fix:` → patch (`0.3.0` → `0.3.1`)
- `feat:` → minor (`0.3.0` → `0.4.0`)
- `feat!:` or a `BREAKING CHANGE:` footer → major (`0.3.0` → `1.0.0`)

---

## License

This project uses the **GNU General Public License v3.0**.

For the full terms, see the [LICENSE](LICENSE) file.
