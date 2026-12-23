# Radnor training web app

A phone page for coaches to record who trained. Every session is saved to
**two places**: the app's own SQLite database and the Training tab of the
Google Sheet, in the format the sheet already uses. New players also get a
Player Tracking row, with formulas copied from the row above.

## How data is kept safe

- **The sheet is never behind.** A session is saved locally first, then written
  to the sheet straight away. If that write fails (no signal, Google down) it's
  marked ⏳ and retried every 5 minutes, or by tapping "Send to sheet now".
- **Edits and deletes follow the same rule.** An edit rewrites the session's own
  Training row; a delete removes the row but only *marks* the session deleted in
  the database, so nothing is lost. Each change bumps a version number, and the
  sheet counts as up to date only when it holds the latest version, so an edit
  made mid-sync is never mistaken for synced.
- **No duplicate rows.** Before writing, the app checks whether the sheet
  already has that date and type. A retry after a lost reply is a no-op. A
  *different* session already in the sheet is reported, never overwritten.
- **No duplicate players.** New names are matched case-insensitively
  against existing players. Names must have a first and last name and no commas.
- **The import can't clobber data.** `web.importer` rebuilds the database from
  the sheet, but refuses once the app has saved sessions of its own.

## Running locally

```
pip install -r web/requirements.txt
python -m web.importer                    # build data/radnor.db from the sheet
RADNOR_PASSCODE=something uvicorn web.app:app --reload
python -m pytest web/tests
```

## Settings (environment variables)

| Variable | Default | |
|---|---|---|
| `RADNOR_SHEET_ID` | the **TEST** copy | Set to the real sheet on cutover day |
| `RADNOR_KEY_PATH` | `~/.radnor/service-account.json` | Google service account key, never in the repo |
| `RADNOR_DB_PATH` | `data/radnor.db` | |
| `RADNOR_PASSCODE` | none (site open, with a warning banner) | Shared coaches' passcode |
| `RADNOR_SECURE_COOKIE` | off | Set to `1` when served over HTTPS |

## Not done yet

Restoring a deleted session from the page, nightly sheet/database check, backups, Pi deployment.
