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

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from web import config, db
from web.sync import try_sync

log = logging.getLogger(__name__)
TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
TEMPLATES.env.filters["uk_date"] = lambda iso: date.fromisoformat(iso).strftime("%a %d/%m/%Y")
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
            return render(request, "sessions.html", sessions=db.list_sessions(conn),
                          pending=pending_count(conn))
        finally:
            conn.close()

    @app.post("/sync")
    def sync_now():
        sync()
        return RedirectResponse("/", status_code=303)

    def new_form(request, conn, status=200, **ctx):
        ctx.setdefault("date", date.today().isoformat())
        ctx.setdefault("type", db.last_session_type(conn))
        ctx.setdefault("selected", set())
        ctx.setdefault("new_players", [])
        return render(request, "new_session.html", status, players=db.training_players(conn),
                      types=SESSION_TYPES, today=date.today().isoformat(), **ctx)

    @app.get("/sessions/new", response_class=HTMLResponse)
    def new_session(request: Request):
        conn = connect()
        try:
            return new_form(request, conn)
        finally:
            conn.close()

    @app.post("/sessions")
    def create_session(request: Request,
                       session_date: str = Form(""), session_type: str = Form(""),
                       player: list[int] = Form([]), new_player: list[str] = Form([])):
        new_names = [" ".join(n.split()) for n in new_player if n.strip()]
        conn = connect()
        try:
            errors = validate(conn, session_date, session_type, player, new_names)
            if errors:
                return new_form(request, conn, 400, errors=errors, date=session_date,
                                type=session_type, selected=set(player), new_players=new_names)
            with conn:  # one transaction: all of it is saved, or none of it
                names = [r["name"] for r in conn.execute(
                    f"SELECT name FROM players WHERE id IN ({','.join('?' * len(player))})"
                    " ORDER BY name", player)] if player else []
                for n in new_names:
                    existing = db.find_player(conn, n)
                    if existing:
                        name = existing["name"]
                    else:
                        db.add_new_player(conn, n, session_date)
                        name = n
                    if name not in names:
                        names.append(name)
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
            return render(request, "session.html", s=s, names=db.session_names(conn, session_id),
                          saved=saved)
        finally:
            conn.close()

    return app


def validate(conn, session_date, session_type, player_ids, new_names) -> list[str]:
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
    if not player_ids and not new_names:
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
            "SELECT 1 FROM sessions WHERE date = ? AND type = ?",
            (d.isoformat(), session_type)).fetchone():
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
