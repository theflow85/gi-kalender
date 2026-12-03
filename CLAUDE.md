<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# gi-kalender

## Ziel

Eine Pipeline liest öffentliche Telegram-Kanäle aus Gießen (Text und Sharepics), extrahiert per
LLM Veranstaltungstermine und veröffentlicht abonnierbare ICS-Kalender:

- `giessen.ics` – maschinell als **geprueft** eingestufte Events
- `giessen-unsicher.ics` – Quarantäne für **unsicher** eingestufte Events
- `kanal-<id>.ics` – geprüfte Events einer Quelle (je Eintrag in `sources.yaml`)
- `kategorie-<slug>.ics` – geprüfte Events aller Quellen einer Kategorie
- `kanal-<id>-unsicher.ics` – nur für Quellen mit `gesamtfeed: false`: deren unsichere Events
- `index.html` – Landingpage nach `design/landing.html`: nächste Termine (geprüft, heute bis
  +60 Tage, nach Tag gruppiert, RRULE als Vorkommen, Filter, Anker `#<id>`, Einzeltermin für
  Google/`.ics`), Abo-Knöpfe je Feed mit QR-Code (segno), Drucklayout (14 Tage), nur hell.
  Kategorien (Filter, Kategorie-Feeds) nur mit `output.show_categories: true`; sonst zeigt die
  Seite nur die Kanäle, die Kategorie-Feeds entstehen trotzdem
- `termine.json` (offene Daten, Schema in der README) und `termine.xml` (Atom „Neue Termine“)

## Architektur (verbindlich)

- Python 3.12, Paket `gi_kalender` im src-Layout (`src/gi_kalender/`), `pyproject.toml` mit
  Extra `[dev]`, `license = "AGPL-3.0-or-later"`.
- **Jede Quelldatei beginnt mit `# SPDX-License-Identifier: AGPL-3.0-or-later`**
  (Markdown/HTML: `<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->`, YAML/TOML: `# …`, CSS: `/* … */`, JS: `// …`;
  JSON-Fixtures über `REUSE.toml`). `tests/test_project.py` prüft das.
- Dieses Repo ist der **Code** und wird öffentlich. Hier liegen NIE Daten, echte Absendernamen
  oder Schlüssel.
- Läuft als GitHub Action (Cron stündlich 6–20 Uhr UTC + `workflow_dispatch`). Kein Docker,
  kein Server. Ohne neue Posts endet ein Lauf früh (siehe Bau-Reihenfolge 6).
- **State** liegt im privaten Repo `<user>/gi-kalender-state`. Die Action checkt es nach
  `./state` aus und committet dorthin zurück. Pfad: `STATE_DIR` in `config.py`
  (Default `./state`, per Umgebungsvariable überschreibbar). `state/` steht in `.gitignore`.
  - `seen.json` – bereits verarbeitete Posts, Zeitpunkt des ersten Fehlschlags je Post
    (`failures`), Tag und Fingerabdruck der letzten Feed-Erzeugung (`feeds_built_on`,
    `feeds_hash`), LLM-Antworten auf Dedupe-Grenzfälle (`same_event`, Schlüssel `<uid>|<uid>`)
  - `events.json` – alle Events mit Status, Gründen, Fingerabdruck des Quellposts (`post_hash`)
    und Postzeit (`posted_at`)
  - `optout.yaml` – Absender-Blockliste und gesperrte Event-UIDs (Vorlage: `optout.example.yaml`);
    `python -m gi_kalender sperren` schreibt sie
- **Meldungen:** Ein Lauf, der Events sperrt (problematischer Inhalt, gelöschter Quellpost,
  Opt-out), schreibt UID/Datum/Quelle/Grund in die Job-Summary (öffentlich, daher ohne Titel),
  gibt eine `::warning` aus (kein Fehler) und legt über `ALERT_PATH` einmal ein Issue im privaten
  State-Repo an (Titel, Datum, Quelle, Grund, Links, nie Posttext). `PUSH_TOKEN` braucht dort
  Schreibrecht auf Issues.
