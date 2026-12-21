"""The web app: German pages, own login, CSRF token on every write, strict CSP."""

from __future__ import annotations

import ipaddress
import json
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config, orders, plan, sc, store, strategy

HERE = Path(__file__).parent
CSP = ("default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; font-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cache-Control": "no-store",
}
COOKIE = "momentum_session"
SESSION_SECONDS = 8 * 3600
MAX_FAILURES, LOCKOUT = 5, 60
MAX_BODY = 4096


@dataclass
class Session:
    token: str
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    expires: float = field(default_factory=lambda: time.time() + SESSION_SECONDS)
    flash: str = ""
    error: bool = False

    def say(self, text: str, error: bool = False) -> None:
        self.flash, self.error = text, error


class Job:
    """One background job at a time (ranking about 5 minutes, depot comparison)."""

    def __init__(self) -> None:
        self.running = False
        self.progress = ""
        self.message = ""
        self.mutex = threading.Lock()
        self.thread: threading.Thread | None = None

    def start(self, work: Callable[[Callable[[str], None]], None]) -> bool:
        with self.mutex:
            if self.running:
                return False
            self.running, self.progress, self.message = True, "Start", ""

        def run() -> None:
            try:
                with store.locked("plan"):
                    work(self.note)
            except (sc.ScError, strategy.MarketError, OSError, ValueError, KeyError) as error:
                self.message = str(error)
                store.log("Plan", "Plan berechnen", f"fehlgeschlagen: {error}")
            finally:
                self.running = False

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        return True

    def note(self, text: str) -> None:
        self.progress = text


def _allowed(address: str, networks: list[str]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in ipaddress.ip_network(n) for n in networks)


async def _form(request: Request) -> dict[str, str]:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise HTTPException(413)
    return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}


