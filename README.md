# Momentum-Bot für Scalable Capital (Proxmox)

Eine kleine Web-App im eigenen Netz: Sie bestimmt monatlich die 20 stärksten Aktien des S&P 500 (6 Monate),
gewichtet sie nach Stärke (max. 13 % je Aktie) und macht daraus eine Orderliste für dein Scalable-Depot. **Jede
Order siehst du einzeln als Vorschau und bestätigst sie selbst.** Gehandelt wird nur über die offizielle
[Scalable CLI](https://github.com/ScalableCapital/scalable-cli) (`sc`).

> **Keine Anlageberatung.** Jede Order liegt in deiner Verantwortung. Momentum-Strategien können stark verlieren.

## Installation (ein Befehl auf dem Proxmox-Host)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/waldonso2/scaleable-mcp-cli/main/install/proxmox.sh)"
```

Gefragt werden nur Container-ID, Speicher, Netz (DHCP oder feste IP), App-Passwort und optional eine
Benachrichtigungs-URL. Ergebnis: ein unprivilegierter Debian-13-Container (1 vCPU, 512 MB, 4 GB, startet beim
Booten) mit der App auf `http://<IP>:8000`.

Das Skript läuft als root auf deinem Proxmox-Host. Wenn du das vorher prüfen willst: erst
[`install/proxmox.sh`](install/proxmox.sh) und [`install/setup.sh`](install/setup.sh) lesen.

## Einrichtung bei Scalable

1. Im Scalable-Web: *Profil → Sicherheit → Agentic Investing* → **Scalable CLI aktivieren**.
2. Zugriffsstufe wählen: „Nur lesen“, „Eingeschränkt“ oder „Voll“. **Für Orders ist „Voll“ nötig.**
3. In der App unter **Anmelden** auf „Anmeldung starten“, Link öffnen, Code vergleichen, bestätigen. Die App sieht
   dein Passwort nie. Scalable verlangt nach 24 h ohne Nutzung, spätestens nach 7 Tagen, eine neue Anmeldung.

## Erster Testlauf (nichts wird gekauft)

Zuerst [die Checkliste für den ersten Echttest](docs/ERSTER-ECHTTEST.md) durchgehen. Kurz: Plan berechnen (etwa
5 Minuten), **Vorschau** öffnen, alles lesen, **Verwerfen**.

Wer ganz sicher gehen will, setzt vorher `"read_only": true` (siehe *Einstellungen*): Dann meldet sich die App mit
`sc login --local-read-only` an und hat keine Order-Knöpfe. Vorschauen gibt es dann in der App nicht.

## Monatlicher Ablauf

1. Am 1. um 08:00 berechnet der Container den Plan und schickt eine Nachricht mit Link.
2. In der App bei Scalable anmelden, unter **Plan** auf „Mit Depot abgleichen“.
3. Am besten zwischen 15:30 und 22:00 Uhr (US-Börse offen): erst die Verkäufe, dann die Käufe - je Order
   **Vorschau**, lesen, **Bestätigen** oder **Verwerfen**. Die Vorschau gilt 15 Minuten; bewegt sich der Kurs, kann
   `sc` die Bestätigung ablehnen - dann eine neue Vorschau holen.
4. Meldet die App **„unklar“**: nicht wiederholen. In der Scalable-App nachsehen und unter *Plan* vermerken.

Gut zu wissen:

- **Nur ganze Stücke.** `sc` rechnet „Kauf für X €“ in ganze Aktien um (abgerundet). Kostet eine Aktie mehr als ihr
  Zielbetrag, wird sie nicht gekauft; mit 5.000 € bleibt deshalb Geld übrig.
- **Fremde Bestände** (ETFs, selbst gekaufte Aktien) verkauft der Bot nie. Er verkauft höchstens so viele Stücke,
  wie er selbst gekauft hat. Grenzen davon stehen in [ENTSCHEIDUNGEN](docs/ENTSCHEIDUNGEN.md#eigentum).
- **Kapital:** Im ersten Monat das Startkapital, danach der Wert der vom Bot gekauften Aktien. Führst du im ersten
  Monat nur einen Teil aus, rechnet der zweite Monat mit diesem Teil.
- Die Orderliste gilt nur am Tag des Depotabgleichs.

## Einstellungen

`/etc/momentum/config.json` im Container, danach `systemctl restart momentum-web`.

| Schlüssel | Standard | Bedeutung |
|---|---|---|
| `start_capital_eur` | 5000 | Kapital im ersten Monat |
| `top_n` | 20 | Anzahl Aktien |
| `lookback_days` | 182 | Zeitraum des Signals |
| `max_weight` | 0.13 | Obergrenze je Aktie |
| `min_trade_eur` | 25 | kleinere Anpassungen entfallen |
| `notify_url` | leer | ntfy-Topic-URL oder Home-Assistant-Webhook (`…/api/webhook/<id>`) |
| `public_url` | bei Installation gesetzt | Link in der Nachricht |
| `read_only` | false | Nur-Lese-Modus ohne Order-Knöpfe (danach neu bei Scalable anmelden) |
| `bind`, `port` | `0.0.0.0`, 8000 | Adresse der Web-App |
| `allowed_networks` | private Netze + Tailscale | nur diese Absender werden bedient |
| `secure_cookie` | false | auf `true`, wenn die App nur über HTTPS erreicht wird |

Neues App-Passwort: `momentum set-password`, dann `systemctl restart momentum-web`. Testnachricht:
`momentum notify-test`. Home Assistant liest `trigger.json.message` und `trigger.json.url`.

## Zugriff von unterwegs

Die App spricht nur HTTP und ist für das Heimnetz gedacht. **Nie direkt ins Internet freigeben** (keine
Portweiterleitung).

- **Tailscale** (empfohlen): Tailscale im Container oder als Subnet-Router im Netz; die Tailscale-Adressen
  (`100.64.0.0/10`) sind erlaubt. Mit `tailscale serve 8000` gibt es HTTPS, dann `secure_cookie: true`.
- **Vorhandener Reverse Proxy** (Nginx Proxy Manager, Traefik): Ziel `http://<IP>:8000`, HTTPS am Proxy,
  `secure_cookie: true`, `public_url` anpassen. Die App sieht dann nur die Adresse des Proxys, ihr Netzfilter schützt
  also nicht mehr: Zugriffsbeschränkung im Proxy einstellen. `allowed_networks` kann auf dessen Adresse
  eingeschränkt werden.

## Update und Deinstallation

```bash
pct exec <ID> -- update                 # App und sc aktualisieren, Einstellungen und Daten bleiben
pct stop <ID> && pct destroy <ID>       # Deinstallation
```

Vor der Deinstallation in Scalable unter *Agentic Investing* den Zugriff der CLI beenden.

## Entwickeln

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install --require-hashes --only-binary :all: -r requirements.txt
pip install --no-deps --no-build-isolation -e .
pip install --require-hashes --only-binary :all: -r requirements-dev.txt
ruff check src tests && mypy src && pytest -q --cov=momentum
```

Alle Tests laufen gegen `tests/fake_sc.py`, nie gegen ein echtes Konto. So lässt sich auch die Oberfläche ausprobieren
(Login bei Scalable: `touch /tmp/fake/confirmed`):

```bash
mkdir -p /tmp/fake && echo 'password123' | momentum set-password
MOMENTUM_SC=$PWD/tests/fake_sc.py FAKE_SC_DIR=/tmp/fake momentum serve
```
