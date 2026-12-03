# SPDX-License-Identifier: AGPL-3.0-or-later
"""Terminansicht für die Landingpage und die offenen Daten (`termine.json`, `termine.xml`).

`agenda` liefert die geprüften Termine ab heute bis `AGENDA_DAYS_AHEAD` Tage, RRULE-Termine als
einzelne Vorkommen. Dieselbe Liste speist die Seite (`landing.py`), `termine.json` und den
Atom-Feed `termine.xml`. Alles hängt nur vom Datum (Europe/Berlin) ab, nicht von der Uhrzeit,
damit der frühe Abbruch eines Laufs ohne neue Posts erhalten bleibt (siehe `feeds_digest`).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from xml.etree import ElementTree as ET

from dateutil.rrule import rrulestr

from gi_kalender import config
from gi_kalender.config import SourceConfig, SourcesFile
from gi_kalender.models import Event, OptOut, Status

WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
ATOM_NS = "http://www.w3.org/2005/Atom"
JSON_SCHEMA_VERSION = 1

# Steuerzeichen (außer Tab und Zeilenumbruch) sind in XML verboten und haben in HTML nichts zu
# suchen; sie fliegen aus allen Texten, die aus Events stammen.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f￾￿]")


def clean(text: str | None) -> str:
    return _CONTROL.sub("", text or "").strip()


def safe_url(url: str | None) -> str | None:
    """Nur http(s)-Adressen werden verlinkt (kein javascript:, data: usw.)."""
    url = clean(url)
    return url if re.match(r"(?i)^https?://", url) else None


def day_label(day: date, today: date) -> str:
    """„Heute“, „Morgen“, sonst „Fr 5.12.“."""
    if day == today:
        return "Heute"
    if day == today + timedelta(days=1):
        return "Morgen"
    return short_date(day)


def short_date(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day.day}.{day.month}."


def anchor_id(event: Event) -> str:
    """Anker-ID aus der UID (ohne Domain-Teil)."""
    return re.sub(r"[^A-Za-z0-9_-]", "-", event.uid.split("@", 1)[0])


@dataclass(frozen=True)
class Channel:
    """Eine Quelle, wie sie die Seite zeigt: ID, Name, Kategorie, Kürzel."""

    id: str
    name: str
    kategorie: str | None
    kategorie_slug: str | None
    badge: str


@dataclass(frozen=True)
class Occurrence:
    """Ein Termin in der Ansicht: ein Event bzw. ein Vorkommen eines RRULE-Events."""

    event: Event
    start_date: date  # Beginn dieses Vorkommens
    end_date: date  # letzter Tag dieses Vorkommens (bei eintägigen = start_date)
    day: date  # Tag, unter dem die Ansicht ihn zeigt (laufende mehrtägige: heute)
    recurring: bool
    channels: tuple[Channel, ...]

    @property
    def anchor(self) -> str:
        base = anchor_id(self.event)
        return f"{base}-{self.start_date:%Y%m%d}" if self.recurring else base

    @property
    def start_time(self) -> time | None:
        return self.event.start_time

    @property
    def end_time(self) -> time | None:
        return self.event.end_time

    @property
    def multi_day(self) -> bool:
        return self.end_date > self.start_date

    @property
    def cancelled(self) -> str | None:
        return self.event.cancelled.kind if self.event.cancelled is not None else None

    def start(self) -> date | datetime:
        if self.start_time is None:
            return self.start_date
        return datetime.combine(self.start_date, self.start_time, tzinfo=config.TIMEZONE)

    def end(self) -> date | datetime | None:
        """Ende (bei ganztägigen der letzte Tag, inklusiv); None, wenn unbekannt."""
        if self.start_time is None:
            return self.end_date if self.multi_day else None
        if self.end_time is None and not self.multi_day:
            return None
        end = datetime.combine(
            self.end_date, self.end_time or self.start_time, tzinfo=config.TIMEZONE
        )
        return end if end > self.start() else None

    def sort_key(self) -> tuple:
        # Ganztägige und Termine ohne Uhrzeit zuerst, dann nach Uhrzeit.
        return (self.day, self.start_time is not None, self.start_time or time(0), self.event.uid)


# --- Kanäle, Kategorien, Kürzel ----------------------------------------------


def _letter_candidates(kategorie: str) -> list[str]:
    words = [w for w in re.split(r"[^0-9A-Za-zÄÖÜäöüß]+", kategorie) if w]
    initials = [w[0].upper() for w in words]
    rest = [ch.upper() for w in words for ch in w[1:] if ch.isalpha()]
    return list(dict.fromkeys(initials + rest))


def category_letters(settings: SourcesFile) -> dict[str, str]:
    """Slug -> eindeutiger Kennbuchstabe (Anfangsbuchstaben der Wörter bevorzugt).

    Kategorien mit weniger Anfangsbuchstaben wählen zuerst, so bekommt „Kultur“ das K und
    „Klima/Umwelt“ das U.
    """
    cats = settings.categories()
    order = sorted(cats, key=lambda slug: (len(_letter_candidates(cats[slug])), slug))
    used: set[str] = set()
    result: dict[str, str] = {}
    for slug in order:
        letter = next((c for c in _letter_candidates(cats[slug]) if c not in used), None)
        if letter is None:
            letter = next(f"K{i}" for i in range(1, 100) if f"K{i}" not in used)
        used.add(letter)
        result[slug] = letter
    return result


# Wörter, die im Kürzel nicht zählen (Stadtname, Füllwörter).
_BADGE_SKIP = {"gießen", "giessen", "in", "im", "der", "die", "das", "und", "e", "v", "ev"}


def badge_from_name(name: str) -> str:
    """Kürzel aus dem Kanalnamen: „FFF Gießen“ → FFF, „Linkes Leben Gießen“ → LL, „Kü-Ché“ → KÜ.

    Eine Abkürzung im Namen (2–4 Großbuchstaben) gewinnt; sonst die Anfangsbuchstaben der Wörter
    (höchstens drei), bei nur einem Wort dessen erste zwei Buchstaben.
    """
    words = [w for w in re.split(r"[\s/&+.,()]+", name) if w]
    kept = [w for w in words if w.casefold().strip("-") not in _BADGE_SKIP] or words
    for word in kept:
        if 2 <= len(word) <= 4 and word.isalpha() and word.isupper():
            return word
    letters = [ch for w in kept if (ch := next((c for c in w if c.isalnum()), ""))]
    if len(letters) >= 2:
        return "".join(letters[:3]).upper()
    word = "".join(c for c in (kept[0] if kept else name) if c.isalnum())
    return word[:2].upper() or "?"


def channels(settings: SourcesFile) -> dict[str, Channel]:
    """Quellen-ID -> Channel, in der Reihenfolge von sources.yaml, mit Kürzel aus dem Namen
    (oder `kuerzel` aus sources.yaml); doppelte Kürzel bekommen eine Nummer."""
    result: dict[str, Channel] = {}
    used: set[str] = set()
    for source in settings.sources:
        base = (source.kuerzel or "").strip() or badge_from_name(source.display_name)
        badge, n = base, 1
        while badge.casefold() in used:
            n += 1
            badge = f"{base}{n}"
        used.add(badge.casefold())
        result[source.id] = _channel(source, badge)
    return result


def _channel(source: SourceConfig, badge: str) -> Channel:
    return Channel(
        id=source.id,
        name=source.display_name,
        kategorie=source.kategorie.strip() if source.kategorie_slug else None,
        kategorie_slug=source.kategorie_slug,
        badge=badge,
    )


# --- Vorkommen -----------------------------------------------------------------


def _occurrence_starts(event: Event, first: date, last: date) -> tuple[list[date], bool]:
    """Beginntage im Fenster (mit Vorlauf für mehrtägige) und ob es eine gültige RRULE gab."""
    if event.rrule:
        rule_text = event.rrule.removeprefix("RRULE:").strip()
        dtstart = datetime.combine(event.start_date, event.start_time or time(0))
        try:
            # ignoretz: ein UNTIL in UTC gilt als lokale Zeit (höchstens zwei Stunden daneben).
            rule = rrulestr(rule_text, dtstart=dtstart, ignoretz=True)
            starts = rule.between(
                datetime.combine(first, time(0)), datetime.combine(last, time.max), inc=True
            )
        except (ValueError, TypeError, OverflowError):
            starts = None  # kaputte Regel: wie im ICS-Feed nur das Einzelvorkommen
        if starts is not None:
            return [s.date() for s in starts], True
    return [event.start_date], False


def agenda(
    events: list[Event],
    optout: OptOut,
    settings: SourcesFile,
    now: datetime | None = None,
    days: int = config.AGENDA_DAYS_AHEAD,
) -> list[Occurrence]:
    """Geprüfte, veröffentlichbare Termine von heute bis heute + `days`, sortiert."""
    from gi_kalender.ics import in_gesamtfeed, publishable  # ics importiert dieses Modul

    now = now or datetime.now(UTC)
    today = now.astimezone(config.TIMEZONE).date()
    last = today + timedelta(days=days)
    known = channels(settings)
    result: list[Occurrence] = []
    for event in publishable(events, optout, now, settings):
        if event.status is not Status.GEPRUEFT or not in_gesamtfeed(event, settings):
            continue
        length = max((event.end_date or event.start_date) - event.start_date, timedelta(0))
        if length.days > config.MAX_EVENT_DAYS:
            length = timedelta(0)
        starts, recurring = _occurrence_starts(event, today - length, last)
        chans = tuple(
            known.get(sid) or Channel(sid, sid, None, None, badge_from_name(sid))
            for sid in event.source_ids
            if settings.in_gesamtfeed(sid)
        )
        for start in starts:
            end = start + length
            if end < today or start > last:
                continue
            result.append(Occurrence(event, start, end, max(start, today), recurring, chans))
    return sorted(result, key=Occurrence.sort_key)


# --- Zeiten als Text -------------------------------------------------------------


def hhmm(value: time) -> str:
    return f"{value.hour:02d}:{value.minute:02d}"


def time_text(occ: Occurrence) -> str:
    """Zeit als Satzteil, z. B. „Fr 4.12., 16:00 Uhr“ oder „Sa 5.12., ganztägig“."""
    day = short_date(occ.start_date)
    if occ.start_time is not None:
        return f"{day}, {hhmm(occ.start_time)} Uhr"
    if occ.multi_day:
        return f"{day} bis {short_date(occ.end_date)}"
    return f"{day}, Uhrzeit offen"


def _iso(value: date | datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()


# --- termine.json ----------------------------------------------------------------


def page_url(settings: SourcesFile) -> str | None:
    feed_url = settings.output.feed_url
    return feed_url.rstrip("/") + "/" if feed_url else None


def to_json(occurrences: list[Occurrence], settings: SourcesFile, today: date) -> str:
    """`termine.json`; Schema siehe README („Offene Daten“)."""
    base = page_url(settings)
    items = []
    for occ in occurrences:
        event = occ.event
        items.append(
            {
                "id": occ.anchor,
                "uid": event.uid,
                "titel": clean(event.title),
                "beginn": _iso(occ.start()),
                "ende": _iso(occ.end()),
                "ganztaegig": occ.start_time is None,
                "ort": clean(event.location) or None,
                "beschreibung": clean(event.description) or None,
                "status": occ.cancelled or "findet_statt",
                "absage_quelle": event.cancelled.permalink if event.cancelled else None,
                "wiederkehrend": occ.recurring,
                "rrule": clean(event.rrule) or None if occ.recurring else None,
                "quellen": [link for link in event.permalinks if safe_url(link)],
                "kanaele": [
                    {"id": c.id, "name": c.name, "kategorie": c.kategorie} for c in occ.channels
                ],
                "url": f"{base}#{occ.anchor}" if base else None,
            }
        )
    data = {
        "schema": JSON_SCHEMA_VERSION,
        "stand": today.isoformat(),
        "zeitzone": str(config.TIMEZONE),
        "zeitraum": {
            "von": today.isoformat(),
            "bis": (today + timedelta(days=config.AGENDA_DAYS_AHEAD)).isoformat(),
        },
        "quelle": base,
        "lizenz_hinweis": "Maschinell aus öffentlichen Telegram-Kanälen erstellt, ohne Gewähr.",
        "kontakt": settings.output.contact,
        "termine": items,
    }
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


# --- termine.xml (Atom) ------------------------------------------------------------


def _published(event: Event) -> datetime:
    return (event.posted_at or event.extracted_at).astimezone(UTC)


def _updated(event: Event) -> datetime:
    stamps = [event.extracted_at, _published(event)]
    if event.cancelled is not None:
        stamps.append(event.cancelled.at)
    return max(s.astimezone(UTC) for s in stamps)


def _atom_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_atom(occurrences: list[Occurrence], settings: SourcesFile, today: date) -> str:
    """Atom-Feed „Neue Termine“: je Termin (Event) ein Eintrag, neueste zuerst.

    Ein RRULE-Termin erscheint einmal, mit seinem nächsten Vorkommen.
    """
    base = page_url(settings)
    first: dict[str, Occurrence] = {}
    for occ in occurrences:
        first.setdefault(occ.event.uid, occ)
    chosen = sorted(first.values(), key=lambda o: (_published(o.event), o.event.uid), reverse=True)[
        : config.ATOM_MAX_ENTRIES
    ]

    ET.register_namespace("", ATOM_NS)

    def sub(parent: ET.Element, tag: str, text: str | None = None, **attrs: str) -> ET.Element:
        el = ET.SubElement(parent, f"{{{ATOM_NS}}}{tag}", attrs)
        if text is not None:
            el.text = text
        return el

    feed = ET.Element(f"{{{ATOM_NS}}}feed", {"xml:lang": "de"})
    sub(feed, "title", f"{config.SITE_TITLE}: Neue Termine")
    sub(feed, "subtitle", "Maschinell aus öffentlichen Telegram-Kanälen erstellt, ohne Gewähr.")
    sub(feed, "id", base + config.FEED_ATOM if base else f"urn:{config.UID_DOMAIN}:termine")
    if base:
        sub(feed, "link", rel="self", type="application/atom+xml", href=base + config.FEED_ATOM)
        sub(feed, "link", rel="alternate", type="text/html", href=base)
    updated = max(
        (_updated(o.event) for o in chosen),
        default=datetime.combine(today, time(0), tzinfo=config.TIMEZONE),
    )
    sub(feed, "updated", _atom_time(updated))
    author = sub(feed, "author")
    sub(author, "name", config.PROJECT_NAME)
    sub(feed, "generator", config.PROJECT_NAME)

    for occ in chosen:
        event = occ.event
        entry = sub(feed, "entry")
        prefix = f"{config.CANCELLED_PREFIX[occ.cancelled]} " if occ.cancelled else ""
        sub(entry, "title", f"{prefix}{time_text(occ)}: {clean(event.title)}")
        entry_id = (
            f"{base}#{anchor_id(event)}" if base else f"urn:{config.UID_DOMAIN}:{anchor_id(event)}"
        )
        sub(entry, "id", entry_id)
        sub(entry, "published", _atom_time(_published(event)))
        sub(entry, "updated", _atom_time(_updated(event)))
        if base:
            sub(entry, "link", rel="alternate", type="text/html", href=f"{base}#{occ.anchor}")
        for link in event.permalinks:
            if safe_url(link):
                sub(entry, "link", rel="related", href=link)
        for chan in occ.channels:
            sub(entry, "category", term=chan.id, label=chan.name)
        lines = [time_text(occ)]
        if occ.recurring:
            lines.append("Wiederkehrender Termin")
        if occ.cancelled:
            lines.append("Fällt aus." if occ.cancelled == "abgesagt" else "Verschoben.")
        lines.append(f"Ort: {clean(event.location) or 'steht nicht im Post'}")
        lines.append("Kanal: " + ", ".join(c.name for c in occ.channels))
        if event.description:
            lines.append("")
            lines.append(clean(event.description))
        lines.append("")
        lines.append("Original-Post: " + " ".join(event.permalinks))
        sub(entry, "content", "\n".join(lines), type="text")

    ET.indent(feed, space=" ")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(feed, encoding="unicode") + "\n"
