"""SQLite storage. Every session is also written to the sheet; `sheet_synced_at`
stays NULL until that write succeeds, so unsynced sessions can be retried."""
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL UNIQUE,
    team      TEXT,               -- 'Mens', 'Ladies', or NULL for guests/trialists
    join_date TEXT,               -- ISO yyyy-mm-dd
    is_guest  INTEGER NOT NULL DEFAULT 0,
    added_in_app INTEGER NOT NULL DEFAULT 0,  -- needs a Player Tracking row
    sheet_synced_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    id              INTEGER PRIMARY KEY,
    date            TEXT NOT NULL,          -- ISO yyyy-mm-dd
    type            TEXT NOT NULL,          -- 'Winter' / 'Summer'
    cancelled       INTEGER NOT NULL DEFAULT 0,  -- training didn't happen
    skip_reason     TEXT,
    source          TEXT NOT NULL,          -- 'sheet-import' or 'app'
    created_at      TEXT NOT NULL,
    updated_at      TEXT,
    deleted_at      TEXT,                   -- soft delete: never lose a record
    version         INTEGER NOT NULL DEFAULT 1,  -- bumped on every change
    -- What the sheet holds for this session. The sheet is behind whenever
    -- synced_version < version. sheet_date/type locate its Training row.
    synced_version  INTEGER,
    sheet_date      TEXT,
    sheet_type      TEXT,
    sheet_synced_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_session_per_day
    ON sessions (date, type) WHERE deleted_at IS NULL;