- **Feeds** (alle `.ics` und `index.html`) schreibt der Lauf nach `FEED_DIR` (Default `./feed`;
  in der Action `feed-out/`, steht in `.gitignore`). Die Action kopiert sie ins öffentliche Repo
  `<user>/gi-kalender-feed` (GitHub Pages) und löscht dort `.ics`-Dateien, die nicht mehr
  erzeugt werden.
- Ein Token für State- und Feed-Repo: Secret `PUSH_TOKEN`.
- **LLM** hinter dem Interface `llm.base.LLMClient`. Implementierung `llm.anthropic_client`:
  Anthropic-API, Standardmodell `config.LLM_MODEL_DEFAULT`, Eskalation unsicherer Events an
  `config.LLM_MODEL_ESCALATION`, Dedupe-Grenzfälle an `config.LLM_MODEL_SAME_EVENT`
  (`LLMClient.same_event`), Key aus `ANTHROPIC_API_KEY`.
  **Modell-IDs stehen ausschließlich in `config.py`.**
- **Quellen-Adapter** hinter dem Interface `sources.base.SourceAdapter`, registriert in
  `sources/__init__.py`. v1: `telegram_public` (liest `https://t.me/s/<username>`; Einzelabruf
  `https://t.me/<username>/<id>?embed=1`). Nach `fetch` stehen alle Posts der gelesenen Seiten in
  `observed`; `lookup(post_id)` liefert Post, None (gelöscht: „Post not found“) oder `FetchError`.
  Später: Bot-Adapter für weitergeleitete Posts.
- Konfiguration der Quellen: `sources.yaml` (öffentliche Kanäle mit `name` und `kategorie`
  (beides bei jeder Quelle pflegen), optional `kuerzel` (Kürzel auf der Startseite), `delay_min` (Karenzzeit in Minuten, Default 0),
  `paused` (Notbremse) und `gesamtfeed` (bool, Default true; `false` = Events NUR in
  `kanal-<id>.ics`/`kanal-<id>-unsicher.ics`: nicht in `giessen*.ics`, Kategorie-Feeds,
  `termine.json`/`termine.xml`, Terminliste; Index-Bereich „Weitere Kalender“ nur mit `kanal-<id>.ics`, der Unsicher-Feed steht nicht auf der Seite; kein Dedupe mit
  anderen Quellen via `dedupe(isolated=…)`; Missbrauchsschutz, Opt-out, Karenzzeit, Notbremse
  gelten unverändert), `public_handles`, `output.contact`, `output.feed_url` für die Abo-Links in
  `index.html`, `output.noindex` (Default true), `output.code_url`, `output.show_categories` (Default false)). Die Tests nutzen `tests/fixtures/sources.yaml`, nie die echte Datei.

### Module

