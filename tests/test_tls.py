"""The app over HTTPS as `momentum serve` runs it: TLS 1.3 only, a CA bound to this machine, post-quantum hybrid
key exchange where OpenSSL has it (3.5, Debian 13 - the CI job `post-quantum`), HTTP only redirects."""

import json
import os
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest
from cryptography import x509

from momentum import cli, config, tls

from .conftest import Fake


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(world: Fake):
    port, plain = free_port(), free_port()
    path = config.config_path()
    path.write_text(json.dumps({"tls": True, "bind": "127.0.0.1", "port": port, "redirect_port": plain}))
    process = subprocess.Popen([sys.executable, "-m", "momentum.cli", "serve"], env=os.environ.copy(),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            socket.create_connection(("127.0.0.1", plain), 0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    yield port, plain, config.data_dir() / "tls" / "ca.pem"
    process.terminate()
    process.wait(10)


def client_context(ca) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=str(ca))
    context.minimum_version = ssl.TLSVersion.TLSv1_2  # stated for CodeQL; 1.2 is what the server must refuse
    return context


def handshake(port: int, ca, maximum: ssl.TLSVersion | None = None) -> str | None:
    context = client_context(ca)
    if maximum:
        context.maximum_version = maximum
    with socket.create_connection(("127.0.0.1", port), 5) as raw, context.wrap_socket(
            raw, server_hostname="localhost") as secure:
        return secure.version()


def test_https_with_own_ca_tls13_only_and_redirect(server):
    port, plain, ca = server
    assert handshake(port, ca) == "TLSv1.3"
    with pytest.raises((ssl.SSLError, OSError)):
        handshake(port, ca, ssl.TLSVersion.TLSv1_2)
    context = client_context(ca)
    with urllib.request.urlopen(f"https://localhost:{port}/anmelden-app", context=context) as answer:
        assert answer.headers["strict-transport-security"]
        assert "server" not in answer.headers

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    with pytest.raises(urllib.error.HTTPError) as moved:
        urllib.request.build_opener(NoRedirect).open(f"http://127.0.0.1:{plain}/anything")
    assert moved.value.code == 308 and moved.value.headers["location"] == f"https://127.0.0.1:{port}/"


@pytest.mark.skipif(ssl.OPENSSL_VERSION_INFO < (3, 5), reason="post-quantum TLS needs OpenSSL 3.5")
def test_post_quantum_key_exchange(server):
    port, _, ca = server

    def negotiated(groups: str) -> str:
        done = subprocess.run(["openssl", "s_client", "-connect", f"127.0.0.1:{port}", "-CAfile", str(ca),
                               "-groups", groups, "-brief"], input="", capture_output=True, text=True, timeout=20)
        return done.stdout + done.stderr

    # A client offering both gets the post-quantum hybrid; one without it still gets in.
    assert "X25519MLKEM768" in negotiated("X25519MLKEM768:X25519")
    assert "X25519MLKEM768" in negotiated("*X25519:X25519MLKEM768")
    assert "X25519MLKEM768" not in negotiated("X25519")


def test_the_ca_may_only_sign_this_machine(tmp_path):
    message = tls.ensure_certificate(tmp_path, ["bot"], ["192.168.1.5", "8.8.8.8"])
    assert "New certificate" in message
    ca = x509.load_pem_x509_certificate((tmp_path / "ca.pem").read_bytes())
    constraints = ca.extensions.get_extension_for_class(x509.NameConstraints).value
    allowed = [str(n.value) for n in constraints.permitted_subtrees or []]
    assert "192.168.1.5/32" in allowed and not any(a.startswith("8.") for a in allowed)
    assert "valid until" in tls.ensure_certificate(tmp_path, ["bot"], ["192.168.1.5"])
    assert "New certificate" in tls.ensure_certificate(tmp_path, ["bot"], ["192.168.1.6"])  # new address, new CA
    assert tls.describe(tmp_path / "ca.pem").count(":") == 31 and tls.describe(tmp_path / "none") == ""
    (tmp_path / "extra-names").write_text("bot.tailnet.ts.net\n100.64.0.7  # tailscale\n8.8.8.8\n")
    assert tls.extra_names(tmp_path) == (["bot.tailnet.ts.net"], ["100.64.0.7"])


def test_serve_with_https_builds_a_tls13_server(world, monkeypatch):
    import uvicorn

    servers = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: servers.append(self.config))
    config.config_path().write_text(json.dumps({"tls": True, "redirect_port": free_port(), "port": free_port()}))
    assert cli.main(["serve"]) == 0
    app = [c for c in servers if getattr(c, "ssl", None) is not None]
    assert app and app[0].ssl.minimum_version == ssl.TLSVersion.TLSv1_3
    assert cli.main(["renew-cert", "--dir", str(config.data_dir() / "tls")]) == 0


def test_plain_http_only_redirects_known_names(world):
    import asyncio

    app = cli.redirect_app({"port": 8443, "public_url": "", "allowed_hosts": []})

    def get(host: str) -> list[dict]:
        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        asyncio.run(app({"type": "http", "headers": [(b"host", host.encode())]}, None, send))
        return sent

    assert (b"location", b"https://[fd00::1]:8443/") in get("[fd00::1]:8000")[0]["headers"]
    assert get("evil.example")[0]["status"] == 400