def create_app() -> FastAPI:  # noqa: C901 - one function holding the routes; each route is small
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["eur"] = lambda v: f"{v:,.2f} €".translate(str.maketrans(",.", ".,"))
    templates.env.filters["when"] = lambda v: datetime.fromisoformat(v).strftime("%d.%m.%Y %H:%M")
    templates.env.filters["pct"] = lambda v: f"{v * 100:.1f} %".replace(".", ",")
    templates.env.filters["pretty"] = lambda v: json.dumps(v, indent=2, ensure_ascii=False)
    templates.env.filters["plain"] = lambda v: "null" if v is None else (
        v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    sessions: dict[str, Session] = {}
    previews: dict[str, orders.Preview] = {}
    login, job = sc.Login(), Job()
    failures = {"count": 0, "until": 0.0}
    app.state.job, app.state.login, app.state.previews = job, login, previews

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        client = request.client.host if request.client else ""
        if not _allowed(client, config.load()["allowed_networks"]):
            return PlainTextResponse("Zugriff nur aus dem Heimnetz.", status_code=403)
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    def current(request: Request) -> Session:
        session = sessions.get(request.cookies.get(COOKIE, ""))
        if session is None or session.expires < time.time():
            raise HTTPException(303, headers={"Location": "/anmelden-app"})
        return session

    async def writing(request: Request) -> tuple[Session, dict[str, str]]:
        session = current(request)
        form = await _form(request)
        if not secrets.compare_digest(form.get("csrf", "").encode(), session.csrf.encode()):
            raise HTTPException(403, "Ungültiges Formular - Seite neu laden.")
        return session, form

    def page(request: Request, session: Session, name: str, **values: Any) -> HTMLResponse:
        flash, error, session.flash = session.flash, session.error, ""
        return templates.TemplateResponse(request, name, values | {
            "csrf": session.csrf, "flash": flash, "flash_error": error, "read_only": config.load()["read_only"]})

    def back(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    @app.get("/anmelden-app", response_class=HTMLResponse)
    def app_login_page(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "app_login.html", {"title": "App-Anmeldung", "flash": ""})

    @app.post("/anmelden-app")
    async def app_login(request: Request) -> Response:
        form = await _form(request)
        cfg = config.load()
        if failures["until"] > time.time():
            message = "Zu viele Fehlversuche - bitte eine Minute warten."
        elif config.check_password(form.get("password", ""), cfg["password_hash"]):
            failures["count"] = 0
            for token in [t for t, s in sessions.items() if s.expires < time.time()]:
                del sessions[token]
            token = secrets.token_urlsafe(32)
            sessions[token] = Session(token)
            store.log("App-Anmeldung", "Passwort", "ok")
            response = back("/")
            response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=SESSION_SECONDS,
                                secure=bool(cfg["secure_cookie"]))
            return response
        else:
            failures["count"] += 1
            if failures["count"] >= MAX_FAILURES:
                failures["count"], failures["until"] = 0, time.time() + LOCKOUT
            store.log("App-Anmeldung", "Passwort", "abgelehnt")
            message = "Falsches Passwort."
        return templates.TemplateResponse(request, "app_login.html",
                                          {"title": "App-Anmeldung", "flash": message}, status_code=401)

    @app.post("/abmelden-app")
    async def app_logout(request: Request) -> Response:
        session, _ = await writing(request)
        sessions.pop(session.token, None)
        return back("/anmelden-app")

    @app.get("/", response_class=HTMLResponse)
    def status(request: Request) -> HTMLResponse:
        session = current(request)
        state = store.load_state()
        return page(request, session, "status.html", title="Status", scalable=sc.session(), state=state,
                    plan=store.load_plan(), blocked=plan.blocked_orders(state))

    @app.get("/scalable", response_class=HTMLResponse)
    def scalable_page(request: Request) -> HTMLResponse:
        session = current(request)
        status_now = login.status()
        return page(request, session, "scalable.html", title="Bei Scalable anmelden", login=status_now,
                    prompt=login.prompt(), login_error=login.error() if status_now == "failed" else "",
                    scalable=None if status_now == "waiting" else sc.session())

    @app.post("/scalable")
    async def scalable_login(request: Request) -> Response:
        session, _ = await writing(request)
        try:
            await run_in_threadpool(login.start, config.load()["read_only"])
        except OSError:
            session.say("Die Scalable CLI (sc) ist nicht installiert.", True)
        return back("/scalable")

    @app.get("/plan", response_class=HTMLResponse)
    def plan_page(request: Request) -> HTMLResponse:
        session = current(request)
        state = store.load_state()
        return page(request, session, "plan.html", title="Plan", plan=store.load_plan(), job=job,
                    blocked=plan.blocked_orders(state), fresh=plan.fresh(store.load_plan() or {}))

    @app.post("/plan/neu")
    async def plan_new(request: Request) -> Response:
        session, _ = await writing(request)
        cfg = config.load()

        def work(note: Callable[[str], None]) -> None:
            plan.compute(cfg, note)

        if job.start(work):
            previews.clear()
        else:
            session.say("Es läuft schon eine Berechnung.", True)
        return back("/plan")

    @app.post("/plan/abgleichen")
    async def plan_reconcile(request: Request) -> Response:
        session, _ = await writing(request)
        cfg = config.load()

        def work(note: Callable[[str], None]) -> None:
            current_plan = store.load_plan()
            if current_plan:
                store.save_plan(plan.reconcile(cfg, current_plan, note))

        if job.start(work):
            previews.clear()
        else:
            session.say("Es läuft schon eine Berechnung.", True)
        return back("/plan")

    @app.post("/plan/isin")
    async def plan_isin(request: Request) -> Response:
        session, form = await writing(request)
        ticker, isin = form.get("ticker", ""), form.get("isin", "").strip().upper()
        known = {t["ticker"] for t in (store.load_plan() or {}).get("targets", [])}
        if ticker not in known or not plan.valid_isin(isin):
            session.say("Das ist keine gültige ISIN.", True)
        else:
            with store.locked():
                state = store.load_state()
                state["isins"][ticker] = isin
                store.save_state(state)
            store.log("ISIN gesetzt", ticker, isin)
            session.say(f"ISIN für {ticker} gespeichert - jetzt „Mit Depot abgleichen“.")
        return back("/plan")

    def order_allowed(session: Session) -> bool:
        if config.load()["read_only"]:
            session.say("Nur-Lese-Modus: keine Orders.", True)
        elif job.running:
            session.say("Erst die laufende Berechnung abwarten.", True)
        else:
            return True
        return False

    @app.post("/order/vorschau")
    async def order_preview(request: Request) -> Response:
        session, form = await writing(request)
        if order_allowed(session):
            try:
                order = orders.find(form.get("isin", ""), form.get("side", ""))
                key = await run_in_threadpool(orders.preview, session.token, order, previews)
                return back(f"/order/{key}")
            except orders.OrderError as error:
                session.say(str(error), True)
        return back("/plan")

    @app.get("/order/{key}", response_class=HTMLResponse)
    def order_page(request: Request, key: str) -> Response:
        session = current(request)
        found = previews.get(key)
        if found is None or found.session != session.token or config.load()["read_only"]:
            session.say("Keine gültige Vorschau - bitte neu anfordern.", True)
            return back("/plan")
        sections = (found.data.get("presentation") or {}).get("sections") or {}
        order_keys = (found.data.get("presentation") or {}).get("section_order") or list(sections)
        return page(request, session, "order.html", title="Order-Vorschau", preview=found,
                    sections=[sections[k] for k in order_keys if k in sections],
                    seconds=max(0, int(found.expires - time.time())))

    @app.post("/order/bestaetigen")
    async def order_confirm(request: Request) -> Response:
        session, form = await writing(request)
        if order_allowed(session):
            try:
                status = await run_in_threadpool(orders.confirm, session.token, form.get("key", ""),
                                                 form.get("ack") == "ja", previews)
                if status == "unclear":
                    session.say("Ergebnis UNKLAR - bitte in der Scalable-App prüfen. Nicht erneut ausführen!", True)
                else:
                    session.say("Order an Scalable übermittelt.")
            except orders.OrderError as error:
                session.say(str(error), True)
        return back("/plan")

    @app.post("/order/verwerfen")
    async def order_discard(request: Request) -> Response:
        session, form = await writing(request)
        orders.discard(session.token, form.get("key", ""), previews)
        session.say("Vorschau verworfen - nichts wurde ausgeführt.")
        return back("/plan")

    @app.post("/order/geprueft")
    async def order_checked(request: Request) -> Response:
        session, form = await writing(request)
        try:
            orders.acknowledge(form.get("isin", ""), {"ja": True, "nein": False}.get(form.get("executed", "")))
            session.say("Vermerkt. Jetzt „Mit Depot abgleichen“.")
        except orders.OrderError as error:
            session.say(str(error), True)
        return back("/plan")

    @app.get("/depot", response_class=HTMLResponse)
    def depot(request: Request) -> HTMLResponse:
        session = current(request)
        managed: list[dict[str, Any]] = []
        others: list[dict[str, Any]] = []
        problem = ""
        try:
            held = plan.holdings()
            own = plan.bot_positions(store.load_state(), held)
            managed = [{"isin": i, **p} for i, p in own.items()]
            for isin, position in held.items():
                rest = position["qty"] - (own[isin]["qty"] if isin in own else 0)
                if rest > 0:
                    others.append({"isin": isin, "name": position["name"], "qty": rest,
                                   "value": position["value"] * float(rest / position["qty"])})
        except sc.ScError as error:
            problem = str(error)
        return page(request, session, "depot.html", title="Depot", managed=managed, others=others, problem=problem)

    @app.get("/protokoll", response_class=HTMLResponse)
    def protocol(request: Request) -> HTMLResponse:
        session = current(request)
        return page(request, session, "protocol.html", title="Protokoll", entries=store.protocol())

    return app
