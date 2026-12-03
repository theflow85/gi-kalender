<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Test-Fixtures

**Alle Fixtures sind erfunden.** Kanäle, Posttexte, Orte, Titel, Bild-URLs und Tokens sind
ausgedacht; sie bilden nur Struktur und Eigenheiten echter öffentlicher Posts nach (Formate,
Album-Posts, Erinnerungen, Absage-Kette, mehrere Termine pro Post, Tippfehler, harte
Zeilenumbrüche). Ähnlichkeiten mit echten Gruppen oder Veranstaltungen sind nicht beabsichtigt.
Jede Datei ist als erfunden markiert (HTML: Kopfkommentar, JSON: `notes` beginnt mit
`ERFUNDEN`, `sources.yaml`: Kopfkommentar). Nie echte Posts aus privaten Gruppen ins Repo; neue
Fixtures ebenfalls erfinden.

Ausnahme außerhalb dieses Verzeichnisses: Die Dedupe-Testfälle in `tests/test_dedupe.py`
übernehmen Titel und Orte aus dem öffentlichen Feed (Veranstaltungsangaben, keine Personendaten);
erfundene Fälle sind dort mit `ERFUNDEN` markiert.

Die Tests lesen `sources.yaml` in diesem Verzeichnis, nicht die echte Datei im
Repo-Wurzelverzeichnis. Sie enthält erfundene Kanäle `beispielkanal_*`; `beispielkanal_umwelt`
liefert nur Fixtures (wie eine Quelle, die nicht mehr abgerufen wird).

**Lizenz:** wie der Code `AGPL-3.0-or-later` (JSON über [`REUSE.toml`](../../REUSE.toml)).

## `html/<kanal>.html`

Nachbau einer Seite `https://t.me/s/<kanal>` mit je 4 Posts, ausgewählt nach Testfall (Foto
ohne Text, Post ohne Bild, Album mit verschachteltem Textcontainer, gescrubbte Mail, entfernter
Messenger-Link, Antwort mit Zitat, harte Zeilenumbrüche, fett gesetzte Adresse). Seitengerüst und
Klassen wie bei Telegram; Kanalname, Beschreibung, Posttexte, Bild-IDs (`ERFUNDEN-…`) und Tokens
sind erfunden. Zeitstempel und Post-IDs sind frei gewählt.

## `posts/<quelle>_<id>.json`

Ein Post pro Datei: `text` und `image_urls` exakt so, wie der Adapter sie liefert (für Posts,
die auch im HTML-Nachbau stehen, prüft `tests/test_fixtures.py` das), dazu `category`,
`notes` und `expected_events`, optional `expected_cancellations`. Die Sharepics gibt es nicht;
was „auf dem Bild“ steht, beschreibt `notes`.

`expected_events` sind **Soll-Werte, von Hand bestimmt** (Text und beschriebenes Sharepic):

| Feld | Bedeutung |
|---|---|
| `title`, `location` | sinngemäß, kein wörtlicher Abgleich |
| `start`, `end` | `YYYY-MM-DD` (ganztägig/ohne Uhrzeit) oder `YYYY-MM-DDTHH:MM` (Europe/Berlin) |
| `rrule` | nur, wenn der Post eine Regel ausdrücklich nennt |
| `from` | `text`, `image` oder `text+image`: woher die Angaben stammen |

`expected_cancellations` (Kategorie `absage` und Posts mit neuem Datum) beschreibt
Absagen/Verschiebungen früher angekündigter Termine: `kind` (`abgesagt`/`verschoben`),
`title`, `original_date` (`YYYY-MM-DD` oder `null`), `evidence` (wörtliches Zitat) und `from`
(`text`/`image`). Die Spurensuche-Reihe `beispielkanal_umwelt_83` → `84` → `85` (Ankündigung →
Verschiebung ohne Datum → neues Datum) prüft `tests/test_main.py`.

## `erfunden/<name>.json`

Von Hand geschriebene Einzelfälle (gleiches Format wie `posts/`, Kanal `beispielkanal`):

- `radikale_therapiegruppe.json` – regelmäßige Gruppe, die nur das nächste konkrete Treffen
  nennt. Muss genau EIN Event ohne RRULE ergeben (offline: `tests/test_extract.py`,
  live gegen die API: `tests/test_extract_live.py`).
