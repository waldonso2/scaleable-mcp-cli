"""The web app: German pages, own login, CSRF token on every write, strict CSP, known host names only."""

from __future__ import annotations

import ipaddress
import json
import os
import secrets
import ssl
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import (
    config,
    crypto,
    guard,
    ledger,
    models_web,
    orders,
    plan,
    profiles,
    sandbox,
    sc,
    store,
    strategy,
    tls,
)

HERE = Path(__file__).parent
CSP = ("default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; font-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cache-Control": "no-store",
}
COOKIE = "momentum_session"
IDLE_SECONDS, SESSION_SECONDS = 30 * 60, 12 * 3600
FLAGS = {"fractional_sells": "Teilverkäufe in Bruchstücken (Käufe gehen nur in ganzen Stücken)"}
REAUTH_SECONDS = 10 * 60  # older logins repeat the password before the Scalable login or the passphrase
MAX_BODY = 4096


@dataclass
class Session:
    token: str
    generation: int  # of the app password: a new password ends every session
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    created: float = field(default_factory=time.time)
    seen: float = field(default_factory=time.time)
    checked: float = field(default_factory=time.time)  # password last typed
    flash: str = ""
    error: bool = False

    def say(self, text: str, error: bool = False) -> None:
        self.flash, self.error = text, error

    def alive(self) -> bool:
        now = time.time()
        return (now - self.seen < IDLE_SECONDS and now - self.created < SESSION_SECONDS
                and self.generation == store.auth()["generation"])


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
            except (sc.ScError, strategy.MarketError, crypto.Locked, OSError, ValueError, KeyError) as error:
                self.message = str(error)
                store.log("Plan", "Berechnung", f"fehlgeschlagen: {error}")
            finally:
                self.running = False

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        return True

    def note(self, text: str) -> None:
        self.progress = text


def _number(text: str, lowest: float, highest: float) -> float | None:
    try:
        value = float(text.strip().replace(",", "."))
    except ValueError:
        return None
    return value if lowest <= value <= highest else None


def _allowed(address: str, networks: list[str]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in ipaddress.ip_network(n) for n in networks)


def _cross_site(request: Request) -> bool:
    return request.headers.get("sec-fetch-site") == "cross-site"


def ca_file() -> Path:
    return Path(os.environ.get("MOMENTUM_TLS_CA") or config.data_dir() / "tls" / "ca.pem")