CREATE TABLE IF NOT EXISTS session_attendees (
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    player_id  INTEGER NOT NULL REFERENCES players(id),
    position   INTEGER NOT NULL,            -- order as written in the sheet
    PRIMARY KEY (session_id, player_id)
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA_VERSION = 3


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")  # safer against power cuts on the Pi
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    has_tables = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'sessions'").fetchone()
    if has_tables and version < SCHEMA_VERSION:
        # Pre-launch: no migrations yet, the database is rebuilt from the sheet.
        conn.close()
        raise RuntimeError(f"{path} uses an old layout. Delete it and run: python -m web.importer")
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return conn


def get_or_create_player(conn, name: str, team=None, join_date=None, is_guest=False) -> int:
    row = conn.execute("SELECT id FROM players WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO players (name, team, join_date, is_guest, sheet_synced_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (name, team, join_date, int(is_guest), now()))
    return cur.lastrowid


def find_player(conn, name: str):
    """Case-insensitive lookup, so 'reece smith' doesn't become a second player."""
    return conn.execute(
        "SELECT * FROM players WHERE lower(name) = lower(?)", (name.strip(),)).fetchone()


def add_new_player(conn, name: str, join_date: str) -> int:
    """A player added by a coach: saved now, given a Player Tracking row on sync."""
    cur = conn.execute(
        "INSERT INTO players (name, team, join_date, is_guest, added_in_app)"
        " VALUES (?, 'Mens', ?, 0, 1)", (name.strip(), join_date))
    return cur.lastrowid


def get_session(conn, session_id: int):
    return conn.execute(
        "SELECT *, (synced_version IS version) AS in_sheet FROM sessions WHERE id = ?",
        (session_id,)).fetchone()


def list_sessions(conn):
    return conn.execute(
        "SELECT s.*, (s.synced_version IS s.version) AS in_sheet,"
        " COUNT(a.player_id) AS count FROM sessions s"
        " LEFT JOIN session_attendees a ON a.session_id = s.id"
        " WHERE s.deleted_at IS NULL"
        " GROUP BY s.id ORDER BY s.date DESC, s.id DESC").fetchall()


def unsynced_players(conn):
    return conn.execute(
        "SELECT * FROM players WHERE added_in_app = 1 AND sheet_synced_at IS NULL"
        " ORDER BY id").fetchall()


def unsynced_sessions(conn):
    return conn.execute(
        "SELECT * FROM sessions WHERE synced_version IS NULL OR synced_version < version"
        " ORDER BY date, id").fetchall()


def mark_player_synced(conn, player_id: int):
    conn.execute("UPDATE players SET sheet_synced_at = ? WHERE id = ?", (now(), player_id))


def mark_session_synced(conn, session_id: int, version: int, sheet_date, sheet_type):
    """Record what the sheet now holds. `version` is the one that was pushed:
    if the session was edited meanwhile it stays behind and is pushed again."""
    conn.execute(
        "UPDATE sessions SET synced_version = ?, sheet_date = ?, sheet_type = ?,"
        " sheet_synced_at = ? WHERE id = ?",
        (version, sheet_date, sheet_type, now(), session_id))


def last_session_type(conn, default="Winter") -> str:
    row = conn.execute("SELECT type FROM sessions WHERE deleted_at IS NULL"
                       " ORDER BY date DESC LIMIT 1").fetchone()
    return row["type"] if row else default


def _set_attendees(conn, session_id: int, names: list[str], source: str):
    conn.execute("DELETE FROM session_attendees WHERE session_id = ?", (session_id,))
    for pos, name in enumerate(names):
        existing = find_player(conn, name) if source == "app" else None
        pid = existing["id"] if existing else get_or_create_player(conn, name, is_guest=True)
        conn.execute(
            "INSERT INTO session_attendees (session_id, player_id, position) VALUES (?, ?, ?)",
            (session_id, pid, pos))


def add_session(conn, date: str, type_: str, names: list[str], source: str,
                cancelled=False, synced=False, reason=None) -> int:
    cur = conn.execute(
        "INSERT INTO sessions (date, type, cancelled, skip_reason, source, created_at,"
        " synced_version, sheet_date, sheet_type, sheet_synced_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (date, type_, int(cancelled), reason or None, source, now(),
         *((1, date, type_, now()) if synced else (None, None, None, None))))
    _set_attendees(conn, cur.lastrowid, [] if cancelled else names, source)
    return cur.lastrowid


def update_session(conn, session_id: int, date: str, type_: str, names: list[str],
                   cancelled=False, reason=None):
    conn.execute(
        "UPDATE sessions SET date = ?, type = ?, cancelled = ?, skip_reason = ?,"
        " version = version + 1, updated_at = ? WHERE id = ? AND deleted_at IS NULL",
        (date, type_, int(cancelled), reason or None, now(), session_id))
    _set_attendees(conn, session_id, [] if cancelled else names, "app")


def neighbours(conn, s) -> tuple:
    """(older, newer) live sessions either side of `s`, by date."""
    key = (s["date"], s["id"])
    older = conn.execute(
        "SELECT id FROM sessions WHERE deleted_at IS NULL AND (date, id) < (?, ?)"
        " ORDER BY date DESC, id DESC LIMIT 1", key).fetchone()
    newer = conn.execute(
        "SELECT id FROM sessions WHERE deleted_at IS NULL AND (date, id) > (?, ?)"
        " ORDER BY date, id LIMIT 1", key).fetchone()
    return (older and older["id"], newer and newer["id"])


TRAINING_WEEKDAY = 1  # Tuesday


def timeline(conn, today: date | None = None, season_start: str | None = None) -> list[dict]:
    """Newest first: every live session, plus a 'missing' entry for each
    Tuesday from the start of the season to today that has no session
    (a skipped session counts: someone has accounted for that Tuesday).

    Each entry is {"date": iso, "session": row or None}."""
    today = today or date.today()
    sessions = list_sessions(conn)
    entries = [{"date": s["date"], "session": s} for s in sessions]
    start = season_start or (min(s["date"] for s in sessions) if sessions else None)
    if start:
        covered = {s["date"] for s in sessions}
        d = date.fromisoformat(start)
        d += timedelta(days=(TRAINING_WEEKDAY - d.weekday()) % 7)
        while d <= today:
            if d.isoformat() not in covered:
                entries.append({"date": d.isoformat(), "session": None})
            d += timedelta(days=7)
    return sorted(entries, key=lambda e: (e["date"], e["session"] is not None,
                                          e["session"]["id"] if e["session"] else 0),
                  reverse=True)


def type_for_date(conn, iso: str, default="Winter") -> str:
    """Winter or Summer: whatever the nearest earlier session was."""
    row = conn.execute("SELECT type FROM sessions WHERE deleted_at IS NULL AND date <= ?"
                       " ORDER BY date DESC LIMIT 1", (iso,)).fetchone()
    return row["type"] if row else last_session_type(conn, default)


def delete_session(conn, session_id: int):
    """Soft delete: the record and its attendees are kept; the sheet row goes on sync."""
    conn.execute(
        "UPDATE sessions SET deleted_at = ?, version = version + 1 WHERE id = ?"
        " AND deleted_at IS NULL", (now(), session_id))


def session_names(conn, session_id: int) -> list[str]:
    return [r["name"] for r in conn.execute(
        "SELECT p.name FROM session_attendees a JOIN players p ON p.id = a.player_id"
        " WHERE a.session_id = ? ORDER BY a.position", (session_id,))]


def session_player_ids(conn, session_id: int) -> set[int]:
    return {r[0] for r in conn.execute(
        "SELECT player_id FROM session_attendees WHERE session_id = ?", (session_id,))}


def training_players(conn):
    """Mens players and guests: the people who turn up to Mens training."""
    return conn.execute(
        "SELECT * FROM players WHERE team = 'Mens' OR is_guest = 1"
        " ORDER BY is_guest, name").fetchall()
