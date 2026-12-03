# SPDX-License-Identifier: AGPL-3.0-or-later
"""ICS-Feeds aus den gespeicherten Events; `render_feeds` ergänzt Landingpage und offene Daten.

Hauptfeeds: `giessen.ics` (Status `geprueft`) und `giessen-unsicher.ics` (`unsicher`,
Quarantäne). Dazu je Quelle aus sources.yaml `kanal-<id>.ics` und je Kategorie
`kategorie-<slug>.ics`, beide nur mit geprüften Events. Ein zusammengeführtes Duplikat
(`Event.more_sources`) steht in den Feeds aller beteiligten Quellen und Kategorien. Quellen mit
`gesamtfeed: false` erscheinen nur in `kanal-<id>.ics` (geprüft) und `kanal-<id>-unsicher.ics`
(unsicher): nicht in den Hauptfeeds und Kategorie-Feeds. Jedes Event
trägt `CATEGORIES` mit den Namen und Kategorien seiner Quellen. Events mit Status `gesperrt`
erscheinen in keinem Feed, auch nicht im Unsicher-Feed. Ebenso Events einer pausierten Quelle
(`paused: true` in sources.yaml) und Events, deren Quellpost jünger als die Karenzzeit der Quelle
ist (`delay_min`). Das Opt-out wird hier
noch einmal gegen die aktuelle Sperrliste geprüft, damit auch ein Eintrag, der erst nach der
Extraktion hinzukam, das Event entfernt.

Abgesagte oder verschobene Events (`Event.cancelled`) bleiben `CANCELLED_VISIBLE_DAYS` lang mit
`STATUS:CANCELLED` im bisherigen Feed, damit abonnierende Kalender die Absage übernehmen, und
fallen danach heraus. Bild-URLs kommen nie in den Feed, nur der Hinweis auf den Originalpost.

Die Ausgabe ist deterministisch (sortiert, DTSTAMP = Extraktionszeit), damit das Feed-Repo nur
bei echten Änderungen einen Commit bekommt.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from icalendar import Calendar, Timezone, TimezoneDaylight, TimezoneStandard, vRecur
from icalendar import Event as VEvent

from gi_kalender import config, validate
from gi_kalender.config import SourcesFile
from gi_kalender.models import Event, OptOut, Status
from gi_kalender.store import _write_atomic

PRODID = "-//gi-kalender//Gießen Termine//DE"


def _source_config(post_key: str, settings: SourcesFile):
    return settings.source(post_key.split(":")[1]) if post_key.count(":") >= 2 else None


def paused(event: Event, settings: SourcesFile) -> bool:
    """Eine der Quellen des Events ist pausiert (Notbremse)."""
    return any(
        (source := _source_config(link.post_key, settings)) is not None and source.paused
        for link in event.links
    )


def delay_due(event: Event, settings: SourcesFile, now: datetime) -> bool:
    """Mindestens ein Quellpost ist älter als die Karenzzeit seiner Quelle."""
    for link in event.links:
        source = _source_config(link.post_key, settings)
        delay = timedelta(minutes=source.delay_min if source is not None else 0)
        if link.posted_at is None or now >= link.posted_at + delay:
            return True
    return False


def publishable(
    events: list[Event],
    optout: OptOut,
    now: datetime | None = None,
    settings: SourcesFile | None = None,
) -> list[Event]:
    """Events, die in irgendeinem Feed erscheinen dürfen (Opt-out und alte Absagen entfernt;
    mit `settings` auch pausierte Quellen und Events in der Karenzzeit)."""
    now = now or datetime.now(UTC)
    cancelled_cutoff = now - timedelta(days=config.CANCELLED_VISIBLE_DAYS)
    result = []
    for event in events:
        if event.status is Status.GESPERRT or validate.event_opted_out(event, optout):
            continue
        if settings is not None and (
            paused(event, settings) or not delay_due(event, settings, now)
        ):
            continue
        if event.cancelled is not None and event.cancelled.at < cancelled_cutoff:
            continue
        # Hashtag, der erst im Text des Events auftaucht (z. B. aus einem Sharepic).
        text = f"{event.title} {event.description or ''}".lower()
        if config.OPTOUT_HASHTAG in text:
            continue
        result.append(event)
    return result


def _description(event: Event) -> str:
    parts = []
    if event.cancelled is not None:
        parts.append(
            f"{config.CANCELLED_PREFIX[event.cancelled.kind]} Laut {event.cancelled.permalink}"
        )
    if event.status is Status.UNSICHER:
        head = config.UNCERTAIN_PREFIX
        if event.reasons:
            head += f" Gründe: {', '.join(event.reasons)}."
        parts.append(head)
    if event.description:
        parts.append(event.description.strip())
    links = event.permalinks
    sources = f"Quelle: {links[0]}" if len(links) == 1 else "Quellen:\n" + "\n".join(links)
    sharepics = [f"Sharepic im Originalpost: {link}" for link in event.sharepic_permalinks]
    parts.append("\n".join([sources, *sharepics]))
    # Der Präfix steht vorn, auch wenn er allein in der ersten Zeile steht.
    return "\n\n".join(parts)


def _recurrence(rrule: str) -> vRecur | None:
    """Parst die RRULE; eine kaputte Regel (nur bei unsicheren Events möglich) entfällt."""
    try:
        parsed = vRecur.from_ical(rrule.removeprefix("RRULE:").strip())
    except (ValueError, TypeError):
        return None
    return parsed if "FREQ" in parsed else None


def _times(event: Event) -> tuple[date | datetime, date | datetime | None]:
    tz = config.TIMEZONE
    if event.all_day:
        # DTEND ist bei DATE exklusiv.
        last = event.end_date or event.start_date
        return event.start_date, last + timedelta(days=1)
    start = datetime.combine(event.start_date, event.start_time, tzinfo=tz)
    if event.end_time is None and event.end_date is None:
        return start, None
    end = datetime.combine(
        event.end_date or event.start_date, event.end_time or event.start_time, tzinfo=tz
    )
    return start, end if end > start else None


def categories(event: Event, settings: SourcesFile) -> list[str]:
    """Namen und Kategorien aller Quellen des Events (Quellen zuerst, ohne Doppelte).

    Eine Quelle, die nicht mehr in sources.yaml steht, erscheint mit ihrer ID.
    """
    names: list[str] = []
    kinds: list[str] = []
    for source_id in event.source_ids:
        source = settings.source(source_id)
        name = source.display_name if source is not None else source_id
        if name not in names:
            names.append(name)
        if source is not None and source.kategorie_slug is not None:
            kind = source.kategorie.strip()
            if kind not in kinds:
                kinds.append(kind)
    return names + [k for k in kinds if k not in names]


def to_vevent(event: Event, category_names: list[str] | None = None) -> VEvent:
    vevent = VEvent()
    vevent.add("uid", event.uid)
    stamp = event.cancelled.at if event.cancelled is not None else event.extracted_at
    vevent.add("dtstamp", stamp.astimezone(UTC))
    start, end = _times(event)
    vevent.add("dtstart", start)
    if end is not None:
        vevent.add("dtend", end)
    summary = event.title.strip()
    if event.cancelled is not None:
        summary = f"{config.CANCELLED_PREFIX[event.cancelled.kind]} {summary}"
        vevent.add("status", "CANCELLED")
        vevent.add("sequence", 1)  # höher als das ursprüngliche Event (SEQUENCE 0)
    vevent.add("summary", summary)
    if event.location and event.location.strip():
        vevent.add("location", event.location.strip())
    vevent.add("description", _description(event))
    vevent.add("url", event.permalink)
    if event.rrule and (rule := _recurrence(event.rrule)) is not None:
        vevent.add("rrule", rule)
    if category_names:
        vevent.add("categories", category_names)
    return vevent


def _berlin_timezone() -> Timezone:
    """VTIMEZONE mit den EU-Sommerzeitregeln (kompakter und von mehr Clients verstanden als
    die Liste einzelner Umstellungstage, die icalendar sonst erzeugt)."""
    tz = Timezone()
    tz.add("tzid", str(config.TIMEZONE))
    for kind, name, start, rule, offset_from, offset_to in (
        (
            TimezoneDaylight,
            "CEST",
            datetime(1970, 3, 29, 2),
            "FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
            1,
            2,
        ),
        (
            TimezoneStandard,
            "CET",
            datetime(1970, 10, 25, 3),
            "FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU",
            2,
            1,
        ),
    ):
        part = kind()
        part.add("tzname", name)
        part.add("dtstart", start)
        part.add("rrule", vRecur.from_ical(rule))
        part.add("tzoffsetfrom", timedelta(hours=offset_from))
        part.add("tzoffsetto", timedelta(hours=offset_to))
        tz.add_component(part)
    return tz


def build_feed(
    events: list[Event], name: str, contact: str, settings: SourcesFile | None = None
) -> bytes:
    """Ein Kalender mit den übergebenen Events (Auswahl und Opt-out macht der Aufrufer).

    Mit `settings` bekommt jedes Event `CATEGORIES` (Quellnamen und Kategorien).
    """
    cal = Calendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("x-wr-calname", name)
    cal.add("x-wr-timezone", str(config.TIMEZONE))
    cal.add("x-wr-caldesc", f"Automatisch erzeugt. Kontakt und Opt-out: {contact}")
    cal.add("refresh-interval", timedelta(hours=6), parameters={"VALUE": "DURATION"})
    cal.add("x-published-ttl", config.FEED_REFRESH_INTERVAL)
    cal.add_component(_berlin_timezone())
    for event in sorted(events, key=lambda e: (e.start_date, e.start_time or _MIDNIGHT, e.uid)):
        names = categories(event, settings) if settings is not None else None
        cal.add_component(to_vevent(event, names))
    return cal.to_ical()


_MIDNIGHT = datetime.min.time()


@dataclass(frozen=True)
class FeedSpec:
    """Ein Feed: Dateiname, Kalendername (X-WR-CALNAME) und Art (für index.html)."""

    filename: str
    name: str
    kind: str  # "haupt", "kanal", "kanal-unsicher" (nur gesamtfeed: false) oder "kategorie"
    source_id: str | None = None
    category_slug: str | None = None


def feed_specs(settings: SourcesFile) -> list[FeedSpec]:
    """Alle Feeds in fester Reihenfolge: Hauptfeeds, Kanäle (wie in sources.yaml), Kategorien.

    Kanal- und Kategorie-Feeds entstehen auch ohne Events, damit ihre Abo-Links gültig bleiben.
    """
    specs = [
        FeedSpec(config.FEED_CHECKED, config.FEED_NAME_CHECKED, "haupt"),
        FeedSpec(config.FEED_UNCERTAIN, config.FEED_NAME_UNCERTAIN, "haupt"),
    ]
    for source in settings.sources:
        specs.append(
            FeedSpec(
                config.FEED_CHANNEL.format(id=source.id),
                source.display_name,
                "kanal",
                source_id=source.id,
            )
        )
        if not source.gesamtfeed:
            specs.append(
                FeedSpec(
                    config.FEED_CHANNEL_UNCERTAIN.format(id=source.id),
                    config.FEED_NAME_CHANNEL_UNCERTAIN.format(name=source.display_name),
                    "kanal-unsicher",
                    source_id=source.id,
                )
            )
    for slug, kategorie in settings.categories().items():
        specs.append(
            FeedSpec(
                config.FEED_CATEGORY.format(slug=slug),
                config.FEED_NAME_CATEGORY.format(kategorie=kategorie),
                "kategorie",
                category_slug=slug,
            )
        )
    return specs


def in_gesamtfeed(event: Event, settings: SourcesFile) -> bool:
    """Mindestens eine Quelle des Events steht im Gesamtfeed (nicht `gesamtfeed: false`)."""
    return any(settings.in_gesamtfeed(sid) for sid in event.source_ids)


def _select(spec: FeedSpec, allowed: list[Event], settings: SourcesFile) -> list[Event]:
    if spec.kind == "kanal-unsicher":
        return [
            e for e in allowed if e.status is Status.UNSICHER and spec.source_id in e.source_ids
        ]
    if spec.filename == config.FEED_UNCERTAIN:
        return [e for e in allowed if e.status is Status.UNSICHER and in_gesamtfeed(e, settings)]
    checked = [e for e in allowed if e.status is Status.GEPRUEFT]
    if spec.source_id is not None:
        return [e for e in checked if spec.source_id in e.source_ids]
    checked = [e for e in checked if in_gesamtfeed(e, settings)]
    if spec.category_slug is not None:
        return [
            e
            for e in checked
            if any(
                (s := settings.source(sid)) is not None
                and s.gesamtfeed
                and s.kategorie_slug == spec.category_slug
                for sid in e.source_ids
            )
        ]
    return checked


def build_feeds(
    events: list[Event], optout: OptOut, settings: SourcesFile, now: datetime | None = None
) -> dict[str, bytes]:
    """Dateiname -> ICS-Inhalt für alle Feeds aus `feed_specs`."""
    allowed = publishable(events, optout, now, settings)
    contact = settings.output.contact
    return {
        spec.filename: build_feed(_select(spec, allowed, settings), spec.name, contact, settings)
        for spec in feed_specs(settings)
    }


def render_feeds(
    events: list[Event], optout: OptOut, settings: SourcesFile, now: datetime | None = None
) -> dict[str, str]:
    """Dateiname -> Inhalt aller Feeds, der Landingpage `index.html` und der offenen Daten
    (`termine.json`, `termine.xml`). Seite und Daten hängen vom Tag ab („Heute“); die tägliche
    Neuerzeugung (`feeds_built_on`) schreibt sie deshalb mit."""
    from gi_kalender import agenda, landing  # beide nutzen dieses Modul

    now = now or datetime.now(UTC)
    files = {
        name: content.decode("utf-8")
        for name, content in build_feeds(events, optout, settings, now).items()
    }
    today = now.astimezone(config.TIMEZONE).date()
    occurrences = agenda.agenda(events, optout, settings, now)
    files[config.FEED_INDEX] = landing.build_page(occurrences, settings, today, now)
    files[config.FEED_JSON] = agenda.to_json(occurrences, settings, today)
    files[config.FEED_ATOM] = agenda.to_atom(occurrences, settings, today)
    return files


def feeds_digest(files: dict[str, str]) -> str:
    """Fingerabdruck aller Feed-Dateien (erkennt, ob ein Lauf ohne neue Posts schreiben muss).

    Die Uhrzeit beim Stand der Startseite zählt nicht mit (siehe `landing.STAND_START`)."""
    from gi_kalender.landing import STAND_END, STAND_START  # landing importiert dieses Modul

    stand = re.compile(re.escape(STAND_START) + ".*?" + re.escape(STAND_END), re.S)
    digest = hashlib.sha256()
    for name in sorted(files):
        content = stand.sub("", files[name])
        digest.update(name.encode() + b"\0" + content.encode() + b"\0")
    return digest.hexdigest()[:20]


def write_files(files: dict[str, str], feed_dir: Path | str | None = None) -> list[Path]:
    """Schreibt die Dateien aus `render_feeds` atomar nach `feed_dir` (Default `FEED_DIR`)."""
    target = Path(feed_dir) if feed_dir is not None else Path(config.FEED_DIR)
    paths = []
    for filename, content in files.items():
        path = target / filename
        _write_atomic(path, content)
        paths.append(path)
    return paths


def write_feeds(
    events: list[Event],
    optout: OptOut,
    settings: SourcesFile,
    feed_dir: Path | str | None = None,
    now: datetime | None = None,
) -> list[Path]:
    """Schreibt alle Feeds und `index.html` atomar nach `feed_dir` (Default `config.FEED_DIR`)."""
    return write_files(render_feeds(events, optout, settings, now), feed_dir)
