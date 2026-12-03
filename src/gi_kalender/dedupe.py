# SPDX-License-Identifier: AGPL-3.0-or-later
"""Über Posts und Quellen hinweg: Duplikate zusammenführen und Absagen/Verschiebungen anwenden.

Duplikate (quellenübergreifend): Kandidaten sind Events mit gleichem Start (Datum und Uhrzeit;
fehlt bei einem die Uhrzeit, reicht das Datum). Zusammengeführt wird, wenn der Ort passt
(`locations_match`: gleicher Adressschlüssel aus Straße und Hausnummer; ohne Adresse ein
gemeinsames Wort im Ortsnamen; ein fehlender Ort passt immer) und die Titel ähnlich genug sind
(`title_similarity` >= `config.DEDUPE_TITLE_SIMILAR`). Liegt die Ähnlichkeit nur im
Grenzbereich (ab `config.DEDUPE_TITLE_BORDERLINE`), entscheidet einmal das LLM („gleiche
Veranstaltung?“); die Antwort wird je Paar gespeichert (`decisions`), damit nicht jeder Lauf
erneut fragt. Stammen beide aus derselben Quelle und beginnen sie am selben Tag zur selben
Uhrzeit (beide mit Uhrzeit), wird das LLM bei passendem Ort auch unterhalb des Grenzbereichs
gefragt (Ankündigung und Erinnerung desselben Termins heißen oft ganz anders). Events desselben
Posts werden nie zusammengeführt, gesperrte und abgesagte auch nicht.

Beim Zusammenführen bekommt das Event die UID des ältesten Events der Gruppe (Abos sehen keinen
Wechsel). Den Inhalt liefert ein Event mit RRULE vor einem Einzelvorkommen, dann das am besten
eingestufte (`geprueft` vor `unsicher`), dann eines mit Uhrzeit, dann das älteste.
Die längste Beschreibung der Gruppe gewinnt. Alle Quellposts bleiben verlinkt
(`Event.more_sources`).

Absagen: Meldet ein Post, dass ein Termin abgesagt oder verschoben ist, wird ein früheres Event
DERSELBEN Quelle mit passendem Titel (und passendem altem Datum, falls genannt) als abgesagt
markiert. Ohne altes Datum muss der Treffer eindeutig sein (alle Kandidaten am selben Tag),
sonst passiert nichts: Eine falsche Absage nähme einen echten Termin aus dem Feed.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from gi_kalender import config
from gi_kalender.llm.base import LLMError
from gi_kalender.models import (
    Cancellation,
    CancelledBy,
    Event,
    Post,
    SourceLink,
    Status,
    make_uid,
)

_NON_WORD_RE = re.compile(r"[^0-9a-z]+")
_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_PLZ_RE = re.compile(r"^\d{5}$")
# Füllwörter, die in Ortsangaben mal stehen und mal nicht (Stadtname inklusive).
_LOCATION_FILLER = frozenset({"in", "im", "giessen", "lahn", "an", "der"})
_LOCATION_ABBREV = (("strasse", "str"), ("platz", "pl"))
# Wörter ohne Aussagekraft für den Titelvergleich.
_TITLE_STOPWORDS = frozenset(
    {"und", "oder", "der", "die", "das", "den", "dem", "des", "mit", "fuer", "von", "vom", "zum",
     "zur", "auf", "aus", "bei", "ein", "eine", "einen", "unser", "unsere", "unseren", "unserem",
     "termin", "veranstaltung", "event", "giessen", "heute", "morgen", "uhr", "alle",
     "the", "and", "with", "ins", "im", "am", "um", "an", "in"}
)  # fmt: skip
_TITLE_TOKEN_MIN = 4  # Absagen: nur längere Wörter zählen
_DEDUPE_TOKEN_MIN = 3  # Duplikate: auch kurze Wörter wie „Bar“ zählen
_TITLE_COMPOUND_MIN = 6  # ab dieser Länge zählt ein Wort auch als Teil eines Kompositums
_TITLE_STEM_PREFIX = 5  # Duplikate: gleicher Wortstamm, wenn so viele Anfangsbuchstaben passen


def _fold(text: str) -> str:
    """Kleinbuchstaben, Umlaute ausgeschrieben, Akzente und Satzzeichen entfernt."""
    text = text.casefold().translate(_FOLD)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return _NON_WORD_RE.sub(" ", text).strip()


def normalize_title(title: str) -> str:
    return _fold(title)


def normalize_location(location: str | None) -> str:
    """Ort ohne Stadtname, PLZ und Füllwörter; Straße/Str. und ß/ss vereinheitlicht."""
    words: list[str] = []
    for word in _fold(location or "").split():
        for long, short in _LOCATION_ABBREV:
            if word.endswith(long):
                word = word[: -len(long)] + short
        if word in _LOCATION_FILLER or _PLZ_RE.match(word):
            continue
        if word in {"str", "pl"} and words:  # „Beispiel Straße“ = „Beispielstraße“
            words[-1] += word
            continue
        words.append(word)
    return " ".join(words)


# Straße mit Hausnummer: „Grünberger Str. 22“, „Grünbergerstr. 22“, „Goethestraße 55“,
# „Beispielweg 2“ (nach `_fold`, also klein, ß als ss, Satzzeichen als Leerzeichen).
_STREET_RE = re.compile(
    r"\b([a-z]+?) ?(strasse|str|weg|platz|pl|gasse|allee|ring)\b (\d+) ?([a-z]?)\b"
)
_STREET_SUFFIX_DROP = frozenset({"strasse", "str"})  # Str./Straße: nur der Name zählt
_PLACE_STOPWORDS = frozenset({"hinter", "dem", "den", "auf", "am", "zum", "zur", "bei", "und"})


def address_key(location: str | None) -> str | None:
    """Straßenname ohne Leerzeichen und ohne „straße/str“ plus Hausnummer, sonst None.

    „Grünberger Str. 22“, „Grünbergerstr. 22“ und „Grünberger Straße 22“ ergeben alle
    „gruenberger22“."""
    match = _STREET_RE.search(_fold(location or ""))
    if match is None:
        return None
    name, suffix, number, letter = match.groups()
    if suffix not in _STREET_SUFFIX_DROP:
        name += "pl" if suffix == "platz" else suffix
    return f"{name}{number}{letter}"


def _place_tokens(location: str | None) -> set[str]:
    """Wörter des Ortsnamens ohne Füllwörter, Stadtname, PLZ und Hausnummern."""
    return {
        word
        for word in normalize_location(location).split()
        if not word.isdigit() and word not in _PLACE_STOPWORDS
    }


def locations_match(a: str | None, b: str | None) -> bool:
    """Gleicher Adressschlüssel (Straße + Hausnummer), verschiedene Adressen passen nie. Hat nur
    einer oder keiner eine Adresse, reicht ein gemeinsames Wort im Ortsnamen (ganze Wörter).
    Ein fehlender Ort passt immer."""
    if not normalize_location(a) or not normalize_location(b):
        return True
    key_a, key_b = address_key(a), address_key(b)
    if key_a and key_b:
        return key_a == key_b
    return bool(_place_tokens(a) & _place_tokens(b))


def same_start(a: Event, b: Event) -> bool:
    if a.start_date != b.start_date:
        return False
    return a.start_time is None or b.start_time is None or a.start_time == b.start_time


def _post_order(post_key: str) -> tuple:
    """Sortierschlüssel für `<source_type>:<source_id>:<post_id>`: numerische IDs numerisch."""
    prefix, _, post_id = post_key.rpartition(":")
    return (prefix, 0, int(post_id), "") if post_id.isdigit() else (prefix, 1, 0, post_id)


def _age(event: Event) -> tuple:
    return (event.extracted_at, _post_order(event.post_key))


_STATUS_RANK = {Status.GEPRUEFT: 0, Status.UNSICHER: 1, Status.GESPERRT: 2}


def _mergeable(event: Event) -> bool:
    return event.status is not Status.GESPERRT and event.cancelled is None


# --- Titelähnlichkeit -------------------------------------------------------


def _title_tokens(title: str, min_len: int = _TITLE_TOKEN_MIN) -> set[str]:
    return {
        word
        for word in _fold(title).split()
        if len(word) >= min_len and word not in _TITLE_STOPWORDS
    }


_SUFFIXES = ("es", "er", "en", "em", "e", "s")


def _stem(word: str) -> str:
    """Grobe Grundform: „offenes“ -> „offen“, „Workshops“ -> „workshop“."""
    for suffix in _SUFFIXES:
        if len(word) - len(suffix) >= 4 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _related(x: str, y: str) -> bool:
    short, long = sorted((x, y), key=len)
    return short == long or (len(short) >= _TITLE_COMPOUND_MIN and short in long)


def _same_stem(x: str, y: str) -> bool:
    """Gleicher Wortstamm: Die ersten `_TITLE_STEM_PREFIX` Buchstaben eines Wortes stehen im
    anderen („Faschismus“ ~ „antifaschistisch“ über „fasch“). Kürzere Wörter wie `_related`."""
    if _related(x, y):
        return True
    n = _TITLE_STEM_PREFIX
    return len(x) >= n and len(y) >= n and (x[:n] in y or y[:n] in x)


def title_similarity(a: str, b: str) -> float:
    """0.0 bis 1.0: Anteil der aussagekräftigen Wörter der kürzeren Wortmenge, die auch in der
    anderen stehen (Komposita und Wortstämme zählen, „Workshop“ passt zu „Tanzworkshop“,
    „Faschismus“ zu „Antifaschistischer“). Ist eine Wortmenge in der anderen enthalten, ist das
    Ergebnis 1.0; gleiche normalisierte Titel ergeben immer 1.0."""
    if normalize_title(a) == normalize_title(b):
        return 1.0
    ta = {_stem(w) for w in _title_tokens(a, _DEDUPE_TOKEN_MIN)}
    tb = {_stem(w) for w in _title_tokens(b, _DEDUPE_TOKEN_MIN)}
    if not ta or not tb:
        return 0.0
    small, large = sorted((ta, tb), key=len)
    shared = sum(any(_same_stem(x, y) for y in large) for x in small)
    return shared / len(small)


# --- Duplikate ---------------------------------------------------------------

# Beantwortet einen Grenzfall: True = gleiche Veranstaltung. Darf `LLMError` werfen.
SameEventJudge = Callable[[Event, Event], bool]


def pair_key(a: Event, b: Event) -> str:
    """Schlüssel einer LLM-Entscheidung (unabhängig von der Reihenfolge)."""
    return "|".join(sorted((a.uid, b.uid)))


@dataclass
class DedupeResult:
    events: list[Event]
    merged: int = 0  # entfernte Duplikate (Zahl der Zusammenführungen)
    asked: int = 0  # LLM-Fragen in diesem Lauf
    llm_errors: int = 0
    decisions: dict[str, bool] = field(default_factory=dict)


@dataclass
class _Context:
    decisions: dict[str, bool]
    judge: SameEventJudge | None
    isolated: frozenset[str] = frozenset()
    asked: int = 0
    llm_errors: int = 0


def _shares_post(a: Event, b: Event) -> bool:
    return bool({link.post_key for link in a.links} & {link.post_key for link in b.links})


def _same_source_same_time(a: Event, b: Event) -> bool:
    """Gemeinsame Quelle, gleiches Datum und gleiche Uhrzeit (beide mit Uhrzeit)."""
    return (
        bool(set(a.source_ids) & set(b.source_ids))
        and a.start_date == b.start_date
        and a.start_time is not None
        and a.start_time == b.start_time
    )


def _verdict(a: Event, b: Event, isolated: frozenset[str] = frozenset()) -> bool | None:
    """True/False nach den festen Regeln, None für einen Grenzfall (LLM fragen).

    Events einer isolierten Quelle (`gesamtfeed: false`) werden nur mit Events derselben Quelle
    vereint, sonst landeten sie über den Umweg doch im Gesamtfeed."""
    if (isolated & {*a.source_ids, *b.source_ids}) and set(a.source_ids) != set(b.source_ids):
        return False
    if _shares_post(a, b) or not same_start(a, b) or not locations_match(a.location, b.location):
        return False
    similarity = title_similarity(a.title, b.title)
    if similarity >= config.DEDUPE_TITLE_SIMILAR:
        return True
    if similarity < config.DEDUPE_TITLE_BORDERLINE and not _same_source_same_time(a, b):
        return False
    return None


def _ask(a: Event, b: Event, ctx: _Context) -> bool:
    key = pair_key(a, b)
    if key in ctx.decisions:
        return ctx.decisions[key]
    if ctx.judge is None:
        return False  # ohne LLM (früher Abbruch) bleibt ein Grenzfall vorerst getrennt
    try:
        answer = ctx.judge(a, b)
    except LLMError:
        ctx.llm_errors += 1
        return False  # nicht gemerkt: der nächste Lauf fragt erneut
    ctx.asked += 1
    ctx.decisions[key] = answer
    return answer


def _joins(event: Event, group: list[Event], ctx: _Context) -> bool:
    """Ein Event kommt nur in eine Gruppe, wenn es zu JEDEM Mitglied passt (keine Ketten)."""
    verdicts = [(member, _verdict(event, member, ctx.isolated)) for member in group]
    if any(v is False for _, v in verdicts):
        return False
    return all(v is True or _ask(event, member, ctx) for member, v in verdicts)


def _content_rank(event: Event) -> tuple:
    return (not event.rrule, _STATUS_RANK[event.status], event.start_time is None, _age(event))


def _merge(group: list[Event]) -> Event:
    oldest = min(group, key=_age)
    best = min(group, key=_content_rank)
    descriptions = [e.description.strip() for e in group if e.description and e.description.strip()]
    description = max(descriptions, key=len) if descriptions else best.description
    more: list[SourceLink] = []
    seen = {best.permalink}
    for event in sorted(group, key=_age):
        for link in event.links:
            if link.permalink not in seen:
                seen.add(link.permalink)
                more.append(link)
    return best.model_copy(
        update={
            "uid": oldest.uid,
            "origin_uid": best.own_uid,
            "more_sources": more,
            "description": description,
        }
    )


def dedupe(
    events: list[Event],
    judge: SameEventJudge | None = None,
    decisions: dict[str, bool] | None = None,
    isolated: frozenset[str] = frozenset(),
) -> DedupeResult:
    """Führt Duplikate zusammen. `decisions` (Paar -> gleich?) wird ergänzt, nie geleert.
    `isolated`: Quellen-IDs mit `gesamtfeed: false`; sie werden nur mit sich selbst vereint."""
    ctx = _Context(decisions=dict(decisions or {}), judge=judge, isolated=isolated)
    groups: list[list[Event]] = []
    result: list[Event] = []
    for event in sorted(events, key=_age):
        if not _mergeable(event):
            result.append(event)
            continue
        for group in groups:
            if _joins(event, group, ctx):
                group.append(event)
                break
        else:
            groups.append([event])
    merged = 0
    for group in groups:
        result.append(group[0] if len(group) == 1 else _merge(group))
        merged += len(group) - 1
    return DedupeResult(
        events=result,
        merged=merged,
        asked=ctx.asked,
        llm_errors=ctx.llm_errors,
        decisions=ctx.decisions,
    )


def prune_decisions(decisions: dict[str, bool], events: list[Event]) -> dict[str, bool]:
    """Behält nur Entscheidungen, deren beide UIDs noch zu einem Event gehören."""
    uids = {e.uid for e in events}
    return {k: v for k, v in decisions.items() if all(u in uids for u in k.split("|"))}


# --- Quellpost entfernen (gelöscht oder bearbeitet) ----------------------------


def source_of(post_key: str) -> str:
    """Quellen-ID aus `<source_type>:<source_id>:<post_id>`."""
    parts = post_key.split(":")
    return parts[1] if len(parts) >= 3 else post_key


def detach_post(events: list[Event], post_key: str) -> tuple[list[Event], list[Event]]:
    """Löst einen Quellpost von allen Events.

    Gibt (bleibende Events, entfernte Events) zurück. Entfernt werden Events, die nur diesen Post
    als Quelle haben. Ein zusammengeführtes Event verliert nur den Link; war der Post seine
    Hauptquelle, rückt die nächste Quelle nach. Trug das Event die UID eines Events dieses Posts,
    bekommt es die UID seiner neuen Hauptquelle (sonst kollidierte sie mit einer erneuten
    Extraktion des Posts).
    """
    kept: list[Event] = []
    removed: list[Event] = []
    for event in events:
        links = event.links
        if all(link.post_key != post_key for link in links):
            kept.append(event)
            continue
        remaining = [link for link in links if link.post_key != post_key]
        if not remaining:
            removed.append(event)
            continue
        detached_uids = {link.uid for link in links if link.post_key == post_key}
        if event.post_key == post_key:
            head = remaining[0]
            head_uid = head.uid or make_uid(head.post_key, 0)
            update = {
                "post_key": head.post_key,
                "permalink": head.permalink,
                "source_id": source_of(head.post_key),
                "sender": None,
                "sharepic": head.sharepic,
                "post_hash": head.post_hash,
                "posted_at": head.posted_at,
                "origin_uid": head_uid,
                "more_sources": remaining[1:],
            }
        else:
            update = {"more_sources": remaining[1:]}
        if event.uid in detached_uids:
            update["uid"] = update.get("origin_uid") or event.own_uid
        kept.append(event.model_copy(update=update))
    return kept, removed


# --- Absagen und Verschiebungen --------------------------------------------


def titles_match(a: str, b: str) -> bool:
    """Mindestens ein aussagekräftiges Wort gemeinsam. Längere Wörter zählen auch als Teil eines
    Kompositums („Filmvorführung“ passt zu „Kinofilmvorführung“, „Kino“ nicht zu „Kinofilm“)."""

    return any(_related(x, y) for x in _title_tokens(a) for y in _title_tokens(b))


def _earlier_from_same_source(event: Event, post: Post) -> bool:
    prefix = f"{post.source_type}:{post.source_id}:"
    current = _post_order(post.key)
    return any(
        link.post_key.startswith(prefix) and _post_order(link.post_key) < current
        for link in event.links
    )


def find_cancelled(events: list[Event], cancellation: Cancellation, post: Post) -> list[Event]:
    """Die früheren Events, auf die sich `cancellation` bezieht (leer, wenn nicht eindeutig)."""
    candidates = [
        e
        for e in events
        if e.cancelled is None
        and _earlier_from_same_source(e, post)
        and titles_match(e.title, cancellation.title)
    ]
    if cancellation.original_date is not None:
        return [e for e in candidates if e.start_date == cancellation.original_date]
    post_day = post.posted_at.astimezone(config.TIMEZONE).date()
    candidates = [e for e in candidates if e.start_date >= post_day]
    # Ohne altes Datum nur bei eindeutigem Termin (Duplikate am selben Tag zählen als einer).
    return candidates if len({e.start_date for e in candidates}) == 1 else []


def apply_cancellations(
    events: list[Event], cancellations: list[Cancellation], post: Post, now: datetime
) -> tuple[list[Event], int]:
    """Markiert frühere Events als abgesagt. Gibt die Events und die Zahl der Markierten zurück."""
    marked: dict[str, CancelledBy] = {}
    for cancellation in cancellations:
        for event in find_cancelled(events, cancellation, post):
            marked.setdefault(
                event.uid, CancelledBy(kind=cancellation.kind, permalink=post.permalink, at=now)
            )
    if not marked:
        return events, 0
    updated = [
        e.model_copy(update={"cancelled": marked[e.uid]}) if e.uid in marked else e for e in events
    ]
    return updated, len(marked)
