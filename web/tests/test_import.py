import pytest

from web import db
from web.importer import import_all
from web.sheet import count_formula, parse_players, parse_training, to_uk_date

TRAINING = [
    ["Date", "Type", "Count", "Attendees"],
    ["01/12/2026", "Winter", "2", "Archie Buck, Reece Smith"],
    ["24/11/2026", "Winter", "NO TRAINING", "", "Pitch frozen"],
    ["14/07/2026", "Summer", "2", "Archie Buck,  Harry "],
    ["", "", "", ""],
]
PLAYERS = [
    ["Players", "Team", "Join Date"],
    ["Archie Buck", "Mens", "01/07/2026"],
    ["Reece Smith", "Mens", ""],
]


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "t.db")


def test_parse_training():
    rows = parse_training(TRAINING)
    assert [r.date for r in rows] == ["2026-12-01", "2026-11-24", "2026-07-14"]
    assert rows[1].cancelled and rows[1].names == [] and rows[1].reason == "Pitch frozen"
    assert [r.row for r in rows] == [2, 3, 4]
    assert rows[2].names == ["Archie Buck", "Harry"]


def test_uk_date_round_trip():
    assert to_uk_date("2026-12-01") == "01/12/2026"


def test_count_formula_points_at_own_row():
    assert count_formula(24) == '=LEN(D24)-LEN(SUBSTITUTE(D24, ",", ""))+1'


def test_import_keeps_order_and_marks_guests(conn):
    result = import_all(conn, parse_players(PLAYERS), parse_training(TRAINING))
    assert result == {"players": 2, "sessions": 3, "guests": ["Harry"]}
    sid = conn.execute("SELECT id FROM sessions WHERE date='2026-12-01'").fetchone()[0]
    assert db.session_names(conn, sid) == ["Archie Buck", "Reece Smith"]
    archie = conn.execute("SELECT * FROM players WHERE name='Archie Buck'").fetchone()
    assert archie["team"] == "Mens" and archie["join_date"] == "2026-07-01"


def test_reimport_is_idempotent(conn):
    import_all(conn, parse_players(PLAYERS), parse_training(TRAINING))
    import_all(conn, parse_players(PLAYERS), parse_training(TRAINING))
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 3


def test_reimport_refuses_over_app_sessions(conn):
    import_all(conn, parse_players(PLAYERS), parse_training(TRAINING))
    with conn:
        db.add_session(conn, "2026-12-22", "Winter", ["Archie Buck"], "app")
    with pytest.raises(RuntimeError):
        import_all(conn, parse_players(PLAYERS), parse_training(TRAINING))


def test_duplicate_session_rejected(conn):
    with conn:
        db.add_session(conn, "2026-12-22", "Winter", ["Archie Buck"], "app")
    with pytest.raises(Exception):
        with conn:
            db.add_session(conn, "2026-12-22", "Winter", ["Reece Smith"], "app")
