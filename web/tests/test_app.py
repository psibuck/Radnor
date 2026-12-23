from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from web import db
from web.app import create_app
from web.sheet import TrainingRow


class FakeSheet:
    """Stands in for the Google Sheet, with real row numbers so updates and
    deletes behave like the Training tab. Set `fail = True` for an outage."""

    def __init__(self):
        self.rows = []          # [date, type, names, cancelled, reason]; row = index + 2
        self.players = {"Archie Buck", "Reece Smith"}
        self.fail = False
        self.writes = 0

    @property
    def training(self):
        return {(r[0], r[1]): r[2] for r in self.rows}

    def put(self, iso_date, type_, names, cancelled=False, reason=""):
        self.rows.append([iso_date, type_, list(names), cancelled, reason])

    def _check(self):
        if self.fail:
            raise ConnectionError("no signal")

    def player_names(self):
        self._check()
        return set(self.players)

    def add_player(self, name, team, join_date):
        self._check()
        self.players.add(name)

    def find_training(self, iso_date, type_):
        self._check()
        for i, r in enumerate(self.rows):
            if (r[0], r[1]) == (iso_date, type_):
                return TrainingRow(r[0], r[1], list(r[2]), r[3], i + 2, r[4])
        return None

    def append_training(self, iso_date, type_, names, cancelled=False, reason=""):
        self._check()
        self.writes += 1
        self.put(iso_date, type_, names, cancelled, reason)

    def update_training(self, row, iso_date, type_, names, cancelled=False, reason=""):
        self._check()
        self.writes += 1
        self.rows[row - 2] = [iso_date, type_, list(names), cancelled, reason]

    def delete_training(self, row):
        self._check()
        self.writes += 1
        del self.rows[row - 2]


TODAY = date.today().isoformat()


@pytest.fixture
def sheet():
    return FakeSheet()


@pytest.fixture
def setup(tmp_path, sheet):
    path = tmp_path / "t.db"
    conn = db.connect(path)
    with conn:
        db.get_or_create_player(conn, "Archie Buck", "Mens")
        db.get_or_create_player(conn, "Reece Smith", "Mens")
        db.get_or_create_player(conn, "Abigail Duff", "Ladies")
    app = create_app(db_path=path, sheet_factory=lambda: sheet, background_sync=False)
    return TestClient(app), conn


def ids(conn, *names):
    return [conn.execute("SELECT id FROM players WHERE name=?", (n,)).fetchone()[0] for n in names]


def save(client, **data):
    data.setdefault("session_date", TODAY)
    data.setdefault("session_type", "Winter")
    return client.post("/sessions", data=data, follow_redirects=False)


def test_form_lists_mens_not_ladies(setup):
    client, _ = setup
    page = client.get("/sessions/new").text
    assert "Archie Buck" in page and "Abigail Duff" not in page


def test_save_writes_db_and_sheet(setup, sheet):
    client, conn = setup
    r = save(client, player=ids(conn, "Reece Smith", "Archie Buck"))
    assert r.status_code == 303
    assert sheet.training[(TODAY, "Winter")] == ["Archie Buck", "Reece Smith"]
    s = conn.execute("SELECT * FROM sessions").fetchone()
    assert s["sheet_synced_at"] is not None
    assert "In the sheet" in client.get(r.headers["location"]).text


def test_new_player_added_to_both(setup, sheet):
    client, conn = setup
    save(client, player=ids(conn, "Archie Buck"), new_player=["  Joe   Bloggs ", ""])
    assert "Joe Bloggs" in sheet.players
    assert sheet.training[(TODAY, "Winter")] == ["Archie Buck", "Joe Bloggs"]
    p = db.find_player(conn, "joe bloggs")
    assert p["team"] == "Mens" and p["sheet_synced_at"]


def test_new_player_matching_existing_name_is_not_duplicated(setup, sheet):
    client, conn = setup
    save(client, new_player=["reece smith"])
    assert sheet.training[(TODAY, "Winter")] == ["Reece Smith"]
    assert conn.execute("SELECT COUNT(*) FROM players WHERE lower(name)='reece smith'").fetchone()[0] == 1


