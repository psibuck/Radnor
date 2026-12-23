"""Phone-friendly pages for recording training.

    uvicorn web.app:app --reload          # local development
"""
import hashlib
import hmac
import logging
import os
import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from web import config, db
from web.sync import try_sync

log = logging.getLogger(__name__)
TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
TEMPLATES.env.filters["uk_date"] = lambda iso: date.fromisoformat(iso).strftime("%a %d/%m/%Y")


def _long_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%A} {d.day} {d:%B}" + ("" if d.year == date.today().year else f" {d.year}")


TEMPLATES.env.filters["long_date"] = _long_date
COOKIE = "radnor_auth"
SESSION_TYPES = ("Winter", "Summer")
RETRY_SECONDS = 300


def _token(passcode: str) -> str:
    # Changing the passcode invalidates every existing login.
    return hmac.new(passcode.encode(), b"radnor-auth-v1", hashlib.sha256).hexdigest()


def create_app(db_path=config.DB_PATH, sheet_factory=None, passcode=None,
               background_sync=True, secure_cookie=False) -> FastAPI:
    if sheet_factory is None:
        from web.sheet import Sheet
        sheet_factory = Sheet
    sync_lock = threading.Lock()   # one sheet write at a time, even with two coaches
    stop = threading.Event()
    state = {"last_error": None}   # shown on pages until a sync succeeds

    def connect() -> sqlite3.Connection:
        return db.connect(Path(db_path))

    def sync() -> str | None:
        with sync_lock:
            conn = connect()
            try:
                state["last_error"] = try_sync(conn, sheet_factory)
                return state["last_error"]
            finally:
                conn.close()

    def pending_count(conn) -> int:
        return len(db.unsynced_sessions(conn)) + len(db.unsynced_players(conn))

    def retry_loop():
        while not stop.wait(RETRY_SECONDS):
            conn = connect()
            try:
                pending = pending_count(conn)
            finally:
                conn.close()
            if pending:
                sync()

    @asynccontextmanager
    async def lifespan(_):
        if background_sync:
            threading.Thread(target=retry_loop, daemon=True).start()
        yield
        stop.set()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        if passcode and request.url.path != "/login":
            if not hmac.compare_digest(request.cookies.get(COOKIE, ""), _token(passcode)):
                return RedirectResponse("/login", status_code=303)
        return await call_next(request)

    def render(request, name, status=200, **ctx):
        ctx["no_passcode"] = not passcode
        ctx["sync_error"] = state["last_error"]
        return TEMPLATES.TemplateResponse(request, name, ctx, status_code=status)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        return render(request, "login.html")

    @app.post("/login")
    def login(request: Request, code: str = Form("")):
        if not passcode or not hmac.compare_digest(code.strip(), passcode):
            return render(request, "login.html", 401, error="Wrong passcode.")
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(COOKIE, _token(passcode), max_age=365 * 24 * 3600,
                        httponly=True, samesite="lax", secure=secure_cookie)
        return resp

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        conn = connect()
        try:
            return render(request, "sessions.html", pending=pending_count(conn),
                          timeline=db.timeline(conn, season_start=config.SEASON_START))
        finally:
            conn.close()

    @app.post("/sync")
    def sync_now():
        sync()
        return RedirectResponse("/", status_code=303)

    def session_form(request, conn, status=200, editing=None, **ctx):
        """The tick-names form, for a new session or for editing one."""
        ctx.setdefault("date", date.today().isoformat())
        ctx.setdefault("type", db.type_for_date(conn, ctx["date"]))
        ctx.setdefault("pick_day", False)
        ctx.setdefault("selected", set())
        ctx.setdefault("new_players", [])
        ctx.setdefault("skipped", False)
        ctx.setdefault("skip_reason", "")
        ctx["back_url"] = f"/sessions/{editing['id']}" if editing else "/"
        players = list(db.training_players(conn))
        if editing:  # keep anyone already in the session listed, whoever they are
            shown = {p["id"] for p in players}
            players += [p for p in conn.execute(
                "SELECT p.* FROM players p JOIN session_attendees a ON a.player_id = p.id"
                " WHERE a.session_id = ?", (editing["id"],)) if p["id"] not in shown]
        return render(request, "session_form.html", status, players=players, editing=editing,
                      types=SESSION_TYPES, today=date.today().isoformat(), **ctx)

    def resolve_names(conn, player_ids, new_names, join_date, keep_order=()):
        """Names for the sheet line. Names already in the session keep their
        place (so an edit changes the sheet as little as possible); ticked
        players follow alphabetically, then new players as typed."""
        ticked = {r["name"] for r in conn.execute(
            f"SELECT name FROM players WHERE id IN ({','.join('?' * len(player_ids))})",
            player_ids)} if player_ids else set()
        names = [n for n in keep_order if n in ticked]
        names += sorted(ticked - set(names))
        for n in new_names:
            existing = db.find_player(conn, n)
            if existing:
                name = existing["name"]
            else:
                db.add_new_player(conn, n, join_date)
                name = n
            if name not in names:
                names.append(name)
        return names

    def form_values(session_date, session_type, player, new_player, skipped, skip_reason):
        return dict(date=session_date, type=session_type, selected=set(player),
                    new_players=[" ".join(n.split()) for n in new_player if n.strip()],
                    skipped=bool(skipped), skip_reason=" ".join(skip_reason.split()))

    @app.get("/sessions/new", response_class=HTMLResponse)
    def new_session(request: Request, date_: str = Query("", alias="date")):
        """From a 'Session missing' row the day is given; otherwise it's a
        special session, so open the day picker straight away."""
        conn = connect()
        try:
            try:
                given = date.fromisoformat(date_).isoformat()
            except ValueError:
                return session_form(request, conn, pick_day=True)
            return session_form(request, conn, date=given)
        finally:
            conn.close()

    @app.post("/sessions")
    def create_session(request: Request,
                       session_date: str = Form(""), session_type: str = Form(""),
                       player: list[int] = Form([]), new_player: list[str] = Form([]),
                       skipped: str = Form(""), skip_reason: str = Form("")):
        values = form_values(session_date, session_type, player, new_player, skipped,
                             skip_reason)
        conn = connect()
        try:
            errors = validate(conn, session_date, session_type, player, values["new_players"],
                              skipped=values["skipped"], reason=values["skip_reason"])
            if errors:
                return session_form(request, conn, 400, errors=errors, **values)
            with conn:  # one transaction: all of it is saved, or none of it
                if values["skipped"]:
                    session_id = db.add_session(conn, session_date, session_type, [], "app",
                                                cancelled=True, reason=values["skip_reason"])
                else:
                    names = resolve_names(conn, player, values["new_players"], session_date)
                    session_id = db.add_session(conn, session_date, session_type, names, "app")
        finally:
            conn.close()
        sync()
        return RedirectResponse(f"/sessions/{session_id}?saved=1", status_code=303)

    @app.get("/sessions/{session_id}", response_class=HTMLResponse)
    def show_session(request: Request, session_id: int, saved: int = 0):
        conn = connect()
        try:
            s = db.get_session(conn, session_id)
            if not s:
                return render(request, "not_found.html", 404)
            older, newer = db.neighbours(conn, s) if not s["deleted_at"] else (None, None)
            return render(request, "session.html", s=s, names=db.session_names(conn, session_id),
                          saved=saved, older=older, newer=newer)
        finally:
            conn.close()

    def live_session(conn, session_id):
        s = db.get_session(conn, session_id)
        return s if s and not s["deleted_at"] else None

    @app.get("/sessions/{session_id}/edit", response_class=HTMLResponse)
    def edit_session(request: Request, session_id: int):
        conn = connect()
        try:
            s = live_session(conn, session_id)
            if not s:
                return render(request, "not_found.html", 404)
            return session_form(request, conn, editing=s, date=s["date"], type=s["type"],
                                selected=db.session_player_ids(conn, session_id),
                                skipped=bool(s["cancelled"]), skip_reason=s["skip_reason"] or "")
        finally:
            conn.close()

    @app.post("/sessions/{session_id}/edit")
    def save_edit(request: Request, session_id: int,
                  session_date: str = Form(""), session_type: str = Form(""),
                  player: list[int] = Form([]), new_player: list[str] = Form([]),
                  skipped: str = Form(""), skip_reason: str = Form("")):
        values = form_values(session_date, session_type, player, new_player, skipped,
                             skip_reason)
        conn = connect()
        try:
            s = live_session(conn, session_id)
            if not s:
                return render(request, "not_found.html", 404)
            errors = validate(conn, session_date, session_type, player, values["new_players"],
                              ignore_session=session_id, skipped=values["skipped"],
                              reason=values["skip_reason"])
            if errors:
                return session_form(request, conn, 400, editing=s, errors=errors, **values)
            with conn:
                if values["skipped"]:
                    db.update_session(conn, session_id, session_date, session_type, [],
                                      cancelled=True, reason=values["skip_reason"])
                else:
                    names = resolve_names(conn, player, values["new_players"], session_date,
                                          keep_order=db.session_names(conn, session_id))
                    db.update_session(conn, session_id, session_date, session_type, names)
        finally:
            conn.close()
        sync()
        return RedirectResponse(f"/sessions/{session_id}?saved=1", status_code=303)

    @app.post("/sessions/{session_id}/delete")
    def remove_session(session_id: int):
        conn = connect()
        try:
            with conn:
                db.delete_session(conn, session_id)
        finally:
            conn.close()
        sync()
        return RedirectResponse("/", status_code=303)

    return app


