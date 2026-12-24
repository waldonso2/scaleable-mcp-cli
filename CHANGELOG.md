# Changelog

## 0.2.13

- Neues Aussehen nach der Vorlage „Coinbase“ aus awesome-design-md: weißer Grund (dunkel nach Systemeinstellung), ein
  Blau für die Hauptaktion, runde Knöpfe, feine Linien, ausgerichtete Zahlen; die aktuelle Seite ist im Menü markiert.

## 0.2.12

- Die App zeigt ihre Versionsnummer (unten auf jeder Seite und unter *Einstellungen*).
- Automatisches Update, unter *Einstellungen* einzuschalten (Standard: aus): nachts gegen 5 Uhr, mit derselben
  Prüfung, Sicherung und Rückkehr wie `update` in der Konsole. Eine fehlgeschlagene Version wird nicht erneut versucht.

## 0.2.11

- Das Guthaben kommt jetzt von Scalable (`sc broker cash-breakdown`, ohne Kreditrahmen), abgefragt vor jeder
  Orderliste. Startkapital, Einzahlen/Entnehmen und das selbst geführte Bot-Guthaben entfallen: Der Bot investiert
  **das gesamte Guthaben des Depots** plus den Wert seiner Positionen.
- Teilverkäufe nur noch in ganzen Aktien, die Einstellung für Bruchstücke entfällt.

## 0.2.10

- Orders lassen sich gesammelt freigeben: unter *Plan* ankreuzen, alle Vorschauen auf einer Seite ansehen, dann
  einzeln anhaken oder „Alle freigeben“. Gesendet wird nacheinander (Verkäufe zuerst), bei der ersten
  fehlgeschlagenen oder unklaren Order wird abgebrochen.
- Die Seite *Backtest* entfällt. Die Backtest-Werte aus den Modelldateien stehen weiter unter *Modelle*.

## 0.2.9

- Die Depot-Auswahl und die Scalable-Anmeldung liegen jetzt unter *Einstellungen* (der Menüpunkt *Anmelden*
  entfällt). Die Depotliste lässt sich dort auch ohne Plan-Berechnung laden.

## 0.2.8

- Mehrere Depots bei Scalable: unter *Plan* wählst du eines aus (vorher brach die Berechnung mit „multiple
  portfolios found“ ab). Die Wahl bleibt auch nach einer neuen Anmeldung.
- Das Modell lässt sich direkt unter *Plan* wechseln.

## 0.2.7

- Die Konsole des Containers fragt nicht mehr nach einer Anmeldung, sie öffnet direkt als `root` (wie bei den
  Community-Scripts). Die Web-App verlangt weiter ihr Passwort.

## 0.2.6

- Neue Seite *Modelle*: die Profile Aggressiv, Normal (Standard) und Defensiv mit allen Regeln und Backtest-Werten
  nebeneinander; wechseln, ändern, kopieren, eigene aus JSON importieren.
- Neue Regeln: höchstens N Werte je Branche, Rebalancing alle N Monate, gehaltene Werte unverändert, Kappung,
  Restgeld, Nachkauf am Monatsende, Trailing-Stop (täglich geprüft, Verkauf nur nach Freigabe).
- Das Momentum wird in Euro gerechnet. Der Container läuft dafür täglich um 08:00 statt nur am 1.
- Die bisherigen Strategie-Einstellungen (und die Regel-Schlüssel in `config.json`) entfallen; es gilt „Normal“.

## 0.2.5

- Proxmox-Installation brach mit „momentum: command not found“ ab: `pct exec` sucht nicht in `/usr/local/bin`.
  `momentum` und `update` liegen jetzt zusätzlich in `/usr/bin`. Die Locale-Warnungen sind weg.

## 0.2.4

- Proxmox-Installation: wählt die Debian-Vorlage passend zum Host (bisher auf amd64 die arm64-Vorlage, der
  Container startete nicht).
- Scheitert die Installation, bietet das Skript an, den halb eingerichteten Container zu löschen.

## 0.2.3

- Proxmox-Installation mit Dialogfenstern (Standard oder Erweitert, mit Kernen, Arbeitsspeicher, Platte und Bridge),
  Fortschritt mit Häkchen. Ein vorhandener Momentum-Bot wird zum Aktualisieren angeboten.

## 0.2.2

- Proxmox: Die Infobox des Containers zeigt Adresse, IP und Port der Web-App (eigene Notizen bleiben unangetastet).
- Die Konsole des Containers zeigt über der Anmeldung immer die aktuelle Adresse.
- Bestehende Installationen: `update` für die Konsole, den Installationsbefehl erneut mit derselben Container-ID für
  die Infobox.

## 0.2.1

Rebalancing ausgebaut.

- Käufe werden in ganzen Stücken mit Kursen aus Scalable geplant; der Rest wird auf andere Positionen verteilt,
  zu teure Aktien werden genannt.
- Kapital jederzeit änderbar (Seite *Einstellungen*: einzahlen oder entnehmen). Der Bot führt sein Guthaben mit.
- Eine gesendete Order zählt erst als gekauft oder verkauft, wenn Scalable die Ausführung meldet; stornierte
  Orders geben die Aktie wieder frei.
- Weniger Umschichten: Aktien bleiben bis Rang 30, Abweichungen innerhalb von 25 % des Zielwerts werden nicht
  angefasst. Beides einstellbar.
- Neu wählbar: Trendfilter, Momentum ohne die letzten Tage, Teilverkäufe in Bruchstücken.
- Seite *Backtest*: vergleicht die Varianten auf 6 Jahren Monatskursen.

## 0.2.0

Sicherheit nachgerüstet.

- HTTPS mit eigener Zertifizierungsstelle des Containers, nur TLS 1.3, Schlüsselaustausch post-quanten-hybrid
  (X25519MLKEM768, OpenSSL 3.5). Neue Adresse: `https://<IP>:8443`, Port 8000 leitet weiter.
- Scalable-Sitzung, Stand, Plan und Protokoll verschlüsselt (AES-256-GCM); optionale Master-Passphrase.
- Die Scalable CLI läuft abgeschottet (Landlock).
- Installation und Update nur noch aus signierten Releases, mit Prüfung und Rückfall auf die vorherige Version.
- Gehärtete systemd-Dienste, Prüfung des Host-Namens, Fehlversuchs-Sperre je Gerät, Sitzungsablauf,
  Schwärzung im Protokoll, `momentum backup` und `restore`.
- Debian 13 ist jetzt Voraussetzung.

## 0.1.0

Erste Version.
