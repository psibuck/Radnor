"""SQLite storage. Every session is also written to the sheet; `sheet_synced_at`
stays NULL until that write succeeds, so unsynced sessions can be retried."""
import sqlite3
from datetime import datetime, timezone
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
    cancelled       INTEGER NOT NULL DEFAULT 0,
    source          TEXT NOT NULL,          -- 'sheet-import' or 'app'
    created_at      TEXT NOT NULL,
    sheet_synced_at TEXT,
    UNIQUE (date, type)
);
CREATE TABLE IF NOT EXISTS session_attendees (
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    player_id  INTEGER NOT NULL REFERENCES players(id),
    position   INTEGER NOT NULL,            -- order as written in the sheet
    PRIMARY KEY (session_id, player_id)
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")  # safer against power cuts on the Pi
    conn.executescript(SCHEMA)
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
    return conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()


def list_sessions(conn):
    return conn.execute(
        "SELECT s.*, COUNT(a.player_id) AS count FROM sessions s"
        " LEFT JOIN session_attendees a ON a.session_id = s.id"
        " GROUP BY s.id ORDER BY s.date DESC, s.id DESC").fetchall()


def unsynced_players(conn):
    return conn.execute(
        "SELECT * FROM players WHERE added_in_app = 1 AND sheet_synced_at IS NULL"
        " ORDER BY id").fetchall()


def unsynced_sessions(conn):
    return conn.execute(
        "SELECT * FROM sessions WHERE sheet_synced_at IS NULL ORDER BY date, id").fetchall()


def mark_synced(conn, table: str, row_id: int):
    assert table in ("players", "sessions")
    conn.execute(f"UPDATE {table} SET sheet_synced_at = ? WHERE id = ?", (now(), row_id))


def last_session_type(conn, default="Winter") -> str:
    row = conn.execute("SELECT type FROM sessions ORDER BY date DESC LIMIT 1").fetchone()
    return row["type"] if row else default


def add_session(conn, date: str, type_: str, names: list[str], source: str,
                cancelled=False, synced=False) -> int:
    cur = conn.execute(
        "INSERT INTO sessions (date, type, cancelled, source, created_at, sheet_synced_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (date, type_, int(cancelled), source, now(), now() if synced else None))
    session_id = cur.lastrowid
    for pos, name in enumerate(names):
        existing = find_player(conn, name) if source == "app" else None
        pid = existing["id"] if existing else get_or_create_player(conn, name, is_guest=True)
        conn.execute(
            "INSERT INTO session_attendees (session_id, player_id, position) VALUES (?, ?, ?)",
            (session_id, pid, pos))
    return session_id


def session_names(conn, session_id: int) -> list[str]:
    return [r["name"] for r in conn.execute(
        "SELECT p.name FROM session_attendees a JOIN players p ON p.id = a.player_id"
        " WHERE a.session_id = ? ORDER BY a.position", (session_id,))]


def training_players(conn):
    """Mens players and guests: the people who turn up to Mens training."""
    return conn.execute(
        "SELECT * FROM players WHERE team = 'Mens' OR is_guest = 1"
        " ORDER BY is_guest, name").fetchall()