def validate(conn, session_date, session_type, player_ids, new_names,
             ignore_session=None, skipped=False, reason="") -> list[str]:
    errors = []
    try:
        d = date.fromisoformat(session_date)
        if d > date.today():
            errors.append("That date is in the future.")
    except ValueError:
        errors.append("Pick a date.")
        d = None
    if session_type not in SESSION_TYPES:
        errors.append("Pick Winter or Summer.")
    if skipped:
        if not reason:
            errors.append("Say why training didn't happen.")
        elif len(reason) > 200:
            errors.append("Keep the reason short (200 characters at most).")
        player_ids, new_names = [], []      # ignored for a skipped session
    elif not player_ids and not new_names:
        errors.append("Nobody's ticked. Tap the players who trained.")
    for n in new_names:
        if "," in n:
            errors.append(f"“{n}”: names can't contain commas.")
        elif len(n) < 3 or " " not in n:
            errors.append(f"“{n}”: please give a first and last name.")
    if player_ids:
        found = conn.execute(
            f"SELECT COUNT(*) FROM players WHERE id IN ({','.join('?' * len(player_ids))})",
            player_ids).fetchone()[0]
        if found != len(set(player_ids)):
            errors.append("Some players weren't recognised. Reload the page and try again.")
    if d and session_type in SESSION_TYPES and conn.execute(
            "SELECT 1 FROM sessions WHERE date = ? AND type = ? AND deleted_at IS NULL"
            " AND id IS NOT ?", (d.isoformat(), session_type, ignore_session)).fetchone():
        errors.append(f"There's already a {session_type} session on {d:%d/%m/%Y}.")
    return errors


def _app_from_env() -> FastAPI:
    logging.basicConfig(level=logging.INFO)
    passcode = os.environ.get("RADNOR_PASSCODE") or None
    if not passcode:
        log.warning("RADNOR_PASSCODE not set: the site is open to anyone who can reach it")
    return create_app(passcode=passcode,
                      secure_cookie=os.environ.get("RADNOR_SECURE_COOKIE") == "1")


app = _app_from_env()
