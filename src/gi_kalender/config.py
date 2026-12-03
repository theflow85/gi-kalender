# SPDX-License-Identifier: AGPL-3.0-or-later
"""Zentrale Konfiguration. Modell-IDs, Pfade und Schwellwerte stehen NUR hier."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, Field, model_validator

# --- Pfade -----------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCES_PATH = Path(os.environ.get("SOURCES_PATH", REPO_ROOT / "sources.yaml"))

# Checkout des privaten State-Repos. Liegt in .gitignore.
STATE_DIR = Path(os.environ.get("STATE_DIR", "./state"))
SEEN_PATH = STATE_DIR / "seen.json"
EVENTS_PATH = STATE_DIR / "events.json"
OPTOUT_PATH = STATE_DIR / "optout.yaml"

# Checkout des öffentlichen Feed-Repos (GitHub Pages).
FEED_DIR = Path(os.environ.get("FEED_DIR", "./feed"))
FEED_CHECKED = "giessen.ics"
FEED_UNCERTAIN = "giessen-unsicher.ics"
FEED_NAME_CHECKED = "Gießen: Termine"
FEED_NAME_UNCERTAIN = "Gießen: Termine (unsicher)"
# Zusätzliche Feeds mit den geprüften Events je Quelle bzw. je Kategorie aus sources.yaml.
FEED_CHANNEL = "kanal-{id}.ics"
# Quellen mit `gesamtfeed: false`: unsichere Events stehen in einem eigenen Feed je Quelle.
FEED_CHANNEL_UNCERTAIN = "kanal-{id}-unsicher.ics"
FEED_NAME_CHANNEL_UNCERTAIN = "{name} (unsicher)"
FEED_CATEGORY = "kategorie-{slug}.ics"
FEED_NAME_CATEGORY = "Gießen: {kategorie}"
FEED_INDEX = "index.html"
# Landingpage (index.html) und offene Daten mit denselben Terminen.
FEED_JSON = "termine.json"
FEED_ATOM = "termine.xml"
SITE_TITLE = "Gießen-Kalender"
AGENDA_DAYS_AHEAD = 60  # Terminansicht, termine.json und termine.xml: heute bis heute + N Tage
PRINT_DAYS = 14  # Drucklayout (Aushang): die nächsten N Tage
ATOM_MAX_ENTRIES = 100
# Beschreibungen in den Einzeltermin-Links (Google, .ics) werden so lang gekürzt.
LINK_DESCRIPTION_MAX_CHARS = 600
# Landingpage: Der Browser fragt die GitHub-API nach dem letzten erfolgreichen Lauf dieses
# Workflows im Code-Repo (aus output.code_url) und zeigt „zuletzt geprüft“.
RUN_WORKFLOW_FILE = "run.yml"
GITHUB_API = "https://api.github.com"
ICSX5_URL = "https://f-droid.org/packages/at.bitfire.icsdroid/"
LICENSE_URL = "https://www.gnu.org/licenses/agpl-3.0.html"
FEED_REFRESH_INTERVAL = "PT6H"  # REFRESH-INTERVAL / X-PUBLISHED-TTL, ISO-8601-Dauer
UNCERTAIN_PREFIX = "[unsicher]"
# Abgesagte/verschobene Events stehen so lange mit STATUS:CANCELLED im Feed, damit Abos die
# Absage mitbekommen, und verschwinden danach.
CANCELLED_VISIBLE_DAYS = 7
CANCELLED_PREFIX = {"abgesagt": "[abgesagt]", "verschoben": "[verschoben]"}

# --- Abruf (HTTP) ----------------------------------------------------------

PROJECT_NAME = "gi-kalender"
FETCH_MIN_INTERVAL_S = 1.0  # höchstens 1 Request pro Sekunde (gilt global für alle Adapter)
FETCH_TIMEOUT_S = 20.0
FETCH_RETRIES = 2  # Wiederholungen nach dem ersten Versuch
FETCH_RETRY_BACKOFF_S = (2.0, 5.0)  # Wartezeit vor Wiederholung 1 und 2
FETCH_MAX_PAGES = 5  # Obergrenze für ?before=-Paging pro Quelle und Lauf

# --- LLM -------------------------------------------------------------------

LLM_MODEL_DEFAULT = "claude-haiku-5-5"
LLM_MODEL_ESCALATION = "claude-sonnet-5-5"
LLM_API_KEY_ENV = "ANTHROPIC_API_KEY"
LLM_MAX_TOKENS = 16000  # inkl. Thinking; nicht-streamend bleibt das unter dem HTTP-Timeout
LLM_EFFORT = "medium"  # output_config.effort für beide Modelle
LLM_TIMEOUT_S = 120.0
# Ein Post, dessen erster Fehlschlag länger als so viele Stunden zurückliegt, wird beim nächsten
# Fehlschlag übersprungen (als gesehen markiert), statt seine Quelle dauerhaft zu blockieren.
LLM_POST_FAILURE_WINDOW_H = 24
# dedupe: Grenzfälle („gleiche Veranstaltung? ja/nein“) beantwortet dieses Modell, einmal je Paar.
LLM_MODEL_SAME_EVENT = LLM_MODEL_DEFAULT
LLM_SAME_EVENT_MAX_TOKENS = 4000
LLM_SAME_EVENT_EFFORT = "low"
LLM_RETRIES = 1  # erneuter Versuch, wenn das Modell kein gültiges Tool-Ergebnis liefert
# Serverseitiger Ersatz bei einer Ablehnung (stop_reason "refusal"). Nur für Modelle, die ihn
# unterstützen; Haiku hat keinen.
LLM_FALLBACK_BETA = "server-side-fallback-2026-07-01"
LLM_MODELS_WITH_FALLBACK = frozenset({LLM_MODEL_ESCALATION})

# Sharepics: höchstens so viele Bilder pro Post, längste Kante höchstens so lang.
LLM_MAX_IMAGES = 4
LLM_IMAGE_MAX_EDGE_PX = 1568
LLM_IMAGE_MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
LLM_IMAGE_MAX_BYTES = 3_500_000  # nach Verkleinerung, deutlich unter dem API-Limit von 5 MB
LLM_IMAGE_JPEG_QUALITY = 85

# --- Fachliche Konstanten --------------------------------------------------

TIMEZONE = ZoneInfo("Europe/Berlin")
OPTOUT_HASHTAG = "#nichtimkalender"
UID_DOMAIN = "gi-kalender"

# store.py: Aufbewahrungsfristen.
EVENT_RETENTION_DAYS = 30  # Events, deren Ende länger zurückliegt, werden entfernt
SEEN_RETENTION_DAYS = 60  # verarbeitete Post-IDs älter als das werden vergessen

# dedupe.py: Ähnlichkeit zweier Titel (aussagekräftige Wörter, Anteil gemeinsamer Wörter an der
# kleineren Wortmenge; eine enthaltene Wortmenge ergibt 1.0). Ab DEDUPE_TITLE_SIMILAR wird bei
# gleichem Start und passendem Ort zusammengeführt, ab DEDUPE_TITLE_BORDERLINE fragt der Lauf
# einmal das LLM (Ergebnis in seen.json), darunter bleiben die Events getrennt – außer bei gleicher
# Quelle, gleichem Datum und gleicher Uhrzeit: dann fragt der Lauf das LLM auch darunter.
DEDUPE_TITLE_SIMILAR = 0.75
DEDUPE_TITLE_BORDERLINE = 0.3

# Löschungen und Bearbeitungen: höchstens so viele Einzelabrufe (t.me/<kanal>/<id>?embed=1)
# je Quelle und Lauf für Quellposts künftiger Events, die nicht auf den abgerufenen Seiten stehen.
SOURCE_CHECK_MAX_LOOKUPS = 60

# Meldungen über gesperrte/gelöschte Events: Datei für den Issue-Text (nur in der Action gesetzt)
# und die Job-Summary von GitHub Actions.
ALERT_PATH = os.environ.get("ALERT_PATH") or None
STEP_SUMMARY_ENV = "GITHUB_STEP_SUMMARY"

# Vorfilter: Nachrichten unter dieser Länge ohne Terminbezug werden verworfen.
PREFILTER_MIN_CHARS = 40

# validate.py: Schwellwerte für die Einstufung geprueft/unsicher.
MIN_CONFIDENCE = 0.8
MAX_DAYS_AHEAD = 400
MAX_EVENT_DAYS = 14
TITLE_MIN_CHARS = 3
TITLE_MAX_CHARS = 120


# --- sources.yaml ----------------------------------------------------------


_SLUG_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def slugify(text: str) -> str:
    """Kleinbuchstaben, Umlaute ausgeschrieben, alles außer a-z/0-9 als Bindestrich."""
    text = unicodedata.normalize("NFKD", text.casefold().translate(_SLUG_FOLD))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^0-9a-z]+", "-", text).strip("-")


class SourceConfig(BaseModel):
    # Die ID steht im Dateinamen des Kanal-Feeds (kanal-<id>.ics).
    id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    type: Literal["telegram_public"]
    username: str
    name: str | None = None  # Anzeigename (Kanal-Feed, CATEGORIES); Default: id
    kategorie: str | None = None  # z. B. "Sonstiges"; ergibt den Feed kategorie-<slug>.ics
    # Kürzel auf der Startseite (z. B. „LL“); Default: aus dem Namen abgeleitet.
    kuerzel: str | None = Field(default=None, max_length=5)
    # Karenzzeit: Events aus Posts, die jünger sind, erscheinen erst später (wenn der Post dann
    # noch existiert).
    delay_min: int = Field(default=0, ge=0)
    # Notbremse: Quelle wird nicht abgerufen, ihre Events erscheinen in keinem Feed.
    paused: bool = False
    # False: Die Termine dieser Quelle erscheinen nur in ihrem eigenen Feed (kanal-<id>.ics bzw.
    # kanal-<id>-unsicher.ics), nicht im Gesamtfeed, in Kategorie-Feeds, termine.json/-xml und
    # der Terminliste der Startseite, und werden nicht mit Terminen anderer Quellen vereint.
    gesamtfeed: bool = True

    @property
    def display_name(self) -> str:
        return (self.name or "").strip() or self.id

    @property
    def kategorie_slug(self) -> str | None:
        slug = slugify(self.kategorie or "")
        return slug or None


class OutputConfig(BaseModel):
    contact: str
    # Öffentliche https-Adresse des Feed-Verzeichnisses (GitHub Pages), für die Abo-Links in
    # index.html. Ohne sie verlinkt index.html relativ und ohne webcal://.
    feed_url: str | None = None
    # <meta name="robots" content="noindex"> auf der Landingpage.
    noindex: bool = True
    # Link zum Quellcode in der Fußzeile der Landingpage.
    code_url: str | None = None
    # Kategorien auf der Landingpage zeigen (Filter und Kategorie-Feeds). Aus: Die Seite zeigt nur
    # die Kanäle; kategorie-<slug>.ics, CATEGORIES und termine.json behalten die Kategorien.
    show_categories: bool = False


class SourcesFile(BaseModel):
    sources: list[SourceConfig]
    public_handles: list[str] = Field(default_factory=list)
    output: OutputConfig

    @model_validator(mode="after")
    def _unique_ids(self) -> SourcesFile:
        # Die ID bestimmt den Dateinamen kanal-<id>.ics; doppelte IDs überschrieben sich.
        ids = [s.id.lower() for s in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("Quellen-IDs in sources.yaml müssen eindeutig sein")
        return self

    def source(self, source_id: str) -> SourceConfig | None:
        return next((s for s in self.sources if s.id == source_id), None)

    def in_gesamtfeed(self, source_id: str) -> bool:
        """Termine der Quelle dürfen in Gesamtfeed, Kategorien und Terminliste (unbekannt: ja)."""
        source = self.source(source_id)
        return source is None or source.gesamtfeed

    def isolated_ids(self) -> frozenset[str]:
        """Quellen mit `gesamtfeed: false`."""
        return frozenset(s.id for s in self.sources if not s.gesamtfeed)

    def categories(self) -> dict[str, str]:
        """Slug -> Kategorie (erste Schreibweise gewinnt), sortiert nach Slug.

        Nur Quellen im Gesamtfeed zählen; für `gesamtfeed: false` gibt es keinen Kategorie-Feed."""
        result: dict[str, str] = {}
        for source in self.sources:
            if source.gesamtfeed and source.kategorie_slug is not None:
                result.setdefault(source.kategorie_slug, source.kategorie.strip())
        return dict(sorted(result.items()))

    def allowed_handles(self) -> frozenset[str]:
        """Handles, die der PII-Scrubber stehen lässt (Quellen + Organisationen)."""
        names = [s.username for s in self.sources] + list(self.public_handles)
        return frozenset(n.lstrip("@").lower() for n in names)


def load_sources(path: Path = SOURCES_PATH) -> SourcesFile:
    with Path(path).open(encoding="utf-8") as fh:
        return SourcesFile.model_validate(yaml.safe_load(fh))
