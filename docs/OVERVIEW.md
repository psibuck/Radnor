# Radnor — Project Overview

*Written 2026-11-27. A snapshot of what exists, what works, and what is worth keeping for the first milestone.*

## Why this project exists

The club's finances, attendance, match results and stats live in a Google Sheet (`Finances 2026_27`). It works, but:

- it is manual and error-prone (attendance is a comma-separated text cell);
- it is not phone friendly;
- only one person can realistically enter data.

The long-term goal is an online app that a few trusted people can enter data into, reaching parity with the sheet over time.

## The first milestone (MVP): training attendance

> A coach opens a web page on their phone, ticks the names of players who trained, and saves. The data goes into a data store. You log in on your PC, retrieve that session's names, and add them to the spreadsheet.

- **Who enters data:** a couple of coaches with access.
- **Who reads it:** just you (you run the finances).
- **Out of scope for now:** finances, matches, stats, player-facing views.

---

## TL;DR

- **The project is smaller than it feels.** It's about 3,000 lines of Python. Most of the "massive" feeling comes from three overlapping attempts at the same thing, plus a long task list.
- **The core domain code (`src/`) is decent and tested.** It has players, training sessions, matches, venues, and JSON save/load, and all 5 tests pass. It's tangled with file paths and the desktop UI, though.
- **The desktop app (Tkinter) mostly works,** in debug mode with sample data. It was a development tool, and none of it carries over to a phone-friendly web page.
- **The web layer (FastAPI + SQLite) is a hello-world.** It has 2 endpoints and 1 table, and the table is empty. It's the right direction but barely started.
- **Firebase is dead code.** It has never run.
- **For the MVP, keep the ideas and some models, not the plumbing.** Build a small, separate web slice for attendance (see [Recommendation](#recommendation-for-the-mvp)).

---

## How the project evolved

| When | Commits | Layer | Intent |
|---|---|---|---|
| Apr–Sep 2022 | ~217 | Tkinter desktop app + JSON files | Local tool to read/write/edit club data while developing the logic |
| Oct 2023 | 16 | Firebase (`firebase/`) | First attempt to take the data online |
| Jan 2024 | 3 | Tidy-ups | — |
| Apr 2025 | 8 | FastAPI + SQLAlchemy/SQLite, a "jira" task folder | Second attempt to go online: a REST API and a real database |

There is one uncommitted change, in `ui/wizards/add_training_report_wizard.py`. It is formatting, plus removing a `distutils` import that newer Python versions no longer have. It is safe to commit.

---

## How training attendance works in the spreadsheet today

The **Training** tab has one row per session:

| Date | Type | Count | Names |
|---|---|---|---|
| 14/07/2026 | Summer | `=LEN(D2)-LEN(SUBSTITUTE(D2,",",""))+1` | `Name A, Name B, Name C, …` |

- **Type** is `Summer` or `Winter`, with options listed in the **Data** tab. It matters for money.
- **Count** is derived by counting commas.
- **Player Tracking** turns attendance into charges: column K counts each player's Winter sessions with `COUNTIFS(Training!D:D, "*"&Name&"*", Training!B:B, "Winter")`, and column L multiplies that by £8 (the PAYG rate).
- 18 sessions are recorded so far this season (Jul–Nov 2026).

### Why this is fragile (the problem the MVP solves)

1. **The name match is a substring match.** `"*Reece Smith*"` also matches a hypothetical "Reece Smithson". A typo like "Reece Smtih" or "Reese Smith" silently counts as zero, and the player isn't charged.
2. **A stray separator corrupts Count.** A trailing comma or a double comma throws it off.
3. **Free text is error-prone on a phone.**
4. **Minor:** the header cell `Training!D1` contains a list of names instead of a heading like "Names". A row seems to have been pasted over it.

**Implication for the MVP:** if coaches pick names from a fixed list, every name is spelled exactly as in Player Tracking. The export should produce exactly the sheet's format: `Name, Name, Name` with comma and space, plus the date and Type. You can then paste it into the Training tab and every existing formula keeps working.

---

## Feature inventory

Status key: ✅ works · 🟡 partial or buggy · ❌ broken · ⬜ stub (exists in name only)

Statuses were checked by running the tests, starting the API, and driving every tab and wizard of the desktop app against the sample data. See [How this was verified](#how-this-was-verified).

### Clubs

| Feature | Where | Status | Notes |
|---|---|---|---|
| Multiple clubs, select one | `src/application.py`, `ui/pages/club_selector.py` | 🟡 | The club list always comes from the real data folder, even in debug mode (the "debug loads real data" bug in `bugs.txt`). |
| Add / edit club | `ui/wizards/add_club_wizard.py` | ✅ | Edit works by deleting and re-adding the club. |
| Delete club | `page_manager.py` → `app.remove_club` | 🟡 | Listed as broken in `bugs.txt`. A fix was merged in PR #12, but debug and real paths are still mixed. |
| Club in a database (SQLite) | `database/models/club.py` | ⬜ | The table is created but never written to. `app.db` has 0 rows. |

### Players

| Feature | Where | Status | Notes |
|---|---|---|---|
| Add / edit player (name, DOB, signed on) | `src/club/player.py`, `add_player_wizard.py` | ✅ | Duplicate names are rejected (tested). |
| Player list with appearances, training count, goals, assists | `ui/pages/players_page.py` | ✅ | Stats are computed on load from match and training reports. |
| Player profile with transactions (IN/OUT) | `ui/pages/player_info_page.py` | ⬜ | The underlying transaction loader returns an empty list. There's no way back to the player list (in `bugs.txt`). |
| Aliases, e.g. a bank reference to a player | `player.aliases` | ⬜ | The field exists but is never saved or used. It's a good idea for later finances work. |

### Training (the MVP area)

| Feature | Where | Status | Notes |
|---|---|---|---|
| Training session = date + venue + attendee names | `src/training/report.py` | ✅ | Save/load is tested. Attendees are stored as **name strings**, not IDs. |
| Venues with a cost | `src/training/venue.py`, `add_venue_wizard.py` | ✅ | Cost comes from the **venue**, but the sheet charges by **Type** (Summer/Winter). That's a model mismatch. |
| Add-session wizard: tick players from a pool, add a custom name | `ui/wizards/add_training_report_wizard.py` | 🟡 | The interaction is close to the MVP (tick names and a live count), but desktop-only. **Bug:** an empty session can be saved, because the check `attendees == 0` compares a list to 0. There's already one in the sample data. |
| Edit / delete session | `ui/pages/training_reports.py` | ✅ | |
| Training attendance count per player | `club.process_training_reports` | ✅ | Exact name match, which is safer than the sheet's wildcard. |
| Training charges | `club.get_player_transaction_list` | ❌ | Charges every player for every session, then throws the result away. Dead code. |

### Matches

| Feature | Where | Status | Notes |
|---|---|---|---|
| Fixtures (date, opponent, home/away, league/cup/friendly) | `src/match/fixture.py`, `add_fixture_wizard.py` | ✅ | There's no edit (in `tasks.txt`). |
| Match reports: XI, subs, score, goals + assists | `src/match/report.py`, `add_match_report_wizard.py` (314 lines) | 🟡 | Adding works. **Editing an existing report crashes** (`'str' object has no attribute 'first_name'`). You can select the same player as scorer and assister. |
| Results and top scorers on the Club tab | `ui/pages/home.py` | ✅ | |
| Match fees (starter £5 / sub £3 / friendly £3) | `src/finances/financial_utilities.py` | 🟡 | Hard-coded. The sheet uses a different rule (a flat £8 match start). |

### Finances

| Feature | Where | Status | Notes |
|---|---|---|---|
| Transaction model (match, training, payment, sign-on, fine) | `src/finances/transaction.py` | ✅ | Model only. |
| Import bank CSV / match to players | `src/finances/transaction_manager.py` | ⬜ | The functions return empty values. The readme mentions a separate "Starling" tool for this. |
| Finances / Stats pages | `ui/pages/player_finances.py`, `player_stats.py` | ⬜ | Placeholders. Neither is wired into the tabs. |

### Online / infrastructure

| Feature | Where | Status | Notes |
|---|---|---|---|
| FastAPI web mode (`python main.py`) | `main.py` | 🟡 | `GET /` and `GET /player_list` respond, but `/player_list` actually returns club names. It loads **0 players** because of the path bug below. It also imports the whole Tkinter UI and Pillow, so web and desktop aren't separated. |
| SQLite via SQLAlchemy | `database/` | 🟡 | The engine and one `Club` model exist. Nothing reads or writes them. |
| `api/` package | `api/` | ⬜ | Empty folders. |
| Firebase sync | `firebase/entry_point.py` | ❌ | Never ran: it imports `database.json_utilities` (which doesn't exist) and calls `convert_to_json` (which doesn't exist). `test.json` is a tutorial file of books. |
| Desktop packaging (PyInstaller `.exe`) | `main.spec`, `scripts/deploy.bat`, `build/`, `dist/` | 🟡 | Build output is committed or left in the repo. Not needed going forward. |
| Tests + CI | `run_tests.py`, `.github/workflows/tests.yml` | ✅ | 5 hand-rolled tests, all passing. CI targets Python 3.9/3.10. You have 3.13 locally. |

---

## Architecture as it stands

```
main.py ──┬── "app" arg ──> ui/PageManager (Tkinter) ──┐
          └── default ────> FastAPI (2 demo routes) ───┤
                                                       ▼
                               src/Application ── holds one Club in memory
                                                       │
                               src/database/*_utilities (JSON files per club)
                                 real:  C:/Users/psibu/Documents/Radnor/App/<club>/
                                 debug: data/local/<club>/

database/ (SQLAlchemy + app.db)  ── created on startup, otherwise unused
firebase/                        ── standalone, broken
```

**Key traits:**

- **Stateful, single-user design.** `Application` loads one whole club into memory and writes every JSON file back on change. That's fine for a desktop app, but wrong for several people editing at once.
- **Players are referenced by name strings everywhere.** `tasks.txt` already flags this ("convert players to be passed around as ids"). It matters for attendance: if a player's name is edited, their history detaches.
- **Logic and UI are coupled.** Even the web mode imports Tkinter and Pillow.

---

## Verified bugs worth knowing about

1. **(Fixed)** **Real data folder path is missing a slash.** `src/database/settings.py` has `DATA_FOLDER = ".../Radnor/App"` with no trailing `/`, so the club is loaded from `.../AppRadnor`, which doesn't exist. Outside debug mode, the app silently loads an empty club. Your real data in `Documents/Radnor/App/Radnor/` is untouched.
2. **Debug mode reads the real club list** (`load_all_clubs` ignores debug) but **saves to `data/local/`**.
3. **(Fixed)** **Empty training sessions can be saved** (`attendees == 0` should be `len(attendees) == 0`).
4. **Editing a match report crashes** the wizard.
5. **`TrainingReport.get_date()` logic is inverted.** It returns "No date set" when a date *is* set. The Training tab shows this.
6. **Training charges code** charges everyone and is discarded (dead code).

---

## Recommendation for the MVP

### Worth salvaging

- **The data model ideas:** Player, TrainingSession (date, type, attendees), and Venue. They're simple and already proven by tests. Bring them over as **database tables with IDs**, not as name lists.
- **The FastAPI + SQLAlchemy direction.** It's the right stack for a small multi-user web app, and you've already chosen it.
- **The wizard's interaction design:** a player pool you tick, a live count, and a custom-name escape hatch for trialists or guests. That's exactly the phone page.
- **The habit of tests and CI.**

### Park, but don't delete

- **The Tkinter app.** It's useful as a reference and for local data entry, but it's not the future. Leave it alone.
- **Matches, fixtures and the finance models.** They're milestone 2+.

### Retire

- **`firebase/`**, the empty `api/` package, and **`build/`/`dist/` output** in the repo.

### What's missing for the MVP

| Need | Exists? |
|---|---|
| Players table seeded from the sheet's Player Tracking names | No |
| Training session table (date, **type Summer/Winter**, attendees by player ID) | No. The current model uses venue instead of type. |
| Phone-friendly page: pick date + type, tick names, save | No |
| Simple access control for "a couple of coaches" | No |
| Your view: list sessions, copy the `Name, Name, …` line in sheet format | No |
| Somewhere to host it so coaches can reach it from their phones | No. **Decision needed.** |

### Suggested shape

Build a new, self-contained web slice (e.g. `web/` or a fresh `app/` package) that doesn't import `src/Application` or the Tkinter UI:

1. **Data:** SQLite to start, with `players`, `training_sessions` and `session_attendees` tables. Seed `players` from the sheet once.
2. **Backend:** FastAPI, with server-rendered HTML pages (no separate frontend build to maintain):
   - `GET /` lists recent sessions;
   - `GET /sessions/new` shows a date, Summer/Winter, and a big tappable name list;
   - `POST /sessions` saves;
   - `GET /sessions/{id}` shows the exact line to paste into the sheet.
3. **Access:** a shared coach passcode is enough for two coaches. Proper accounts can come later.
4. **Hosting:** pick one cheap or free host that supports Python and keeps the SQLite file, or switch to hosted Postgres.

---

## Open questions

1. **Hosting.** Do you have a preference, or a budget, even if it's £0? This is the one real blocker to "coaches on their phones".
2. **Player list source.** For now, should the app's player list be seeded from Player Tracking, with you adding players as they join? Or should coaches be able to add a new name on the spot?
3. **Access.** Is a shared passcode for coaches OK for v1, or do you want individual logins from day one?
4. **Does Type replace Venue?** The sheet only uses Summer/Winter. Is the venue/cost concept still needed?
5. **Housekeeping.** Should the dead code be removed in a cleanup commit first, so the repo matches this document?

---

## How this was verified

- **Read:** every Python source file, the task/bug/design notes, and the git history (247 commits, Apr 2022 – Apr 2025).
- **Spreadsheet:** read structure and formulas from `Documents/Finances 2026_27.xlsx`, without changing it.
- **Tests:** `python run_tests.py` → 5/5 passed (Python 3.13.3).
- **API:** started `main.py` with a test client in a temporary virtualenv (FastAPI 0.165, SQLAlchemy 2.1, Pillow). Both routes responded, the selected club loaded 0 players, and `app.db` had 0 clubs.
- **Desktop app:** a scripted smoke test opened each tab and wizard in debug mode against `data/local/Radnor`. All of them opened, editing a match report failed, and an empty training session was accepted. It closed without saving, and the sample data was confirmed unchanged afterwards.
- **Not tested:** the PyInstaller build and running against the real data folder (blocked by bug 1).
