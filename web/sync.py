"""Bring the sheet up to date with the database: new players first, then
new, edited and deleted sessions.

Safe to run any number of times. Each step looks at what the sheet holds right
now before writing, and a record is only marked synced once the sheet has it.
One problem record is reported and skipped; it doesn't block the rest.
"""
import logging

from web import db
from web.sheet import to_uk_date

log = logging.getLogger(__name__)


class SyncError(Exception):
    """The sheet holds something that disagrees with the app: a person must look."""


def _push_session(conn, sheet, s):
    names = db.session_names(conn, s["id"])
    version = s["version"]
    content = (names, bool(s["cancelled"]), s["skip_reason"] or "")

    if s["deleted_at"]:
        if s["sheet_date"]:
            row = sheet.find_training(s["sheet_date"], s["sheet_type"])
            if row:
                sheet.delete_training(row.row)
        with conn:
            db.mark_session_synced(conn, s["id"], version, None, None)
        return

    target = sheet.find_training(s["date"], s["type"])
    own = sheet.find_training(s["sheet_date"], s["sheet_type"]) if s["sheet_date"] else None
    moved = own is not None and (s["sheet_date"], s["sheet_type"]) != (s["date"], s["type"])

    if own and not moved:
        if not own.holds(*content):
            sheet.update_training(own.row, s["date"], s["type"], *content)
    elif target is not None:
        if not target.holds(*content):
            raise SyncError(
                f"The sheet already has a different {s['type']} session on "
                f"{to_uk_date(s['date'])}. Check the Training tab by hand.")
        # Already there (a retry after a lost reply): nothing to write.
        if moved:
            sheet.delete_training(own.row)   # drop the row at the old date
    elif own:  # date or type changed: rewrite the session's own row in place
        sheet.update_training(own.row, s["date"], s["type"], *content)
    else:
        sheet.append_training(s["date"], s["type"], *content)
    with conn:
        db.mark_session_synced(conn, s["id"], version, s["date"], s["type"])


def sync_pending(conn, sheet) -> list[str]:
    """Push everything pending. Returns problems that need a person; connection
    errors propagate so the caller can retry later."""
    problems = []

    players = db.unsynced_players(conn)
    if players:
        existing = sheet.player_names()
        for p in players:
            if p["name"] not in existing:
                sheet.add_player(p["name"], p["team"] or "Mens", p["join_date"])
            with conn:
                db.mark_player_synced(conn, p["id"])

    for s in db.unsynced_sessions(conn):
        try:
            _push_session(conn, sheet, s)
        except SyncError as e:
            log.warning("sync problem: %s", e)
            problems.append(str(e))
    return problems


def try_sync(conn, sheet_factory) -> str | None:
    """Run a sync; return a message for the page instead of raising."""
    try:
        problems = sync_pending(conn, sheet_factory())
        return " ".join(problems) or None
    except Exception as e:  # network, Google outage, auth...
        log.exception("sync failed")
        return f"Couldn't reach the sheet ({type(e).__name__}). Saved here; will retry."
