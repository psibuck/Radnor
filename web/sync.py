"""Push anything the sheet doesn't have yet: new players first, then sessions.

Safe to run any number of times. A record is only marked synced once the sheet
holds it, and before writing we check the sheet doesn't already have it.
"""
import logging

from web import db

log = logging.getLogger(__name__)


class SyncError(Exception):
    pass


def sync_pending(conn, sheet) -> dict:
    """Returns counts of what was pushed. Raises SyncError on a sheet mismatch;
    lets connection errors propagate so the caller can report and retry later."""
    pushed = {"players": 0, "sessions": 0}

    players = db.unsynced_players(conn)
    if players:
        existing = sheet.player_names()
        for p in players:
            if p["name"] not in existing:
                sheet.add_player(p["name"], p["team"] or "Mens", p["join_date"])
                pushed["players"] += 1
            with conn:
                db.mark_synced(conn, "players", p["id"])

    for s in db.unsynced_sessions(conn):
        names = db.session_names(conn, s["id"])
        in_sheet = sheet.find_training(s["date"], s["type"])
        if in_sheet is None:
            sheet.append_training(s["date"], s["type"], names)
            pushed["sessions"] += 1
        elif in_sheet != names:
            raise SyncError(
                f"The sheet already has a different {s['type']} session on {s['date']}. "
                "Check the Training tab by hand.")
        with conn:
            db.mark_synced(conn, "sessions", s["id"])
    return pushed


def try_sync(conn, sheet_factory) -> str | None:
    """Run a sync; return an error message for the page instead of raising."""
    try:
        sync_pending(conn, sheet_factory())
        return None
    except SyncError as e:
        log.warning("sync mismatch: %s", e)
        return str(e)
    except Exception as e:  # network, Google outage, auth...
        log.exception("sync failed")
        return f"Couldn't reach the sheet ({type(e).__name__}). Saved here; will retry."
