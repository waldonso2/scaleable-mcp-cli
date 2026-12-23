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
3. In der App unter **Einstellungen → zur Anmeldung** auf „Anmeldung starten“, Link öffnen, Code vergleichen, bestätigen. Die App sieht
   dein Passwort nie. Scalable verlangt nach 24 h ohne Nutzung, spätestens nach 7 Tagen, eine neue Anmeldung.

## Erster Testlauf (nichts wird gekauft)

Zuerst [die Checkliste für den ersten Echttest](docs/ERSTER-ECHTTEST.md) durchgehen. Kurz: Plan berechnen (etwa
5 Minuten), **Vorschau** öffnen, alles lesen, **Verwerfen**.

Wer ganz sicher gehen will, setzt vorher `"read_only": true` (siehe *Konfiguration*): Dann meldet sich die App mit
`sc login --local-read-only` an und hat keine Order-Knöpfe. Vorschauen gibt es dann in der App nicht.

## Monatlicher Ablauf

1. Der Container läuft täglich um 08:00: In einem neuen Monat berechnet er den Plan und schickt eine Nachricht mit
   Link; bei Modellen mit Trailing-Stop prüft er außerdem die Schlusskurse.
2. In der App bei Scalable anmelden, unter **Plan** auf „Mit Depot abgleichen“.
3. Am besten zwischen 15:30 und 22:00 Uhr (US-Börse offen): erst die Verkäufe, dann die Käufe - je Order
   **Vorschau**, lesen, **Bestätigen** oder **Verwerfen**. Oder gesammelt: ankreuzen, **Vorschau für alle
   angehakten Orders**, lesen, anhaken (oder „Alle freigeben“) und ausführen. Die Vorschau gilt 15 Minuten; bewegt sich der Kurs, kann
   `sc` die Bestätigung ablehnen - dann eine neue Vorschau holen.
4. Meldet die App **„unklar“**: nicht wiederholen. In der Scalable-App nachsehen und unter *Plan* vermerken.

Gut zu wissen:

- **Käufe nur in ganzen Stücken** - mehr kann `sc` nicht. Die App plant mit den Kursen aus Scalable, rundet so, dass
  möglichst wenig Geld übrig bleibt, und nennt Aktien, von denen ein Stück mehr kostet als ihr Zielbetrag.
  Teilverkäufe gehen nur in ganzen Stücken.
- **Fremde Bestände** (ETFs, selbst gekaufte Aktien) verkauft der Bot nie. Er verkauft höchstens so viele Stücke,
  wie er selbst gekauft hat. Grenzen davon stehen in [ENTSCHEIDUNGEN](docs/ENTSCHEIDUNGEN.md#eigentum).
- **Kapital:** Vor jeder Orderliste fragt der Bot das Guthaben des Depots bei Scalable ab und investiert es zusammen
  mit dem Wert seiner eigenen Positionen - **also alles, was dort an Geld liegt** (ohne Kreditrahmen). Was der Bot
  nicht anlegen soll, gehört nicht auf dieses Konto. Teilverkäufe gibt es nur in ganzen Aktien.
- **Ausführung:** Eine gesendete Order zählt erst, wenn Scalable sie als ausgeführt meldet; „Mit Depot abgleichen“
  prüft das. Offene Orders werden nicht noch einmal angeboten.
- Die Orderliste gilt nur am Tag des Depotabgleichs.

## Updates

`update` in der Container-Konsole (oder `pct exec <ID> -- update`) holt das neueste Release. Unter *Einstellungen*
lässt sich das automatische Update einschalten: nachts gegen 5 Uhr, nur signierte Releases, mit Sicherung und
Rückkehr zur alten Version, falls die neue nicht startet. Die installierte Version steht unten auf jeder Seite.

## Modelle

Die Seite **Modelle** zeigt jedes Modell mit allen Regeln und Backtest-Werten nebeneinander. Dort wechselst,
änderst und kopierst du Modelle oder importierst neue aus JSON (Format: [profiles.json](src/momentum/profiles.json)).

| Modell | Rebalancing | Trailing-Stop |
|---|---|---|
| Aggressiv | alle 6 Monate | nein |
| **Normal** (Standard) | alle 2 Monate | nein |
| Defensiv | alle 2 Monate | 25 %, dazu Nachkauf am Monatsende |

Alle drei: die 20 stärksten S&P-500-Werte nach 8 Monaten Kursgewinn in Euro, höchstens 4 je Branche, höchstens 13 %
je Aktie, Kappung ab 20 %. Die Kauf- und Kapp-Regeln wurden mit dem Referenz-Code der Strategie auf 4000
zufälligen Depots verglichen; Rangliste, Trailing-Stop und Nachkauf nicht.

- Ein Wechsel verwirft den Plan. Der nächste ist ein volles Rebalancing: Was nicht in der neuen Auswahl ist, steht
  zum Verkauf - jede Order gibst du weiter einzeln frei.
- **Trailing-Stop:** Es liegt keine Stop-Order beim Broker. Schließt eine Aktie zu weit unter dem Hoch seit Kauf,
  bekommst du eine Nachricht und gibst den Verkauf selbst frei.

## Konfiguration

Regeln: Seite *Modelle*. Alles Übrige: `/etc/momentum/config.json` im Container,
danach `systemctl restart momentum-web`. Befehle laufen im Container mit `momentum <befehl>` (als Dienstnutzer, mit
dem Schlüssel).

| Schlüssel | Standard | Bedeutung |
|---|---|---|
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