async def _form(request: Request, limit: int = MAX_BODY) -> dict[str, str]:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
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
    throttle = guard.Throttle()
    app.state.job, app.state.login, app.state.previews, app.state.sessions = job, login, previews, sessions

    @app.middleware("http")
    async def gate(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        client = request.client.host if request.client else ""
        cfg = config.load()
        if not _allowed(client, cfg["allowed_networks"]):
            return PlainTextResponse("Zugriff nur aus dem Heimnetz.", status_code=403, headers=HEADERS)
        if not guard.known_host(request.headers.get("host", ""), cfg):
            return PlainTextResponse("Unbekannter Name - bitte die IP-Adresse benutzen (oder allowed_hosts).",
                                     status_code=400, headers=HEADERS)
        if request.method == "POST" and _cross_site(request):
            return PlainTextResponse("Anfrage von einer anderen Website abgelehnt.", status_code=403,
                                     headers=HEADERS)
        response = await call_next(request)
        response.headers.update(HEADERS)
        if cfg["tls"]:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.exception_handler(crypto.Locked)
    def locked_data(request: Request, error: Exception) -> Response:
        return back("/sicherheit")

    def current(request: Request) -> Session:
        session = sessions.get(request.cookies.get(COOKIE, ""))
        if session is None or not session.alive():
            raise HTTPException(303, headers={"Location": "/anmelden-app"})
        session.seen = time.time()
        return session

    def password_right(request: Request, password: str) -> bool | None:
        """None: too many wrong attempts."""
        with throttle.attempt(request.client.host if request.client else "") as attempt:
            if not attempt:
                return None
            attempt[0] = config.check_password(password, store.auth()["password_hash"])
            return attempt[0]

    async def confirmed(request: Request, session: Session, form: dict[str, str]) -> bool:
        if time.time() - session.checked < REAUTH_SECONDS:
            return True
        right = await run_in_threadpool(password_right, request, form.get("password", ""))
        if right:
            session.checked = time.time()
            return True
        session.say("Bitte das App-Passwort eingeben." if right is False else
                    "Zu viele Fehlversuche - bitte 15 Minuten warten.", True)
        return False

    def reauth(session: Session) -> bool:
        return time.time() - session.checked >= REAUTH_SECONDS

    async def writing(request: Request, limit: int = MAX_BODY) -> tuple[Session, dict[str, str]]:
        session = current(request)
        form = await _form(request, limit)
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
        right = await run_in_threadpool(password_right, request, form.get("password", ""))
        if right:
            for token in [t for t, s in sessions.items() if not s.alive()]:
                del sessions[token]
            token = secrets.token_urlsafe(32)
            sessions[token] = Session(token, store.auth()["generation"])
            store.log("App-Anmeldung", "Passwort", "ok")
            response = back("/")
            response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=SESSION_SECONDS,
                                secure=bool(cfg["tls"] or cfg["secure_cookie"]))
            return response
        if right is None:
            message = "Zu viele Fehlversuche - bitte 15 Minuten warten."
        else:
            store.log("App-Anmeldung", "Passwort", "abgelehnt")
            message = "Falsches Passwort."
        return templates.TemplateResponse(request, "app_login.html",
                                          {"title": "App-Anmeldung", "flash": message}, status_code=401)

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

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
                    plan=store.load_plan(), blocked=ledger.blocked_orders(state), cfg=plan.params())

    @app.get("/scalable", response_class=HTMLResponse)
    def scalable_page(request: Request) -> HTMLResponse:
        session = current(request)
        status_now = login.status()
        return page(request, session, "scalable.html", title="Scalable-Anmeldung", login=status_now,
                    prompt=login.prompt(), login_error=login.error() if status_now == "failed" else "",
                    reauth=reauth(session),
                    scalable=None if status_now == "waiting" else sc.session())

    @app.post("/scalable")
    async def scalable_login(request: Request) -> Response:
        session, form = await writing(request)
        if not await confirmed(request, session, form):
            return back("/scalable")
        try:
            await run_in_threadpool(login.start, config.load()["read_only"])
        except OSError:
            session.say("Die Scalable CLI (sc) ist nicht installiert.", True)
        return back("/scalable")

    @app.get("/plan", response_class=HTMLResponse)
    def plan_page(request: Request) -> HTMLResponse:
        session = current(request)
        state = store.load_state()
        return page(request, session, "plan.html", title="Plan", plan=store.load_plan(), job=job, stops=state["stops"],
                    portfolios=state["portfolios"], portfolio=state["portfolio"],
                    models=profiles.every(),
                    cfg=plan.params(),
                    blocked=ledger.blocked_orders(state), fresh=plan.fresh(store.load_plan() or {}))

    @app.post("/plan/neu")
    async def plan_new(request: Request) -> Response:
        session, form = await writing(request)
        cfg = plan.params()

        def work(note: Callable[[str], None]) -> None:
            plan.compute(cfg, note, form.get("force") == "ja")

        if job.start(work):
            previews.clear()
        else:
            session.say("Es läuft schon eine Berechnung.", True)
        return back("/plan")

    @app.post("/plan/abgleichen")
    async def plan_reconcile(request: Request) -> Response:
        session, _ = await writing(request)
        cfg = plan.params()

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

    def presentation(found: orders.Preview) -> list[Any]:
        shown = found.data.get("presentation") or {}
        sections = shown.get("sections") or {}
        return [sections[k] for k in shown.get("section_order") or list(sections) if k in sections]

    @app.post("/order/sammel-vorschau")
    async def batch_preview(request: Request) -> Response:
        session, form = await writing(request)
        if not order_allowed(session):
            return back("/plan")
        ticked = {name[2:] for name in form if name.startswith("o:")}
        selected = [(o["side"], o["isin"]) for o in (store.load_plan() or {}).get("orders") or []
                    if f"{o['side']}:{o['isin']}" in ticked]
        if not selected:
            session.say("Keine Order angehakt.", True)
            return back("/plan")
        problems = await run_in_threadpool(orders.preview_batch, session.token, selected, previews)
        if problems:
            session.say(" · ".join(problems), True)
        return back("/orders/freigabe")

    @app.get("/orders/freigabe", response_class=HTMLResponse)
    def batch_page(request: Request) -> Response:
        session = current(request)
        found = [p for p in previews.values() if p.session == session.token and p.expires > time.time()]
        if not found or config.load()["read_only"]:
            return back("/plan")  # keeps the message why there is nothing
        return page(request, session, "batch.html", title="Orders freigeben",
                    previews=[(p, presentation(p)) for p in found],
                    seconds=max(0, int(min(p.expires for p in found) - time.time())))

    @app.post("/order/sammel-bestaetigen")
    async def batch_confirm(request: Request) -> Response:
        session, form = await writing(request)
        if not order_allowed(session):
            return back("/plan")
        keys = [k for k, p in list(previews.items())
                if p.session == session.token and (form.get("all") == "ja" or form.get(f"k:{k}") == "ja")]
        if not keys:
            session.say("Nichts angehakt - es wurde nichts ausgeführt.", True)
            return back("/orders/freigabe")
        acknowledged = {k for k in keys if form.get(f"ack:{k}") == "ja"}
        try:
            sent, problem = await run_in_threadpool(orders.confirm_batch, session.token, keys, acknowledged, previews)
        except orders.OrderError as error:
            session.say(str(error), True)
            return back("/orders/freigabe")
        if problem:
            previews.clear()
            session.say(f"{sent} von {len(keys)} übermittelt, dann abgebrochen. {problem}", True)
        else:
            session.say(f"{sent} Orders an Scalable übermittelt.")
        return back("/plan")

    @app.get("/order/{key}", response_class=HTMLResponse)
    def order_page(request: Request, key: str) -> Response:
        session = current(request)
        found = previews.get(key)
        if found is None or found.session != session.token or config.load()["read_only"]:
            session.say("Keine gültige Vorschau - bitte neu anfordern.", True)
            return back("/plan")
        return page(request, session, "order.html", title="Order-Vorschau", preview=found, sections=presentation(found),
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

    def outdate_plan() -> None:
        """The order list no longer fits: it must be computed or compared again."""
        previews.clear()
        current_plan = store.load_plan()
        if current_plan:
            store.save_plan(current_plan | {"orders": None, "reconciled": None})

    def model_changed(switched: bool) -> None:
        """The plan was made with other rules. Switching also starts the schedule and the stops afresh."""
        previews.clear()
        store.save_plan({})
        with store.locked():
            state = store.load_state()
            state["stops"] = {}
            if switched:
                state["rebalanced"] = None
            store.save_state(state)

    models_web.register(app, models_web.Web(current, writing, page, back, lambda: job.running, model_changed))

    @app.get("/einstellungen", response_class=HTMLResponse)
    def settings_page(request: Request) -> HTMLResponse:
        session = current(request)
        cfg = plan.params()
        state = store.load_state()
        return page(request, session, "settings.html", title="Einstellungen", flags=FLAGS, cfg=cfg,
                    cash=float(ledger.cash(state, cfg)), scalable=sc.session(),
                    portfolios=state["portfolios"], portfolio=state["portfolio"])

    @app.post("/einstellungen/depots")
    async def portfolios_load(request: Request) -> Response:
        session, _ = await writing(request)

        def no_wait(seconds: float) -> None:  # a page must not hang on the rate limit
            raise sc.ScError("paused", f"Scalable hat das Abfragelimit gemeldet - bitte in {int(seconds)} s erneut.")

        try:
            await run_in_threadpool(plan.load_portfolios, no_wait)
        except sc.ScError as error:
            session.say(str(error), True)
        return back("/einstellungen")

    @app.post("/einstellungen/depot")
    async def portfolio_choose(request: Request) -> Response:
        session, form = await writing(request)
        if job.running:
            session.say("Erst die laufende Berechnung abwarten.", True)
            return back("/einstellungen")
        try:
            plan.choose_portfolio(form.get("portfolio", ""))
        except ValueError as error:
            session.say(str(error), True)
        else:
            outdate_plan()
            session.say("Depot gewählt - jetzt unter Plan „Mit Depot abgleichen“.")
        return back("/einstellungen")

    @app.post("/einstellungen")
    async def settings_save(request: Request) -> Response:
        session, form = await writing(request)
        if job.running:
            session.say("Erst die laufende Berechnung abwarten.", True)
        else:
            values = {key: form.get(key) == "ja" for key in FLAGS}
            store.save_settings(values)
            outdate_plan()
            store.log("Einstellungen", "gespeichert", json.dumps(values))
            session.say("Gespeichert.")
        return back("/einstellungen")

    @app.post("/einstellungen/kapital")
    async def capital(request: Request) -> Response:
        session, form = await writing(request)
        amount = _number(form.get("amount", ""), -10_000_000, 10_000_000)
        if not amount:
            session.say("Bitte einen Betrag eingeben, zum Beispiel 500 oder -250.", True)
        elif job.running:
            session.say("Erst die laufende Berechnung abwarten.", True)
        else:
            ledger.add_capital(plan.params(), Decimal(str(round(amount, 2))))
            outdate_plan()
            session.say("Vermerkt. Jetzt unter Plan „Mit Depot abgleichen“.")
        return back("/einstellungen")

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

    @app.get("/sicherheit", response_class=HTMLResponse)
    def security(request: Request) -> HTMLResponse:
        session = current(request)
        cfg = config.load()
        ca = tls.describe(ca_file()) if cfg["tls"] else ""
        return page(request, session, "security.html", title="Sicherheit", locked=crypto.locked(),
                    passphrase=crypto.passphrase_set(), landlock=sandbox.supported(), tls_on=cfg["tls"],
                    openssl=ssl.OPENSSL_VERSION, post_quantum=ssl.OPENSSL_VERSION_INFO >= (3, 5), ca=ca,
                    reauth=reauth(session))

    @app.get("/ca.crt")
    def ca_certificate(request: Request) -> Response:
        current(request)
        path = ca_file()
        if not path.is_file():
            raise HTTPException(404)
        return Response(path.read_bytes(), media_type="application/x-x509-ca-cert",
                        headers={"Content-Disposition": 'attachment; filename="momentum-ca.crt"'})

    @app.post("/sicherheit/entsperren")
    async def unlock(request: Request) -> Response:
        session, form = await writing(request)

        def attempt() -> bool | None:
            with throttle.attempt(request.client.host if request.client else "") as state:
                if not state:
                    return None
                state[0] = crypto.unlock(form.get("passphrase", ""))
                return state[0]

        right = await run_in_threadpool(attempt)
        if right:
            store.log("Sicherheit", "Entsperren", "ok")
            session.say("Entsperrt.")
            return back("/")
        store.log("Sicherheit", "Entsperren", "abgelehnt")
        session.say("Die Passphrase stimmt nicht." if right is False else
                    "Zu viele Fehlversuche - bitte 15 Minuten warten.", True)
        return back("/sicherheit")

    @app.post("/sicherheit/sperren")
    async def lock(request: Request) -> Response:
        session, _ = await writing(request)
        crypto.lock()
        previews.clear()
        store.log("Sicherheit", "Sperren", "ok")
        session.say("Gesperrt.")
        return back("/sicherheit")

    @app.post("/sicherheit/passphrase")
    async def passphrase(request: Request) -> Response:
        session, form = await writing(request)
        if not await confirmed(request, session, form):
            return back("/sicherheit")
        new = form.get("new", "")
        remove = form.get("remove") == "ja"
        if not remove and new != form.get("again", ""):
            session.say("Die beiden Eingaben sind nicht gleich.", True)
            return back("/sicherheit")
        try:
            await run_in_threadpool(crypto.set_passphrase, None if remove else new)
        except ValueError as error:
            session.say(str(error), True)
            return back("/sicherheit")
        store.log("Sicherheit", "Passphrase", "entfernt" if remove else "gesetzt")
        session.say("Passphrase entfernt." if remove else "Passphrase gespeichert. Ohne sie sind die Daten verloren.")
        return back("/sicherheit")

    return app
