"""Shared fixtures: a data directory with the fake `sc`, a fabricated market, the app over HTTP and Chromium."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from momentum import plan, profiles, sc, store, strategy
from momentum.web import create_app

# Every page a user reaches: the browser test (axe, CSP, phone width) and the performance report open each one.
# "{order}" is replaced by the key of an open preview.
PAGES = ["/", "/scalable", "/plan", "/modelle", "/order/{order}", "/orders/freigabe",
         "/depot", "/protokoll", "/einstellungen",
         "/sicherheit"]
PHONE = {"width": 375, "height": 740}
DESKTOP = {"width": 1280, "height": 900}
PASSWORD = "test-password-1"
FAKE_SC = Path(__file__).parent / "fake_sc.py"
TICKERS = {"AAA": "Alpha Inc.", "BBB": "Beta Corporation", "CCC": "Gamma Co", "DDD": "Delta plc"}
ISINS = {"AAA": "US0378331005", "BBB": "US5949181045", "CCC": "US67066G1040", "DDD": "US0231351067"}
OWN_ETF = "IE00B4L5Y983"


def etf() -> dict[str, object]:
    """A holding of the user's own that the bot must never touch."""
    return {"isin": OWN_ETF, "name": "World ETF", "quantity": 10, "valuation": 900.0, "pending_quantity": 0}


class Fake:
    def __init__(self, directory: Path):
        self.dir = directory

    def mode(self, *words: str) -> None:
        (self.dir / "mode").write_text(" ".join(words))

    def holdings(self, *items: dict[str, object]) -> None:
        (self.dir / "holdings.json").write_text(json.dumps(list(items)))

    def cash(self, balance: str | None, free: str | None) -> None:
        (self.dir / "cash.json").write_text(json.dumps({"cash_balance": balance, "buying_power_without_credit": free}))

    def calls(self) -> list[str]:
        path = self.dir / "calls"
        return path.read_text().splitlines() if path.exists() else []


# The model the older tests are written for: a top 4 with buffer and tolerance band, rebalanced every month.
MODEL = {"label": "Test", "auswahl": {"top_n": 4, "verkaufen_ab_rang": 30}, "gewichtung": {"max_gewicht": 0.4},
         "rebalancing": {"gehaltene_werte_unveraendert": False, "toleranzband": 0.25}, "min_order_eur": 25,
         "kauf": {"restgeld": {"max_gewicht": 0.4}}}


def use_model(**changes: object) -> None:
    profiles.save({"test": profiles.normalize(MODEL | changes)})
    profiles.activate("test")


def build_world(root: Path) -> Fake:
    """Point the app at `root` and the fake CLI."""
    fake = root / "fake"
    fake.mkdir(parents=True, exist_ok=True)
    os.environ["MOMENTUM_DATA"] = str(root / "data")
    os.environ["MOMENTUM_CONFIG"] = str(root / "config.json")
    os.environ["MOMENTUM_SC"] = str(FAKE_SC)
    os.environ["FAKE_SC_DIR"] = str(fake)
    Path(os.environ["MOMENTUM_CONFIG"]).write_text(json.dumps({"tls": False}))
    store.set_password(PASSWORD)
    use_model()
    # The sandbox stays on; the fake CLI additionally needs its interpreter and its control directory.
    sc.SANDBOX_READ[:] = [str(Path(__file__).parents[1]), sys.prefix, sys.base_prefix]
    sc.SANDBOX_WRITE[:] = [str(fake)]
    search = {name.split()[0]: [{"isin": ISINS[t], "name": name, "security_type": "STOCK"}]
              for t, name in TICKERS.items()}
    search = {name: search[name.split()[0]] for name in TICKERS.values()}
    (fake / "search.json").write_text(json.dumps(search))
    world = Fake(fake)
    world.holdings(etf())
    return world


def fake_market(monkeypatch: pytest.MonkeyPatch) -> None:
    returns = {"AAA": 0.8, "BBB": 0.4, "CCC": 0.3, "DDD": 0.1}
    monkeypatch.setattr(strategy, "constituents", lambda: {t: (n, "") for t, n in TICKERS.items()})
    monkeypatch.setattr(strategy, "momentum", lambda ticker, months, skip, rates: returns[ticker])
    monkeypatch.setattr(strategy, "eur_rates", lambda since: [(0, 1.0)])
    monkeypatch.setattr(strategy, "PAUSE", 0)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    for name in ("MOMENTUM_DATA", "MOMENTUM_CONFIG", "MOMENTUM_SC", "FAKE_SC_DIR"):
        monkeypatch.setenv(name, "")
    fake_market(monkeypatch)
    return build_world(tmp_path)


class Browser:
    """A logged-in client that sends the CSRF token."""

    def __init__(self) -> None:
        self.app = create_app()
        self.client = TestClient(self.app, base_url="http://localhost", client=("192.168.1.20", 50000))
        response = self.client.post("/anmelden-app", data={"password": PASSWORD}, follow_redirects=False)
        assert response.status_code == 303
        self.csrf = self.client.get("/").text.split('name="csrf" value="')[1].split('"')[0]

    def get(self, path: str):
        return self.client.get(path)

    def post(self, path: str, **data: str):
        return self.client.post(path, data={"csrf": self.csrf, **data}, follow_redirects=False)

    def wait(self) -> None:
        self.app.state.job.thread.join(20)

    def make_plan(self) -> None:
        assert self.post("/plan/neu").status_code == 303
        self.wait()


@pytest.fixture
def web(world: Fake) -> Browser:
    return Browser()


@pytest.fixture(scope="session")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, object]]:
    """The app served on a free local port with a plan, a protocol and one open preview."""
    patch = pytest.MonkeyPatch()
    for name in ("MOMENTUM_DATA", "MOMENTUM_CONFIG", "MOMENTUM_SC", "FAKE_SC_DIR"):
        patch.setenv(name, "")
    fake_market(patch)
    world = build_world(tmp_path_factory.mktemp("site"))
    world.holdings(etf())
    cfg = plan.params()
    plan.compute(cfg)
    # One unclear order, so the page shows the warning and its form too.
    with store.locked():
        state = store.load_state()
        long = "Depot {}: 20 Positionen, 12.345 € - Palantir Technologies Inc., CrowdStrike Holdings, Vistra"
        state["portfolios"] = [{"id": f"pf-{n}", "label": long.format(n)} for n in (1, 2)]
        state["blocked"][ISINS["BBB"]] = {"status": "unclear", "side": "buy", "shares": "1", "name": "Beta",
                                          "month": "2000-01", "time": "2000-01-01T10:00"}
        store.save_state(state)
    app = create_app()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}", "isin": ISINS["AAA"], "app": app, "world": world, "sc": sc}
    server.should_exit = True
    thread.join(5)
    patch.undo()


def open_order(page, site) -> str:
    """Log in through the form and ask for a preview; returns its page's key."""
    page.goto(site["url"] + "/anmelden-app")
    page.fill("#password", PASSWORD)
    page.click("main button")
    page.goto(site["url"] + "/plan")
    page.click("button[aria-label='Vorschau Kauf AAA']")
    page.wait_for_url("**/order/*")
    return str(page.url.rsplit("/", 1)[1])


@pytest.fixture(scope="session")
def browser():
    """Chromium from `python -m playwright install chromium` (CI); CHROMIUM_PATH points to another build.
    Without one the browser tests are skipped locally and fail in CI."""
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
        except Exception as e:  # no browser installed
            if os.environ.get("CI"):
                raise
            pytest.skip(f"no Chromium for Playwright: {e}")
        yield b
        b.close()