@pytest.mark.parametrize("data, message", [
    ({}, "Nobody"),
    ({"new_player": ["Joe"]}, "first and last name"),
    ({"new_player": ["Smith, Joe"]}, "commas"),
    ({"new_player": ["Joe Bloggs"], "session_date": (date.today() + timedelta(days=1)).isoformat()},
     "future"),
    ({"new_player": ["Joe Bloggs"], "session_type": "Spring"}, "Winter or Summer"),
    ({"player": [999]}, "recognised"),
])
def test_validation(setup, sheet, data, message):
    client, conn = setup
    r = save(client, **data)
    assert r.status_code == 400 and message in r.text
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    assert sheet.writes == 0


def test_rejected_form_keeps_ticks(setup):
    client, conn = setup
    archie = ids(conn, "Archie Buck")[0]
    r = save(client, player=[archie], new_player=["Joe"])
    assert f'value="{archie}" checked' in r.text and 'value="Joe"' in r.text


def test_duplicate_session_blocked(setup, sheet):
    client, conn = setup
    save(client, player=ids(conn, "Archie Buck"))
    r = save(client, player=ids(conn, "Reece Smith"))
    assert r.status_code == 400 and "already a Winter session" in r.text
    assert sheet.writes == 1


def test_outage_keeps_session_and_retries(setup, sheet):
    client, conn = setup
    sheet.fail = True
    r = save(client, player=ids(conn, "Archie Buck"), new_player=["Joe Bloggs"])
    assert r.status_code == 303
    page = client.get(r.headers["location"]).text
    assert "isn't up to date" in page and "Couldn&#39;t reach the sheet" in page
    assert "2 items saved here" in client.get("/").text
    sheet.fail = False
    client.post("/sync")
    assert sheet.training[(TODAY, "Winter")] == ["Archie Buck", "Joe Bloggs"]
    assert "Joe Bloggs" in sheet.players
    home = client.get("/").text
    assert "saved here" not in home and "Sheet sync problem" not in home


def test_retry_after_lost_reply_does_not_duplicate(setup, sheet):
    """The write reached the sheet but we never heard back: retry must not add a second row."""
    client, conn = setup
    with conn:
        db.add_session(conn, TODAY, "Winter", ["Archie Buck"], "app")
    sheet.put(TODAY, "Winter", ["Archie Buck"])
    client.post("/sync")
    assert sheet.writes == 0
    assert db.unsynced_sessions(conn) == []


def test_sheet_conflict_is_reported_not_overwritten(setup, sheet):
    client, conn = setup
    sheet.put(TODAY, "Winter", ["Someone Else"])
    with conn:
        db.add_session(conn, TODAY, "Winter", ["Archie Buck"], "app")
    client.post("/sync")
    assert sheet.training[(TODAY, "Winter")] == ["Someone Else"]
    assert "different Winter session" in client.get("/").text


def test_passcode_required(tmp_path, sheet):
    app = create_app(db_path=tmp_path / "t.db", sheet_factory=lambda: sheet,
                     passcode="secret", background_sync=False)
    client = TestClient(app)
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert client.post("/login", data={"code": "nope"}).status_code == 401
    assert client.post("/sessions", data={}, follow_redirects=False).status_code == 303
    client.post("/login", data={"code": "secret"})
    assert "Special session" in client.get("/").text


YESTERDAY = (date.today() - timedelta(days=1)).isoformat()


def session_id(conn):
    return conn.execute("SELECT max(id) FROM sessions").fetchone()[0]


def test_edit_updates_same_row_and_keeps_order(setup, sheet):
    client, conn = setup
    sheet.put("2026-01-01", "Winter", ["Other Row"])
    save(client, player=ids(conn, "Reece Smith"), new_player=["Joe Bloggs"])
    sid = session_id(conn)
    assert sheet.training[(TODAY, "Winter")] == ["Reece Smith", "Joe Bloggs"]
    page = client.get(f"/sessions/{sid}/edit").text
    assert "Edit training" in page and "Joe Bloggs" in page
    r = client.post(f"/sessions/{sid}/edit", follow_redirects=False, data={
        "session_date": TODAY, "session_type": "Winter",
        "player": ids(conn, "Joe Bloggs", "Archie Buck")})
    assert r.status_code == 303
    assert sheet.training[(TODAY, "Winter")] == ["Joe Bloggs", "Archie Buck"]
    assert len(sheet.rows) == 2 and sheet.rows[0][2] == ["Other Row"]


