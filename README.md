<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# gi-kalender

Ein Veranstaltungskalender für Gießen, der sich selbst füllt. gi-kalender liest öffentliche
Telegram-Kanäle von Gruppen und Initiativen aus Gießen, erkennt darin per Sprachmodell
Veranstaltungstermine (aus dem Text und aus Sharepics) und veröffentlicht sie als abonnierbare
Kalender. Er läuft tagsüber stündlich als GitHub Action. Kein Mensch prüft die Termine von
Hand: Jeder Termin wird maschinell eingestuft und landet in einem von zwei Hauptkalendern.

| Kalender | Inhalt |
|---|---|
| `giessen.ics` | Termine, bei denen alle Prüfungen bestanden sind (Datum belegt, Ort genannt, …) |
| `giessen-unsicher.ics` | Quarantäne: Termine, bei denen mindestens eine Prüfung anschlägt. Die Gründe stehen in der Beschreibung. |
| `kanal-<id>.ics` | Die geprüften Termine eines einzelnen Kanals |
| `kategorie-<name>.ics` | Die geprüften Termine aller Kanäle einer Kategorie |
| `kanal-<id>-unsicher.ics` | Nur für Quellen mit `gesamtfeed: false`: deren unsichere Termine |

Jeder Termin trägt als Kategorien (`CATEGORIES`) den Namen seines Kanals und dessen Kategorie.

