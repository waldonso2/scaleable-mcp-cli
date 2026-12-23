# Erster Test mit echtem Konto

Ziel: prüfen, was nur mit deinem Konto prüfbar ist. **Bis Schritt 6 wird nichts bestätigt.**

## 1. Vorbereitung
- [ ] *Agentic Investing*: CLI aktiviert, Zugriffsstufe notiert.
- [ ] App erreichbar, Login funktioniert, `momentum notify-test` kommt an.

## 2. Anmelden
- [ ] App → *Einstellungen → zur Anmeldung*: Link und Code erscheinen, Bestätigung klappt, *Status* zeigt „angemeldet“.

## 3. Feldnamen prüfen (`momentum discover`, im Container)
- [ ] `broker holdings`: Liste unter `data.result.items` mit `isin`, `quantity`, `valuation` in Euro.
- [ ] `broker search`: Treffer mit `isin`, `name`.
- [ ] Meldet `sc` mehrere Depots (`broker_context_missing`):
      `runuser -u momentum -- env HOME=/var/lib/momentum/sc XDG_CONFIG_HOME=/var/lib/momentum/sc sc broker portfolios`
      und danach ebenso `… sc broker context select --portfolio-id <ID>`.

## 4. Plan
- [ ] *Plan neu berechnen* läuft durch (Yahoo liefert Kurse).
- [ ] *Depot*: deine ETFs und Aktien stehen unter „werden nie angefasst“.
- [ ] Jede ISIN in der Auswahl gehört zur richtigen Firma; „nicht eindeutig“ von Hand setzen.

## 5. Vorschauen (immer **Verwerfen**)
- [ ] Kauf-Vorschau: Stückzahl wie in der Orderliste, der Betrag passt zum geschätzten.
- [ ] Kosten, Hinweise und Warnungen sind vollständig; ISIN und Name stimmen.
- [ ] Teure Aktie: Meldung „below one share“ statt Vorschau.
- [ ] *Status* → Zugriffsstufe: „Order-Befehle wurden angenommen“. Bei Stufe „Nur lesen“ sollte „verweigert“
      erscheinen - wenn nicht, den Wortlaut aus dem *Protokoll* notieren.
- [ ] Bruchstück-Verkauf nur als Vorschau prüfen, falls du ein Bruchstück einer Aktie hältst (im Container, als
      Nutzer `momentum`, **ohne** `--confirm`): `sc broker trade sell --isin <ISIN> --shares 0.5 --order-type market`

## 6. Erste echte Order (deine Entscheidung)
- [ ] Die kleinste Kauf-Order wählen, US-Börse offen, Vorschau lesen, bestätigen.
- [ ] In der Scalable-App: genau **eine** Order, richtige Aktie, richtige Stückzahl.
- [ ] App: Meldung „übermittelt“, Eintrag im *Protokoll*; nach Ausführung und „Mit Depot abgleichen“ steht die
      Aktie unter „Vom Bot verwaltet“, *Plan* zeigt „ausgeführt“ und *Einstellungen* das verringerte Guthaben.
