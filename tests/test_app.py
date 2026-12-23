"""Login, CSRF, network filter, security headers, the whole flow through the web app, the monthly job."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from momentum import cli, config, store, strategy
from momentum.web import CSP, create_app

from .conftest import ISINS, OWN_ETF, PASSWORD, Browser, etf

TEMPLATES = Path(__file__).parents[1] / "src" / "momentum" / "templates"
AAA = ISINS["AAA"]


def client(address: str = "192.168.1.20") -> TestClient:
    return TestClient(create_app(), base_url="http://localhost", client=(address, 1234), follow_redirects=False)


def test_login_is_required_for_every_page(world):
    c = client()
    for path in ("/", "/scalable", "/plan", "/depot", "/protokoll", "/order/x"):
        assert c.get(path).headers["location"] == "/anmelden-app", path
    for path in ("/plan/neu", "/order/bestaetigen", "/scalable", "/order/vorschau"):
        assert c.post(path).headers["location"] == "/anmelden-app", path
    assert not world.calls()


def test_wrong_password_lockout_and_cookie_flags(world):
    c = client()
    for _ in range(5):
        assert c.post("/anmelden-app", data={"password": "wrong"}).status_code == 401
    assert "Zu viele" in c.post("/anmelden-app", data={"password": PASSWORD}).text
    cookie = client().post("/anmelden-app", data={"password": PASSWORD}).headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_every_write_needs_the_csrf_token(web):
    for path in ("/plan/neu", "/plan/abgleichen", "/plan/isin", "/order/vorschau", "/order/bestaetigen",
                 "/order/verwerfen", "/order/geprueft", "/scalable", "/abmelden-app"):
        assert web.client.post(path, data={"csrf": "wrong"}).status_code == 403, path
        assert web.client.post(path).status_code == 403, path
    assert web.client.post("/plan/neu", content=b"x" * 5000).status_code == 413


def test_only_the_home_network(world):
    assert client("8.8.8.8").get("/anmelden-app").status_code == 403
    assert client("100.101.102.103").get("/anmelden-app").status_code == 200  # Tailscale
    assert client("::ffff:192.168.0.2").get("/anmelden-app").status_code == 200
    assert client("not-an-ip").get("/anmelden-app").status_code == 403


def test_security_headers_and_no_api_docs(world):
    c = client()
    headers = c.get("/anmelden-app").headers
    assert headers["content-security-policy"] == CSP and "unsafe-inline" not in CSP
    assert headers["x-content-type-options"] == "nosniff"
    assert c.get("/docs").status_code == c.get("/openapi.json").status_code == 404


def test_templates_have_no_inline_styles_or_scripts():
    for template in TEMPLATES.glob("*.html"):
        text = template.read_text(encoding="utf-8")
        assert "style=" not in text and "<script>" not in text and " onclick" not in text, template.name
        if "<table" in text:
            assert '<caption class="sr-only">' in text and "<thead>" in text and 'scope="col"' in text, template.name


def test_plan_preview_confirm_discard_protocol(web, world):
    web.make_plan()
    page = web.get("/plan").text
    assert "Orderliste" in page and OWN_ETF not in page
    assert OWN_ETF in web.get("/depot").text  # shown for information
    location = web.post("/order/vorschau", isin=AAA, side="buy").headers["location"]
    preview = web.get(location).text
    assert "Entry costs" in preview and "scb1_" in preview and "data-countdown" in preview
    key = location.rsplit("/", 1)[1]
    web.post("/order/verwerfen", key=key)
    assert not web.app.state.previews
    web.post("/order/bestaetigen", key=key)
    assert not [c for c in world.calls() if "--confirm" in c]
    key = web.post("/order/vorschau", isin=AAA, side="buy").headers["location"].rsplit("/", 1)[1]
    other = Browser()
    other.post("/order/bestaetigen", key=key)  # another app has no such preview
    web.post("/order/bestaetigen", key=key)
    assert "übermittelt" in web.get("/plan").text
    assert "Order gesendet" in web.get("/protokoll").text
    assert "Kauf" in web.get("/").text and "angenommen" in web.get("/").text


def test_unclear_order_shows_the_warning_until_checked(web, world):
    web.make_plan()
    key = web.post("/order/vorschau", isin=AAA, side="buy").headers["location"].rsplit("/", 1)[1]
    world.mode("unclear")
    web.post("/order/bestaetigen", key=key)
    assert "in der Scalable-App prüfen" in web.get("/plan").text
    assert "Unklare Order" in web.get("/").text
    web.post("/order/geprueft", isin=AAA, executed="")
    assert AAA in store.load_state()["blocked"]
    web.post("/order/geprueft", isin=AAA, executed="nein")
    assert AAA not in store.load_state()["blocked"]


def test_read_only_mode_has_no_order_buttons(web, world):
    web.make_plan()
    path = config.config_path()
    path.write_text(json.dumps(json.loads(path.read_text()) | {"read_only": True}))
    assert "Vorschau Kauf" not in web.get("/plan").text
    web.post("/order/vorschau", isin=AAA, side="buy")
    assert not [c for c in world.calls() if "trade" in c]
    web.post("/scalable")
    (world.dir / "confirmed").touch()
    web.app.state.login.stored.wait(20)
    assert "Nur-Lesen" in web.get("/").text
    assert any("login --local-read-only" in c for c in world.calls())


def test_scalable_login_shows_link_and_code(web, world):
    web.post("/scalable")
    page = web.get("/scalable").text
    assert "ABCD-EFGH" in page and "https://secure.scalable.example/device" in page
    (world.dir / "confirmed").touch()
    web.app.state.login.stored.wait(20)
    assert "Du bist angemeldet" in web.get("/scalable").text


def test_without_session_the_ranking_is_kept(web, world):
    world.mode("no_session")
    web.make_plan()
    page = web.get("/plan").text
    assert "Noch nicht mit dem Depot abgeglichen" in page and "AAA" in page
    assert "abgelaufen" in web.get("/").text
    world.mode()
    web.post("/plan/abgleichen")
    web.wait()
    assert "Vorschau Kauf AAA" in web.get("/plan").text


def test_isin_can_be_set_by_hand(web, world):
    (world.dir / "search.json").write_text("{}")
    web.make_plan()
    assert "nicht eindeutig" in web.get("/plan").text
    web.post("/plan/isin", ticker="AAA", isin="US0000000001")
    assert "AAA" not in store.load_state()["isins"]
    web.post("/plan/isin", ticker="AAA", isin=AAA.lower())
    web.post("/plan/abgleichen")
    web.wait()
    assert "Vorschau Kauf AAA" in web.get("/plan").text


class Hook(BaseHTTPRequestHandler):
    received: list[tuple[str, dict[str, str], bytes]] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        self.received.append((self.path, dict(self.headers), body))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def hook():
    Hook.received.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def settings(**values):
    path = config.config_path()
    path.write_text(json.dumps(json.loads(path.read_text()) | values))


def test_monthly_plan_notifies_ntfy_and_home_assistant(world, hook):
    settings(notify_url=f"{hook}/topic", public_url="http://bot.lan:8000")
    assert cli.main(["plan"]) == 0
    path, headers, body = Hook.received[-1]
    assert b"4 K\xc3\xa4ufe" in body and headers["Click"] == "http://bot.lan:8000"
    settings(notify_url=f"{hook}/api/webhook/abc")
    world.mode("no_session")
    store.save_plan({})  # one plan a month: as if it were a new one
    assert cli.main(["plan"]) == 0
    assert "anmelden" in json.loads(Hook.received[-1][2])["message"]
    assert store.load_plan()["orders"] is None


def test_monthly_plan_failures_are_reported(world, hook, monkeypatch):
    settings(notify_url=hook)
    world.mode("unused")
    monkeypatch.setattr(strategy, "momentum", lambda t, m, s, r: None)
    assert cli.main(["plan"]) == 1
    assert "fehlgeschlagen" in Hook.received[-1][2].decode()
    world.holdings(etf())


def test_cli_password_and_notify_test(world, hook, monkeypatch):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert cli.main(["set-password"]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("a much longer one\n"))
    assert cli.main(["set-password"]) == 0
    assert config.check_password("a much longer one", store.auth()["password_hash"])
    assert not config.check_password("x", "")
    assert cli.main(["notify-test"]) == 1  # no URL
    settings(notify_url="ftp://nope")
    assert cli.main(["notify-test"]) == 1
    settings(notify_url=hook)
    assert cli.main(["notify-test"]) == 0


def test_serve_binds_as_configured(world, monkeypatch):
    import uvicorn

    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    assert cli.main(["serve"]) == 0  # tls off in the test config: plain HTTP behind a proxy
    assert seen["port"] == 8443 and seen["proxy_headers"] is False


def test_yesterdays_order_list_cannot_be_previewed(web, world):
    web.make_plan()
    plan = store.load_plan()
    plan["reconciled"] = "2000-01-01T08:00"
    store.save_plan(plan)
    assert "nicht von heute" in web.get("/plan").text and "Vorschau Kauf" not in web.get("/plan").text
    web.post("/order/vorschau", isin=AAA, side="buy")
    assert not [c for c in world.calls() if "trade" in c]


def test_discover_prints_raw_answers_without_ordering(world, capsys):
    assert cli.main(["discover"]) == 0
    assert "$ sc broker holdings" in capsys.readouterr().out
    assert not [c for c in world.calls() if "trade" in c]
    world.mode("no_session")
    assert cli.main(["discover"]) == 1
    assert "no_session" in capsys.readouterr().out
