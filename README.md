# Momentum-Bot für Scalable Capital (Proxmox)

Eine kleine Web-App im eigenen Netz: Sie bestimmt monatlich die stärksten Aktien des S&P 500 (Standard: 20 Stück, 6 Monate),
gewichtet sie nach Stärke (max. 13 % je Aktie) und macht daraus eine Orderliste für dein Scalable-Depot. **Jede
Order siehst du einzeln als Vorschau und bestätigst sie selbst.** Gehandelt wird nur über die offizielle
[Scalable CLI](https://github.com/ScalableCapital/scalable-cli) (`sc`).

> **Keine Anlageberatung.** Jede Order liegt in deiner Verantwortung. Momentum-Strategien können stark verlieren.

## Installation (ein Befehl auf dem Proxmox-Host)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/waldonso2/scaleable-mcp-cli/main/install/proxmox.sh)"
```

Adresse, IP und Port stehen danach in der Infobox des Containers in Proxmox und in seiner Konsole über der Anmeldung.

Die Installation läuft in Dialogfenstern wie bei den Community-Scripts: **Standard** fragt nur App-Passwort und
optional eine Benachrichtigungs-URL, **Erweitert** auch Container-ID, Speicher, Größe, CPU, RAM und Netz. Ergebnis: ein unprivilegierter Debian-13-Container (1 vCPU, 512 MB, 4 GB, startet beim
Booten) mit der App auf `https://<IP>:8443`.

Der Browser warnt beim ersten Aufruf: Der Container hat eine eigene kleine Zertifizierungsstelle. Unter
**Sicherheit** das CA-Zertifikat herunterladen und auf deinen Geräten importieren; den Fingerabdruck zeigt auch das
Installationsskript. Sie darf nur diesen Container zertifizieren (eigener Name und Adressen).

Das Skript läuft als root auf deinem Proxmox-Host. Wenn du das vorher prüfen willst: erst
[`install/proxmox.sh`](install/proxmox.sh), [`install/setup.sh`](install/setup.sh) und
[`deploy/update`](deploy/update) lesen. Installiert wird nur ein **signiertes Release**: Die Herkunft (GitHub
Build Provenance) und die Prüfsumme jeder Datei werden geprüft, bevor etwas davon läuft. Vertraut wird beim ersten
Mal den Skripten und dem Prüfer vom Branch `main`, danach nur noch dem installierten Prüfer.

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

- **Käufe nur in ganzen Stücken** - mehr kann `sc` nicht. Die App plant mit den Kursen aus Scalable, rundet so, dass
  möglichst wenig Geld übrig bleibt, und nennt Aktien, von denen ein Stück mehr kostet als ihr Zielbetrag.
  Teilverkäufe können auf Wunsch Bruchstücke nutzen.
- **Fremde Bestände** (ETFs, selbst gekaufte Aktien) verkauft der Bot nie. Er verkauft höchstens so viele Stücke,
  wie er selbst gekauft hat. Grenzen davon stehen in [ENTSCHEIDUNGEN](docs/ENTSCHEIDUNGEN.md#eigentum).
- **Kapital ist flexibel:** Start mit `start_capital_eur`; unter *Einstellungen* jederzeit einzahlen oder entnehmen.
  Investiert wird der Wert der Bot-Positionen plus das Guthaben des Bots.
- **Ausführung:** Eine gesendete Order zählt erst, wenn Scalable sie als ausgeführt meldet; „Mit Depot abgleichen“
  prüft das. Offene Orders werden nicht noch einmal angeboten.
- **Weniger Umschichten:** Eine Aktie bleibt, solange sie unter den besten 30 ist (`sell_rank`), und wird nicht
  nachjustiert, solange sie höchstens 25 % vom Zielwert abweicht (`band`).
- **Backtest:** Vor dem Ändern der Strategie dort die Varianten vergleichen. Er rechnet mit den heutigen
  Index-Aktien und sieht deshalb besser aus als die Wirklichkeit.
- Die Orderliste gilt nur am Tag des Depotabgleichs.

## Einstellungen

Strategie und Kapital: Seite *Einstellungen* in der App (verschlüsselt gespeichert, geht vor `config.json`). Alles
Übrige: `/etc/momentum/config.json` im Container, danach `systemctl restart momentum-web`. Befehle laufen im Container
mit `momentum <befehl>` (als Dienstnutzer, mit dem Schlüssel).

| Schlüssel | Standard | Bedeutung |
|---|---|---|
| `start_capital_eur` | 5000 | Kapital im ersten Monat |
| `top_n` | 20 | Anzahl Aktien |
| `lookback_days` | 182 | Zeitraum des Signals |
| `max_weight` | 0.13 | Obergrenze je Aktie |
| `min_trade_eur` | 25 | kleinere Anpassungen entfallen |
| `sell_rank` | 30 | gehaltene Aktien bleiben bis zu diesem Rang |
| `band` | 0.25 | Abweichung vom Zielwert, die nicht angefasst wird |
| `skip_days` | 0 | die letzten Tage nicht mitrechnen (30 mit `lookback_days` 365: „12-1“) |
| `trend_filter` | false | keine Käufe, wenn der S&P 500 unter seinem 200-Tage-Schnitt liegt |
| `fractional_sells` | false | Teilverkäufe in Bruchstücken |
| `order_fee_eur` | 0.99 | Ordergebühr im Backtest |
| `notify_url` | leer | ntfy-Topic-URL oder Home-Assistant-Webhook (`…/api/webhook/<id>`) |
| `public_url` | bei Installation gesetzt | Link in der Nachricht |
| `read_only` | false | Nur-Lese-Modus ohne Order-Knöpfe (danach neu bei Scalable anmelden) |
| `bind`, `port` | `0.0.0.0`, 8443 | Adresse der Web-App (HTTPS) |
| `redirect_port` | 8000 | leitet HTTP auf HTTPS um, 0 = aus |
| `tls` | true | `false` nur hinter einem Reverse Proxy, der selbst HTTPS macht |
| `allowed_hosts` | leer | weitere Namen, unter denen die App antwortet (IP-Adressen immer) |
| `allowed_networks` | private Netze + Tailscale | nur diese Absender werden bedient |
| `secure_cookie` | false | auf `true`, wenn die App nur über HTTPS erreicht wird |

Neues App-Passwort: `momentum set-password` (beendet alle Sitzungen). Testnachricht:
`momentum notify-test`. Home Assistant liest `trigger.json.message` und `trigger.json.url`.

## Sicherheit

| Was | Wie |
|---|---|
| Verbindung | HTTPS, nur TLS 1.3. Schlüsselaustausch post-quanten-hybrid **X25519MLKEM768** (OpenSSL 3.5); Browser ohne ML-KEM verhandeln X25519. |
| Gespeicherte Daten | Scalable-Sitzung, Stand, Plan, Protokoll und App-Passwort-Hash mit AES-256-GCM (mit 256-Bit-Schlüsseln auch gegen Quantencomputer belastbar). Der Schlüssel liegt nicht im Datenverzeichnis, sondern verschlüsselt durch `systemd-creds`. |
| Master-Passphrase | Optional unter *Sicherheit*. Ohne sie enthält ein Container-Backup Daten und Schlüssel. Nach einem Neustart einmal eingeben; vorher erinnert der Monatsplan nur. |
| Scalable CLI | läuft abgeschottet (Landlock) und sieht weder Daten noch Schlüssel |
| Anmeldung | Sperre nach 5 Fehlversuchen je Gerät (30 insgesamt), Sitzungsende nach 30 Minuten ohne Nutzung bzw. 12 Stunden, neues Passwort beendet alle Sitzungen |
| Netz | nur `allowed_networks`, nur bekannte Namen, keine Anfragen fremder Websites |
| Updates | nur signierte Releases; startet die neue Version nicht, kommt die vorherige samt Daten zurück |

Nicht post-quanten-sicher sind die Signaturen (Zertifikat, Release-Nachweis, Scalables Signatur): Dafür gibt es in
Browsern und bei GitHub noch nichts. Die Verbindung von `sc` zu Scalable bestimmt Scalable.

## Sicherung

```bash
momentum backup > momentum.mbk     # im Container (pct enter <ID>), fragt eine eigene Passphrase ab
momentum restore < momentum.mbk    # auch in einem neuen Container; danach neu bei Scalable anmelden
```

## Zugriff von unterwegs

**Nie direkt ins Internet freigeben** (keine Portweiterleitung).

- **Tailscale** (empfohlen): Tailscale-Adresse oder -Name in `/etc/momentum/tls/extra-names` eintragen (eine Zeile
  je Eintrag, den Namen auch in `allowed_hosts`), dann `momentum renew-cert` und `systemctl restart momentum-web`.
- **Vorhandener Reverse Proxy**: entweder Ziel `https://<IP>:8443` mit dem CA-Zertifikat, oder `tls: false` mit
  `port: 8000`, `redirect_port: 0`, `secure_cookie: true` (dann ist die Strecke Proxy–Container unverschlüsselt).
  `public_url` und `allowed_hosts` anpassen. Die App sieht nur die Adresse des Proxys: Zugriffsbeschränkung und
  Fehlversuchs-Bremse gehören dann in den Proxy.

## Update und Deinstallation

```bash
pct exec <ID> -- update                 # neuestes signiertes Release und sc, Einstellungen und Daten bleiben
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
mkdir -p /tmp/fake && echo 'password123' | momentum set-password   # HTTPS auf :8443 mit eigener CA
MOMENTUM_SC=$PWD/tests/fake_sc.py FAKE_SC_DIR=/tmp/fake momentum serve
```