def test_edit_date_moves_row(setup, sheet):
    client, conn = setup
    save(client, player=ids(conn, "Archie Buck"))
    sid = session_id(conn)
    client.post(f"/sessions/{sid}/edit", data={
        "session_date": YESTERDAY, "session_type": "Winter", "player": ids(conn, "Archie Buck")})
    assert sheet.training == {(YESTERDAY, "Winter"): ["Archie Buck"]}


def test_edit_cannot_collide_with_another_session(setup, sheet):
    client, conn = setup
    save(client, player=ids(conn, "Archie Buck"), session_date=YESTERDAY)
    save(client, player=ids(conn, "Reece Smith"))
    r = client.post(f"/sessions/{session_id(conn)}/edit", data={
        "session_date": YESTERDAY, "session_type": "Winter", "player": ids(conn, "Reece Smith")})
    assert r.status_code == 400 and "already a Winter session" in r.text


def test_delete_removes_sheet_row_but_keeps_record(setup, sheet):
    client, conn = setup
    sheet.put("2026-01-01", "Winter", ["Other Row"])
    save(client, player=ids(conn, "Archie Buck"))
    sid = session_id(conn)
    client.post(f"/sessions/{sid}/delete")
    assert sheet.training == {("2026-01-01", "Winter"): ["Other Row"]}
    assert db.session_names(conn, sid) == ["Archie Buck"]       # nothing lost
    assert f"/sessions/{sid}" not in client.get("/").text
    assert "was deleted" in client.get(f"/sessions/{sid}").text
    # the date is free again
    assert save(client, player=ids(conn, "Reece Smith")).status_code == 303
    assert sheet.training[(TODAY, "Winter")] == ["Reece Smith"]


def test_edits_during_outage_are_pushed_once_back(setup, sheet):
    client, conn = setup
    save(client, player=ids(conn, "Archie Buck"))
    sid = session_id(conn)
    sheet.fail = True
    client.post(f"/sessions/{sid}/edit", data={
        "session_date": TODAY, "session_type": "Winter",
        "player": ids(conn, "Archie Buck", "Reece Smith")})
    assert "isn't up to date" in client.get(f"/sessions/{sid}").text
    sheet.fail = False
    client.post("/sync")
    assert sheet.training == {(TODAY, "Winter"): ["Archie Buck", "Reece Smith"]}
    assert "In the sheet" in client.get(f"/sessions/{sid}").text


def test_edit_made_while_syncing_is_not_lost(setup, sheet):
    """An edit lands between reading the session and marking it synced."""
    client, conn = setup
    save(client, player=ids(conn, "Archie Buck"))
    sid = session_id(conn)
    original = sheet.update_training

    path = Path(conn.execute("PRAGMA database_list").fetchone()[2])

    def update_then_edit(*args):   # runs in the server's thread: own connection
        original(*args)
        other = db.connect(path)
        with other:
            db.update_session(other, sid, TODAY, "Winter", ["Reece Smith"])
        other.close()
    sheet.update_training = update_then_edit
    with conn:
        db.update_session(conn, sid, TODAY, "Winter", ["Archie Buck", "Reece Smith"])
    client.post("/sync")
    assert db.unsynced_sessions(conn)            # still behind: second edit pending
    sheet.update_training = original
    client.post("/sync")
    assert sheet.training == {(TODAY, "Winter"): ["Reece Smith"]}
    assert not db.unsynced_sessions(conn)


def test_one_bad_session_does_not_block_others(setup, sheet):
    client, conn = setup
    sheet.put(YESTERDAY, "Winter", ["Someone Else"])
    with conn:
        db.add_session(conn, YESTERDAY, "Winter", ["Archie Buck"], "app")
    save(client, player=ids(conn, "Reece Smith"))
    assert sheet.training[(TODAY, "Winter")] == ["Reece Smith"]
    assert "different Winter session" in client.get("/").text


def test_skipped_session_written_as_no_training_with_reason(setup, sheet):
    client, conn = setup
    r = save(client, skipped="1", skip_reason="  Pitch   frozen ", player=ids(conn, "Archie Buck"))
    assert r.status_code == 303
    assert sheet.rows == [[TODAY, "Winter", [], True, "Pitch frozen"]]
    page = client.get(r.headers["location"]).text
    assert "No training" in page and "Pitch frozen" in page
    assert "No training · Pitch frozen" in client.get("/").text


