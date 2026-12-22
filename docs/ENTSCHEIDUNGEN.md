# Entscheidungen und Annahmen

Stand: Dezember 2026. Die Angaben zu `sc` stammen aus dem Quellcode der Scalable CLI (Stand 14.12.2026, Release
v1.4.0), nicht aus Versuchen mit einem echten Konto.

## Zu `sc`

| Punkt | Befund | Folge in der App |
|---|---|---|
| Bruchstücke beim Kauf | `--amount` wird auf **ganze Stücke abgerundet** (`market_buy_shares_from_amount`); darunter Fehler `order_size_below_one_share`. | Käufe nach Betrag, der Rest bleibt Guthaben. |
| Bruchstücke beim Verkauf | `--shares` nimmt Dezimalzahlen; je nach Depot lehnt `sc` mit `trade_fractional_sell_unsupported` ab. **Am echten Konto ungeprüft.** | Teilverkäufe nur in ganzen Stücken; ein Komplettverkauf nimmt genau den Bestand des Bots. |
| Bestätigungs-ID | `data.confirmation.id`, Form `scb1_…` (keine UUID wie im Prototyp angenommen), 15 Minuten, `expires_at_epoch`. | Wird aus der JSON-Antwort gelesen, nie aus Text. |
| Feldnamen Bestand | `data.result.items[]` mit `isin`, `name`, `quantity`, `valuation`. | Fehlt `items` oder ein Wert: Abbruch statt Raten. |
| Feldnamen Suche | `data.result.items[]` mit `isin`, `name`, `security_type`; nach ISIN sortiert, also **nicht** nach Relevanz. | „Erster US-Treffer“ (Prototyp) wäre Zufall, siehe unten. |
| Übermittlung | `data.result.order_submission.submitted` und `order_id`. | Fehlt `submitted: true`, gilt die Order als unklar. |
| Zugriffsstufe | Die CLI meldet **keine** Stufe. `whoami` kennt nur `session.local_read_only`. | Die App merkt sich, ob eine Order-Vorschau angenommen oder verweigert wurde, und zeigt das auf *Status*. Die Fehlerform bei „Nur lesen“/„Eingeschränkt“ ist unbekannt (Erkennung über Wörter wie 403/forbidden/permission). |
| Fehler | Immer `ok` auswerten, auch bei Exit-Code 0. | so umgesetzt |
| Rate-Limit | `rate_limited` | Mindestens 90 s (oder „retry after“) kein einziger Aufruf; im Hintergrund werden nur Lesebefehle danach wiederholt. |
| Warnhinweis | Vorschau kann `requires_appropriateness_warning_acknowledgement` verlangen. | Eigenes Häkchen, erst dann `--acknowledge-appropriateness-warning`. |

## Orders

- Nach `--confirm` gilt nur eine kurze Liste von Fehlercodes als „sicher nicht gesendet“ (`orders.NOT_SENT`); alles
  andere - Timeout, Netzfehler, Rate-Limit, unbekannter Code, Absturz - ist **unklar**. Die Aktie wird vor dem
  Senden gesperrt, ein Absturz hinterlässt also „unklar“.
- Eine gesendete Order sperrt die Aktie bis Monatsende, eine unklare bis du sie vermerkt hast. So entsteht keine
  Doppelorder, solange die erste noch offen ist. Aufheben geht unter *Plan*.
- Vorschauen liegen nur im Arbeitsspeicher und gehören zur App-Sitzung; nach einem Neustart sind sie weg.
- Eine Orderliste gilt nur am Tag des Abgleichs.
- „Verwerfen“ löscht die Vorschau nur in der App; die ID läuft bei Scalable von selbst ab (die CLI kennt kein
  Verwerfen).

## Eigentum

`state.json → managed` merkt je ISIN, wie viele Stücke der Bot gekauft hat (`shares`) und wie viele davor schon da
waren (`foreign`). Verkaufen kann er höchstens `min(shares, Bestand − foreign)`. Grenzen:

- Als „gekauft“ zählt erst, was Scalable als ausgeführt meldet (`sc broker transaction details` zur Order-ID). Bis
  dahin ist die Aktie gesperrt und das Geld reserviert. Bei einem unklaren Ergebnis gibt es keine Order-ID: dann
  vermerkst du selbst, ob sie ausgeführt wurde.
- Aktiensplits ändern die Stückzahl; der Bot verkauft dann höchstens die alte Zahl (lieber zu wenig).
- Verkaufst du Bot-Aktien selbst, sinkt sein Anteil mit dem Bestand.

## ISIN-Zuordnung

