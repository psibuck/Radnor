"""Build the database from the sheet so both start identical.

    python -m web.importer            # refuses if the app has already saved sessions
"""
import sys

from web import config, db
from web.sheet import PlayerRow, Sheet, TrainingRow


def import_all(conn, players: list[PlayerRow], training: list[TrainingRow]) -> dict:
    app_sessions = conn.execute(
        "SELECT COUNT(*) FROM sessions WHERE source = 'app'").fetchone()[0]
    if app_sessions:
        raise RuntimeError(
            f"{app_sessions} session(s) were saved by the app; refusing to re-import over them.")
    with conn:
        conn.execute("DELETE FROM session_attendees")
        conn.execute("DELETE FROM sessions")
        conn.execute("DELETE FROM players")
        for p in players:
            db.get_or_create_player(conn, p.name, p.team, p.join_date)
        for t in training:
            db.add_session(conn, t.date, t.type, t.names, "sheet-import",
                           cancelled=t.cancelled, synced=True, reason=t.reason)
    guests = [r["name"] for r in conn.execute(
        "SELECT name FROM players WHERE is_guest = 1 ORDER BY name")]
    return {"players": len(players), "sessions": len(training), "guests": guests}


def main():
    sheet = Sheet()
    conn = db.connect(config.DB_PATH)
    try:
        result = import_all(conn, sheet.players(), sheet.training())
    except RuntimeError as e:
        sys.exit(str(e))
    print(f"Imported {result['players']} players and {result['sessions']} sessions "
          f"into {config.DB_PATH}")
    if result["guests"]:
        print("Guests (in Training, not in Player Tracking):", ", ".join(result["guests"]))


if __name__ == "__main__":
    main()