def test_skip_needs_a_reason(setup, sheet):
    client, conn = setup
    r = save(client, skipped="1", skip_reason=" ")
    assert r.status_code == 400 and "Say why" in r.text and sheet.writes == 0


def test_skipped_session_can_become_a_real_one(setup, sheet):
    client, conn = setup
    save(client, skipped="1", skip_reason="Weather")
    sid = session_id(conn)
    page = client.get(f"/sessions/{sid}/edit").text
    assert 'id="skipped" checked' in page and 'value="Weather"' in page
    client.post(f"/sessions/{sid}/edit", data={
        "session_date": TODAY, "session_type": "Winter", "player": ids(conn, "Archie Buck")})
    assert sheet.rows == [[TODAY, "Winter", ["Archie Buck"], False, ""]]


def test_timeline_marks_past_tuesdays_without_a_session(setup):
    _, conn = setup
    with conn:
        db.add_session(conn, "2026-12-01", "Winter", ["Archie Buck"], "app")      # Tue
        db.add_session(conn, "2026-12-10", "Winter", ["Archie Buck"], "app")      # Thu, special
        db.add_session(conn, "2026-12-15", "Winter", [], "app", cancelled=True, reason="Snow")
        gone = db.add_session(conn, "2026-12-22", "Winter", ["Archie Buck"], "app")
        db.delete_session(conn, gone)
    entries = db.timeline(conn, today=date(2026, 12, 23))
    assert [(e["date"], e["session"] is not None) for e in entries] == [
        ("2026-12-22", False),    # deleted, so missing again
        ("2026-12-15", True),     # skipped counts as accounted for
        ("2026-12-10", True),     # special session shown in date order
        ("2026-12-08", False),
        ("2026-12-01", True),
    ]


def test_timeline_stops_at_today(setup):
    _, conn = setup
    with conn:
        db.add_session(conn, "2026-12-01", "Winter", ["Archie Buck"], "app")
    dates = [e["date"] for e in db.timeline(conn, today=date(2026, 12, 15))]
    assert dates == ["2026-12-15", "2026-12-08", "2026-12-01"]    # today's Tuesday included
    dates = [e["date"] for e in db.timeline(conn, today=date(2026, 12, 14))]
    assert dates == ["2026-12-08", "2026-12-01"]


def test_timeline_season_start_override(setup):
    _, conn = setup
    with conn:
        db.add_session(conn, "2026-12-15", "Winter", ["Archie Buck"], "app")
    dates = [e["date"] for e in db.timeline(conn, today=date(2026, 12, 15), season_start="2026-12-03")]
    assert dates == ["2026-12-15", "2026-12-08"]


def test_missing_row_opens_form_on_that_day(setup):
    client, conn = setup
    with conn:
        db.add_session(conn, YESTERDAY, "Summer", ["Archie Buck"], "app")
    last_tuesday = date.today() - timedelta(days=(date.today().weekday() - 1) % 7)
    home = client.get("/").text
    if last_tuesday.isoformat() != YESTERDAY:
        assert f'href="/sessions/new?date={last_tuesday.isoformat()}"' in home
    page = client.get(f"/sessions/new?date={last_tuesday.isoformat()}").text
    assert f'value="{last_tuesday.isoformat()}"' in page and "|| $(" in page
    assert "false ||" in page                      # day picker starts closed
    assert 'href="/" id="back"' in page


def test_special_session_opens_day_picker(setup):
    client, _ = setup
    page = client.get("/sessions/new").text
    assert f'value="{TODAY}"' in page and "true ||" in page
    assert "+ Special session" in client.get("/").text


def test_older_and_newer_links(setup):
    client, conn = setup
    with conn:
        a = db.add_session(conn, "2026-12-01", "Winter", ["Archie Buck"], "app")
        b = db.add_session(conn, "2026-12-08", "Winter", ["Archie Buck"], "app")
        c = db.add_session(conn, "2026-12-15", "Winter", ["Archie Buck"], "app")
        db.delete_session(conn, b)
    page = client.get(f"/sessions/{a}").text
    assert f'href="/sessions/{c}" id="newer"' in page and 'id="older"' not in page
    page = client.get(f"/sessions/{c}").text
    assert f'href="/sessions/{a}" id="older"' in page and 'id="newer"' not in page