Die S&P-Liste kennt Ticker und Namen, `sc` nur ISINs. Übernommen wird ein Treffer nur, wenn der Name passt (bei
Anteilsklassen auch die Klasse) und genau eine ISIN übrig bleibt; sonst zeigt *Plan* „nicht eindeutig“ und du wählst
selbst (Prüfziffer wird geprüft). Zwei Ticker auf derselben ISIN werden beide verworfen. **Vor der ersten
Bestätigung je Aktie Name und ISIN in der Vorschau vergleichen.**

## Strategie

- Signal wie im Prototyp: adjustierter Schlusskurs (Yahoo) gegenüber dem letzten Kurs vor 182 Tagen.
- Liefern weniger als 90 % der Aktien Kurse, gibt es keinen Plan.
- Negative Gewinne zählen fast als 0; bei weniger als 8 Aktien kann die 13-%-Grenze Geld übrig lassen.
- Kapital: je Kalendermonat einmal festgelegt (Wert der Bot-Positionen, sonst Startkapital), damit eine halb
  ausgeführte Liste nicht schrumpft. Kursgewinne innerhalb des Monats ändern es nicht.

## Technik und Sicherheit

- FastAPI + Jinja2 aus der Repo-Vorlage; Formulare ohne `python-multipart`. Zusätzlich nur `cryptography`
  (AES-GCM, Zertifikate); `sigstore` nur im Prüfer der Releases.
- Zwei Schlüssel-Ebenen (`crypto.py`): Passwort-Hash und Protokoll unter dem Schlüssel des Dienstes (Anmeldung und
  Ereignisse auch im gesperrten Zustand); Sitzung, Stand und Plan unter einem Datenschlüssel, den der
  Dienstschlüssel, mit Passphrase zusätzlich scrypt daraus, umschließt. Ein Passphrasenwechsel ersetzt atomar nur
  diese eine Datei (kein Umverschlüsseln, der Datenschlüssel bleibt).
- **Post-Quanten:** Die Daten sind symmetrisch verschlüsselt (AES-256), dafür braucht es kein neues Verfahren.
  Gefährdet ist der Schlüsselaustausch der Verbindung: TLS 1.3 mit X25519MLKEM768. Erzwungen wird er nicht, weil
  Python bis 3.14 die TLS-Gruppen nicht einstellen kann; OpenSSL 3.5 bevorzugt ihn. CI-Job `post-quantum` prüft die
  Aushandlung. Deshalb Debian 13 (Ubuntu 24.04 hat OpenSSL 3.0).
- **Kein Einmal-Code** für das erste Passwort: Es wird bei der Installation auf der Konsole gesetzt, die App hat
  keine offene Einrichtungsseite.
- Die `sc`-Sitzung wird für jeden Aufruf in ein privates `/tmp` entschlüsselt, danach wieder verschlüsselt und
  gelöscht. Scheitert das Speichern, gilt trotzdem das Ergebnis des Aufrufs (eine gesendete Order bleibt gesendet).
- „Nur Heimnetz“ prüft die Absenderadresse; `X-Forwarded-For` wird nicht geglaubt.
- Installation und Update nehmen nur Releases mit Build-Provenance von `release.yml` auf `main`. Grenze: Die erste
  Installation vertraut den Skripten von `main`; wer `main` ändern kann, kann auch ein Release bauen. Branch-Schutz
  für `main` und die Umgebung `release` sind Einstellungen im Repository.
- `sc` wird nur installiert, wenn die Minisign-Signatur von Scalable und die SHA-256-Summe stimmen.
- Neue Releases von `sc` werden bei `update` übernommen, obwohl Scalable keine stabile JSON-Form garantiert. Zum
  Festhalten: `SC_VERSION=v1.4.0 update`.

## Rebalancing

- **Ganze Stücke:** `sc broker trade buy` nimmt nur ganze Stückzahlen (auch `--amount` rundet ab). Bruchstück-Käufe
  gäbe es nur über Sparpläne; die laufen zu festen Terminen und passen nicht zu „sehen, dann bestätigen“.
- **Guthaben:** Der Bot führt sein eigenes Guthaben (`cash`), weil das Verrechnungskonto auch dein privates Geld
  enthält. Gebucht wird der Betrag, den Scalable zur Ausführung nennt.
- **Puffer und Band** senken die Zahl der Orders. Der Trendfilter ist aus, bis du ihn nach dem Backtest einschaltest.
- **Backtest:** Monatsschlusskurse, heutige Index-Mitglieder (Überlebensverzerrung), USD, keine Steuern.