| Modul | Zweck |
|---|---|
| `config.py` | Pfade, Modell-IDs, Schwellwerte, Laden von `sources.yaml`, `slugify` |
| `models.py` | `Post` (`text_hash`), `ExtractedEvent`/`Cancellation`/`Extraction` (LLM-Ausgabe inkl. `problematic`), `Event` (mit `Status`, `more_sources`, `cancelled`, `origin_uid`, `post_hash`, `posted_at`, `problem`), `OptOut`, `make_uid`; `Event.links`/`source_ids` (alle Quellposts eines zusammengeführten Events) |
| `pii.py` | PII-Scrubber |
| `validate.py` | Einstufung geprueft/unsicher, Opt-out-Prüfungen, `block` (Status `gesperrt` mit Grund) |
| `prompts/extract.md` | System-Prompt für die Extraktion (inkl. Inhaltsprüfung, Regel 13) |
| `prompts/same_event.md` | System-Prompt für Dedupe-Grenzfälle („gleiche Veranstaltung?“) |
| `sources/` | Adapter-Interface (`fetch`, `observed`, `lookup`) + `telegram_public` |
| `llm/` | LLM-Interface (`LLMClient.extract`, `LLMClient.same_event`, `LLMError`), Anthropic-Implementierung (Tool-Use mit `strict`-Schema, gecachter System-Prompt), `images.py` (Sharepics laden/verkleinern) |
| `extract.py` | Post → Scrubber → Vorfilter → LLM → Scrubber → Einstufung → Eskalation → Inhaltsprüfung |
| `ics.py` | Alle Feeds (`feed_specs`, `build_feeds`, `render_feeds` inkl. Seite/JSON/Atom, `feeds_digest`, `write_feeds`), `CATEGORIES`, `publishable` (Opt-out, gesperrt, pausierte Quellen, Karenzzeit) |
| `agenda.py` | Termine der Ansicht (`agenda`, `Occurrence`, RRULE-Vorkommen über dateutil), Kanal-Kürzel aus dem Namen oder `kuerzel` (`channels`, `badge_from_name`), Kategorie-Buchstaben (`category_letters`, nur mit `show_categories`), `termine.json` (`to_json`), `termine.xml` (`to_atom`) |
| `landing.py` + `web/` | Landingpage `index.html` (`build_page`), Abo- und Einzeltermin-Links, QR-Codes; CSS/JS in `web/landing.css`/`landing.js` (inline eingebettet) |
| `store.py` | `seen.json` / `events.json` / `optout.yaml` lesen und atomar schreiben, Aufräumen, Migration alter Fehlerzähler |
| `probe.py` | Live-Probe für `.github/workflows/probe.yml` (keine State-Änderung; liest `optout.yaml`; Titel in der Job-Summary nur für `ics.publishable`-Events, sonst Anzahl je Grund) |
| `dedupe.py` | Duplikate über Posts und Quellen hinweg zusammenführen (`dedupe`, `title_similarity`, `locations_match`), Quellpost abkoppeln (`detach_post`), Absagen/Verschiebungen anwenden (`apply_cancellations`) |
| `__main__.py` | Einstiegspunkt `python -m gi_kalender run [--dry-run] [--limit N]` und `sperren <UID oder Quellen-ID>`; Quellposts prüfen (`check_sources`), Meldungen (`report_alerts`) |

## Regeln (verbindlich)

1. **PII-Scrubber vor dem LLM.** `pii.scrub` (Telefonnummern, Mailadressen, @-Handles und
   t.me-Links von Privatpersonen) läuft VOR jedem LLM-Aufruf. Gespeichert wird nur gescrubbter
   Text. Handles der Quellkanäle und `public_handles` bleiben stehen.
2. **Test-Fixtures** sind erfunden und als erfunden markiert (Kanäle `beispielkanal_*`, siehe
   `tests/fixtures/README.md`); sie bilden nur Struktur und Eigenheiten echter Posts nach. Nie
   echte Posts, schon gar nicht aus privaten Gruppen, ins Code-Repo. Einzige Ausnahme: Titel und
   Orte der Dedupe-Testfälle in `tests/test_dedupe.py` (öffentlicher Feed, keine Personendaten).
3. **Vorfilter** verwirft nur Werbung und sehr kurze Nachrichten ohne Terminbezug.
4. **Kein Mensch im Loop:** `validate.py` stuft jedes Event maschinell als `geprueft` oder
   `unsicher` ein. Jede anschlagende Regel hinterlässt einen Grund in `Event.reasons`.
5. **Permalink:** Jedes Event verlinkt auf den Quellpost.
6. **Opt-out dreistufig:** Hashtag `#nichtimkalender` im Post, Absender-Blockliste und
   Event-Sperrliste aus `state/optout.yaml`. Opt-out entfernt ein Event aus allen Feeds.
7. **RRULE** nur, wenn der Post eine Regel ausdrücklich nennt. Ein Post über eine regelmäßige
   Gruppe mit nur einem konkreten Datum ergibt EIN Event.
8. **Schutz vor Missbrauch.** Gesperrte Events (`gesperrt`: Opt-out, `inhalt_problematisch`,
   `quelle_geloescht`) erscheinen in keinem Feed, auch nicht im Unsicher-Feed. Gelöschte
   Quellposts wirken sofort, auch im frühen Abbruch. Pausierte Quellen und Events in der
   Karenzzeit erscheinen nicht. Meldungen enthalten nie Posttext; die öffentliche Job-Summary
   auch keinen Titel.

## Bau-Reihenfolge