Die Startseite `index.html` zeigt die geprüften Termine der nächsten 60 Tage nach Tagen
gruppiert (filterbar nach Kanal, druckbar als Aushang der nächsten 14 Tage) und
bietet für jeden Kalender Abo-Knöpfe für Apple, Google, Outlook und Android sowie einen QR-Code.
Dieselben Termine gibt es als offene Daten in `termine.json` und als Atom-Feed `termine.xml`
(siehe [Offene Daten](#offene-daten)).

Jeder Termin verlinkt auf den Telegram-Post, aus dem er stammt. Bilder werden nicht
übernommen; hatte der Post ein Sharepic, steht in der Beschreibung „Sharepic im Originalpost“
mit dem Link. Kündigen mehrere Posts denselben Termin an, auch in verschiedenen Kanälen und mit
leicht anderem Titel oder Ort, erscheint er einmal mit allen Quellen (in Zweifelsfällen
entscheidet einmal das Sprachmodell). Sagt ein Kanal einen Termin später ab oder verschiebt ihn,
wird er im Kalender als abgesagt markiert und verschwindet nach einer Woche ganz.

## Schutz vor Missbrauch

- **Gelöschte und bearbeitete Posts:** Bei jedem Lauf wird für alle künftigen Termine geprüft,
  ob der Telegram-Post noch existiert. Ist er gelöscht, verschwindet der Termin sofort aus allen
  Kalendern. Wurde er bearbeitet, wird er neu ausgewertet.
- **Inhaltsprüfung:** Das Sprachmodell prüft jeden Post zugleich auf menschenverachtende,
  rassistische, antisemitische, extrem rechte oder gewaltverherrlichende Inhalte, Aufrufe zu
  Gewalt und die Veröffentlichung privater Adressen oder Daten. Solche Termine erscheinen in
  keinem Kalender, auch nicht im unsicheren.
- **Karenzzeit:** Für einzelne Kanäle kann eingestellt werden, dass Termine erst nach einer
  Wartezeit erscheinen (und nur, wenn der Post dann noch existiert).
- **Notbremse:** Ein Kanal kann pausiert werden; seine Termine verschwinden dann aus den
  Kalendern. Einzelne Termine oder ganze Kanäle lassen sich über einen manuellen Lauf sofort
  sperren.
- Gesperrte und gelöschte Termine werden dem Betreiber gemeldet (ohne Posttext).

Alle Angaben ohne Gewähr. Im Zweifel gilt der verlinkte Originalpost.

## Abonnieren

Die Kalender liegen auf GitHub Pages. Eine Übersicht aller Kalender mit Abo-Links steht unter
<https://theflow85.github.io/gi-kalender-feed/>; dort gibt es für jeden Kalender Knöpfe für
Apple, Google, Outlook und Android (ICSx⁵), die Adresse zum Kopieren und einen QR-Code.

- Geprüft: `https://theflow85.github.io/gi-kalender-feed/giessen.ics`
- Unsicher: `https://theflow85.github.io/gi-kalender-feed/giessen-unsicher.ics`
- Einzelne Kanäle und Kategorien: siehe Übersicht

Die Adresse als **Abonnement** eintragen, nicht als Datei importieren, sonst gibt es keine
Aktualisierungen:

- **Google Kalender** (im Browser): Weitere Kalender „+“ → „Per URL“ → Adresse einfügen.
  Google aktualisiert abonnierte Kalender nur alle paar Stunden bis einmal am Tag.
- **Apple Kalender**: Ablage → Neues Kalenderabonnement (macOS) bzw. Einstellungen →
  Kalender → Accounts → Account hinzufügen → Andere → Kalenderabo hinzufügen (iOS).
  Alternativ die Adresse mit `webcal://` statt `https://` öffnen.
- **Thunderbird**: Auf der Startseite den Knopf „Apple / iPhone / Mac / Thunderbird“ nehmen
  (öffnet das Abo direkt, wenn Thunderbird für `webcal://`-Links eingerichtet ist), sonst
  Neuer Kalender → Im Netzwerk → Adresse einfügen.
- **Android** ohne Google-Konto: z. B. mit ICSx⁵.

Wer den unsicheren Kalender zusätzlich abonniert, sieht mehr Termine, muss sie aber selbst
am Originalpost prüfen. Die Titel tragen dort das Präfix `[unsicher]`.

## Offene Daten

Neben den Kalendern liegen im Feed-Verzeichnis:

- `termine.xml` – Atom-Feed „Neue Termine“ für Feedreader: je Termin ein Eintrag, neueste
  zuerst (nach Zeitpunkt des Quellposts), höchstens 100. Ein wiederkehrender Termin erscheint
  einmal, mit seinem nächsten Vorkommen.
- `termine.json` – dieselben Termine wie die Startseite: geprüfte Termine von heute bis
  heute + 60 Tage, wiederkehrende als einzelne Vorkommen, sortiert nach Tag und Uhrzeit.
  Beide Dateien werden mindestens einmal am Tag neu erzeugt.

Schema von `termine.json` (Version 1):

| Feld | Typ | Bedeutung |
|---|---|---|
| `schema` | Zahl | Schema-Version, derzeit `1` |
| `stand` | Datum | Tag der Erzeugung (`YYYY-MM-DD`, Europe/Berlin) |
| `zeitzone` | Text | `Europe/Berlin` |
| `zeitraum` | Objekt | `von`, `bis` (Datum, beide inklusiv) |
| `quelle` | Text oder `null` | Adresse der Startseite |
| `lizenz_hinweis` | Text | Hinweis: maschinell erstellt, ohne Gewähr |
| `kontakt` | Text | Kontakt und Opt-out |
| `termine` | Liste | Termine, siehe unten |

Je Termin:

| Feld | Typ | Bedeutung |
|---|---|---|
| `id` | Text | Anker auf der Startseite; bei wiederkehrenden Terminen mit `-YYYYMMDD` je Vorkommen |
| `uid` | Text | UID des Termins in den `.ics`-Feeds (bei Vorkommen einer Serie gleich) |
| `titel` | Text | Titel (Rohtext, nicht HTML-kodiert) |
| `beginn` | Text | ISO 8601: `YYYY-MM-DDTHH:MM:SS+01:00` oder bei ganztägigen/ohne Uhrzeit `YYYY-MM-DD` |
| `ende` | Text oder `null` | wie `beginn`; bei ganztägigen der letzte Tag (inklusiv); `null`, wenn unbekannt |
| `ganztaegig` | bool | `true`, wenn keine Uhrzeit bekannt ist |
| `ort` | Text oder `null` | Ort, wie im Post genannt |
| `beschreibung` | Text oder `null` | Kurzbeschreibung |
| `status` | Text | `findet_statt`, `abgesagt` oder `verschoben` |
| `absage_quelle` | Text oder `null` | Link auf den Post mit der Absage/Verschiebung |
| `wiederkehrend` | bool | Vorkommen eines wiederkehrenden Termins |
| `rrule` | Text oder `null` | Wiederholungsregel (RFC 5545) bei wiederkehrenden Terminen |
| `quellen` | Liste von Text | Links auf alle Quellposts |
| `kanaele` | Liste | je Kanal `id`, `name`, `kategorie` (Text oder `null`) |
| `url` | Text oder `null` | Link auf den Termin auf der Startseite |

Neue Felder können hinzukommen, ohne dass sich `schema` ändert; Änderungen an bestehenden
Feldern erhöhen die Version.

## Opt-out

Wer nicht im Kalender auftauchen möchte, hat drei Möglichkeiten:

1. **Hashtag:** `#nichtimkalender` irgendwo im Telegram-Post. Der Post wird dann gar nicht erst
   ausgewertet. Steht der Hashtag nur auf dem Sharepic, wird der Termin nicht veröffentlicht.
2. **Absender sperren:** Ein ganzer Kanal oder Absender kommt auf die Blockliste; seine Posts
   werden ignoriert.
3. **Einzelnen Termin sperren:** Ein bestimmter Termin wird über seine UID (steht im
   Kalendereintrag) aus allen Kalendern entfernt.

Für 2. und 3. bitte ein Issue im Feed-Repo anlegen:
<https://github.com/theflow85/gi-kalender-feed/issues>. Ein Opt-out entfernt Termine aus allen
Kalendern, auch bereits veröffentlichte. Die Listen liegen in einem privaten Repo
(Vorlage: [`optout.example.yaml`](optout.example.yaml)).

## Datenschutz

- Gelesen werden nur **öffentliche** Kanäle, die in [`sources.yaml`](sources.yaml) stehen.
- Telefonnummern, Mailadressen sowie @-Handles und t.me-Links von Privatpersonen werden
  entfernt, **bevor** ein Text an das Sprachmodell geht, und noch einmal aus dessen Antwort.
  Gespeichert wird nur bereinigter Text.
- Dieses Repo enthält nur Code. Verarbeitungsstand und Opt-out-Listen liegen in einem privaten
  Repo.
- Die Logs der Action sind öffentlich und enthalten nur Zahlen, Post-IDs und UIDs, nie
  Posttexte, Titel oder Absender. Die Job-Summary des regulären Laufs nennt gesperrte Termine
  nur mit UID, Datum, Quelle und Grund. Die manuelle Probe (`probe.yml`) zeigt Titel, Ort und
  Link nur für Termine, die ohnehin in einem öffentlichen Kalender stünden; gesperrte, per
  Opt-out entfernte, pausierte oder noch in der Karenzzeit befindliche Termine nur als Anzahl
  mit Grund.

## Selbst betreiben

Voraussetzungen: ein privates Repo `<owner>/gi-kalender-state` (mit mindestens einem Commit,
z. B. einer `optout.yaml` nach der Vorlage), ein öffentliches Repo `<owner>/gi-kalender-feed`
mit aktiviertem GitHub Pages, und in diesem Repo die Secrets `PUSH_TOKEN` (Schreibzugriff auf
die Inhalte beider Repos und auf die Issues des State-Repos) und `ANTHROPIC_API_KEY`.

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m gi_kalender run --dry-run --limit 5   # nur abrufen, kein LLM, schreibt nichts
.venv/bin/pytest
```

Quellen stehen in [`sources.yaml`](sources.yaml), je mit `name` und `kategorie`, optional
`kuerzel` (Kürzel auf der Startseite, sonst aus dem Namen abgeleitet),
`delay_min` (Karenzzeit in Minuten), `paused: true` (Notbremse) und `gesamtfeed: false`
(Default `true`: die Termine der Quelle erscheinen nur in `kanal-<id>.ics` und
`kanal-<id>-unsicher.ics`, nicht in den Gesamtkalendern, Kategorie-Feeds, `termine.json`/`termine.xml`
und der Terminliste; die Startseite führt `kanal-<id>.ics` unter „Weitere Kalender“, den Unsicher-Feed nicht, und ihre Termine werden
nicht mit denen anderer Quellen zusammengeführt); `output.feed_url` ist die
öffentliche Adresse der Feeds für die Abo-Links und QR-Codes der Startseite, `output.noindex`
(Default `true`) hält Suchmaschinen von der Startseite fern, `output.code_url` verlinkt den
Quellcode in der Fußzeile; ist es ein öffentliches GitHub-Repo, zeigt die Startseite per JS
zusätzlich „zuletzt geprüft“ (letzter erfolgreicher Lauf von `run.yml` laut GitHub-API). `output.show_categories` (Default `false`) zeigt auf der Startseite
zusätzlich den Kategorie-Filter und die Kategorie-Feeds; ausgeschaltet entstehen die
`kategorie-<slug>.ics` trotzdem, stehen aber nicht auf der Seite.

Sperren: `run.yml` manuell starten und im Feld „sperren“ eine Event-UID (aus dem
Kalendereintrag) oder eine Quellen-ID aus `sources.yaml` eintragen. Der Lauf schreibt den
Eintrag in `state/optout.yaml` und baut die Feeds sofort neu. Lokal:

```bash
.venv/bin/python -m gi_kalender sperren 0123456789abcdef0123@gi-kalender
```

Werden in einem Lauf Termine gesperrt oder als gelöscht erkannt, stehen sie in der
Job-Summary (UID, Datum, Quelle, Grund; ohne Titel, weil die Logs öffentlich sind), der Lauf
endet mit einer Warnung, und im privaten State-Repo entsteht ein Issue mit den Details.

Workflows: `run.yml` (stündlich 6–20 Uhr UTC und manuell; ohne neue Posts endet ein Lauf nach
dem Abruf und der Prüfung auf gelöschte oder bearbeitete Posts, einmal am Tag werden die Feeds
trotzdem neu erzeugt; Eingänge `limit` und `sperren`), `test.yml` (Tests, ruff und actionlint
bei jedem PR),
`smoke.yml` und `probe.yml` (manuelle Live-Proben; `probe.yml` liest dazu `optout.yaml` aus dem
State-Repo). Architektur und Regeln:
[CLAUDE.md](CLAUDE.md).

## Mitmachen

Fehler, Kanalvorschläge und Pull Requests sind willkommen, siehe
[CONTRIBUTING.md](CONTRIBUTING.md).

## Lizenz

Copyright (C) 2026 gi-kalender-Mitwirkende.

Der Code steht unter der [GNU Affero General Public License v3.0 oder später](LICENSE)
(`AGPL-3.0-or-later`). Wer eine veränderte Version als Dienst betreibt, muss deren
Quellcode den Nutzerinnen und Nutzern zugänglich machen. Jede Datei trägt dazu einen
`SPDX-License-Identifier`; Dateien ohne Kommentarmöglichkeit deckt [`REUSE.toml`](REUSE.toml) ab.

Die Test-Fixtures sind erfunden und stehen ebenfalls unter der AGPL. Die erzeugten Kalender
(nicht Teil dieses Repos) enthalten Angaben aus fremden Posts und verlinken jeweils auf die
Quelle.
