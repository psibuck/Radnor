from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from web import db
from web.app import create_app


class FakeSheet:
    """Stands in for the Google Sheet. Set `fail = True` to simulate an outage."""

    def __init__(self):
        self.training = {}      # (date, type) -> names
        self.players = {"Archie Buck", "Reece Smith"}
        self.fail = False
        self.writes = 0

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
        return self.training.get((iso_date, type_))

    def append_training(self, iso_date, type_, names):
        self._check()
        self.writes += 1
        self.training[(iso_date, type_)] = list(names)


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
    assert "not yet in the sheet" in page and "Couldn&#39;t reach the sheet" in page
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
    sheet.training[(TODAY, "Winter")] = ["Archie Buck"]
    client.post("/sync")
    assert sheet.writes == 0
    assert db.unsynced_sessions(conn) == []


def test_sheet_conflict_is_reported_not_overwritten(setup, sheet):
    client, conn = setup
    sheet.training[(TODAY, "Winter")] = ["Someone Else"]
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
    assert "Record training" in client.get("/").text