1. **fetch** (fertig) – `sources/telegram_public.py`: `https://t.me/s/<username>` mit httpx laden,
   mit selectolax parsen (Text, Sharepic-URLs, Permalink, Zeitstempel UTC), Paging über
   `?before=`, `fetch(seen, since_id)`. Max. 1 Request/s (global), User-Agent mit
   `output.contact`, 2 Wiederholungen. Der Adapter scrubbt den Text selbst; ungescrubbter Text
   verlässt ihn nie. Atomar: bei Fehler `FetchError`, keine Teilergebnisse. Keine Posts auf der
   ersten Seite oder ein nicht parsebarer Post: `ParseError` (Unterklasse von `FetchError`),
   nie ein stilles leeres Ergebnis. Rauchtest live: `.github/workflows/smoke.yml`
   (nur `workflow_dispatch`, keine Secrets, loggt nur Zahlen).
2. **store** (fertig) – `seen.json` / `events.json` in `STATE_DIR` lesen und schreiben (atomar).
3. **llm/extract** (fertig) – `AnthropicClient.extract(post, model)` lädt bis zu 4 Sharepics
   selbst (verkleinert, base64) und liefert Termine über das Tool `termine_melden`
   (`strict: true`, Schema = `ExtractedEvent`, pydantic prüft nach). System-Prompt gecacht;
   Bezugspunkt für relative Angaben ist das Postdatum. `extract.extract_post`: Scrubber vor dem
   LLM und über Titel/Beschreibung/Ort/Beleg der Ausgabe, Vorfilter, Opt-out, Einstufung.
   Eskalation: Ist ein Event `unsicher`, extrahiert das Eskalationsmodell den Post einmal
   unabhängig; ein dabei `geprueft` eingestuftes Event zum selben Termin ersetzt es, sonst bleibt
   es `unsicher` (Grund `eskalation_nicht_bestaetigt`). Tests offline mit Fake-LLM und festem
   „Jetzt“; Live-Probe: `.github/workflows/probe.yml` (nur `workflow_dispatch`).
4. **validate + ics** (fertig) – Einstufung, dann ICS-Erzeugung mit icalendar (beide Feeds,
   `URL` = Permalink, `RRULE` übernehmen, `output.contact` im Feed).
5. **dedupe + main + workflow** (fertig) – `dedupe.py`: zusammenführen (seit Schritt 7 v2, siehe
   dort; UID des ältesten, übrige Permalinks in `more_sources`). Absagen/Verschiebungen meldet das LLM im Feld
   `cancellations` des Tools; ein früheres Event derselben Quelle mit passendem Titel (und altem
   Datum, falls genannt; ohne Datum nur bei eindeutigem Treffer) bekommt `cancelled` und steht
   `CANCELLED_VISIBLE_DAYS` lang mit `STATUS:CANCELLED` im Feed, danach nicht mehr.
   `__main__.py`: `python -m gi_kalender run [--dry-run] [--limit N]`; eine ausgefallene Quelle
   oder ein LLM-Fehler stoppt die anderen Quellen nicht, ergibt aber Exit-Code 1. Bei einem
   LLM-Fehler bricht die Quelle vor dem Post ab (sonst stiege `since_id` darüber hinweg);
   scheitert er erneut und liegt sein erster Fehlschlag mehr als `LLM_POST_FAILURE_WINDOW_H`
   (24) Stunden zurück, wird er übersprungen (Zeitstempel `failures` in `seen.json`, im Log nur
   die Post-ID; alte Zähler werden beim Laden zum Ladezeitpunkt migriert).
   `.github/workflows/run.yml` (Cron `17 6-20 * * *` + `workflow_dispatch`), `test.yml`
   (pytest, ruff und actionlint bei jedem PR). Fremde Actions und Werkzeuge sind auf
   Commit-SHAs gepinnt.
6. **Feeds pro Kanal/Kategorie + stündlicher Lauf** (fertig) – `ics.feed_specs`: Hauptfeeds,
   `kanal-<id>.ics` je Quelle, `kategorie-<slug>.ics` je Kategorie (nur `geprueft`; ein
   zusammengeführtes Duplikat steht in jedem beteiligten Kanal- und Kategorie-Feed).
   `X-WR-CALNAME` = `name` der Quelle (sonst die ID) bzw. „Gießen: <Kategorie>“. Jedes Event
   trägt `CATEGORIES` mit Quellnamen und Kategorien. `index.html` ohne externe Ressourcen,
   deterministisch. Früher Abbruch: Liefert keine Quelle eine neue Post-ID, endet der Lauf nach
   dem Abruf ohne LLM, ohne Feeds und ohne Schreibzugriff („keine neuen Posts“); ist
   `feeds_built_on` nicht heute (Europe/Berlin), werden die Feeds ohne LLM trotzdem neu erzeugt
   (mit Seite, JSON und Atom; diese hängen nur vom Datum ab. Ausnahme: die Uhrzeit beim „Stand“ der
   Seite, zwischen `landing.STAND_START`/`STAND_END`; `feeds_digest` übergeht sie).
   „zuletzt geprüft“ holt das Inline-Skript beim Öffnen von der GitHub-API (letzter erfolgreicher
   `run.yml`-Lauf im Repo aus `output.code_url`; einzige Anfrage nach außen, braucht ein
   öffentliches Code-Repo; ohne Antwort bleibt nur der feste Stand).
7. **Dedupe v2 + Schutz vor Missbrauch** (fertig)
   - Dedupe quellenübergreifend: Kandidaten mit gleichem Start (Datum + Uhrzeit; fehlt bei einem
     die Uhrzeit, gleiches Datum), nie aus demselben Post. Ort: aus jedem Ort ein
     Adressschlüssel (Straßenname ohne Leerzeichen und ohne „straße/str“ plus Hausnummer,
     `address_key`); haben beide einen, entscheidet Gleichheit. Sonst passt der Ort, wenn die
     Ortsnamen ein Wort gemeinsam haben (ohne PLZ, Stadtname, Füllwörter); fehlender Ort passt.
     Titel: aussagekräftige Wörter (Stoppwörter raus, grobe Grundform, Komposita, Wortstamm über
     5 gleiche Anfangsbuchstaben irgendwo im anderen Wort), Anteil an der kleineren Menge; ab
     `DEDUPE_TITLE_SIMILAR` zusammenführen, ab `DEDUPE_TITLE_BORDERLINE` einmal
     `LLMClient.same_event` fragen (Antwort in `seen.json`, LLM-Fehler wird nicht gemerkt),
     darunter getrennt. Ausnahme gleiche Quelle: gleiche Quelle + gleiches Datum + gleiche
     Uhrzeit (beide mit Uhrzeit) + Ort passt → auch unter `DEDUPE_TITLE_BORDERLINE` einmal das
     LLM fragen; über Quellen hinweg bleibt die Titelbedingung. Ein Event tritt einer Gruppe nur
     bei, wenn es zu jedem Mitglied passt. Inhalt: RRULE vor Einzelvorkommen, dann Status, dann
     mit Uhrzeit, dann ältestes; längste Beschreibung gewinnt. Die Lauf-Ausgabe nennt Zusammenführungen und LLM-Grenzfälle.
   - Quellposts prüfen: In jedem Lauf (auch im frühen Abbruch) für alle künftigen Events (RRULE
     immer) aus `observed`, sonst per `lookup` (höchstens `SOURCE_CHECK_MAX_LOOKUPS` je Quelle).
     Gelöscht → `detach_post`; Events ohne weitere Quelle `gesperrt` mit `quelle_geloescht`.
     Anderer `text_hash` → Post neu extrahieren (LLM), alte Events des Posts weichen (gleiche
     UIDs). Fehlt `post_hash` (alte Events), wird er nachgetragen. Unklarer Einzelabruf ändert
     nichts.
   - Inhaltsprüfung im Tool (`problematisch`, `grund`): problematischer Post → alle Events
     `gesperrt` (`inhalt_problematisch`, gescrubbte Begründung in `Event.problem`), Absagen
     verworfen, keine Eskalation. Meldet erst das Eskalationsmodell es, gilt das auch.
   - `delay_min` und `paused` je Quelle (siehe sources.yaml); früher Abbruch nur, wenn der
     Feed-Fingerabdruck gleich bleibt, damit eine abgelaufene Karenzzeit veröffentlicht wird.
   - `run.yml`: Eingang `sperren` (UID oder Quellen-ID) → `python -m gi_kalender sperren`, Feeds
     sofort neu; Meldungen siehe Architektur.

## Entwicklung

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
actionlint   # optional lokal; in CI per test.yml
```

Vor jedem Commit: Tests grün, ruff sauber.
