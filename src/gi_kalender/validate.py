# SPDX-License-Identifier: AGPL-3.0-or-later
"""Maschinelle Einstufung jedes Events als `geprueft` oder `unsicher`.

Kein Mensch im Loop: Ein Event ist `geprueft`, wenn keine einzige Regel
anschlägt. Jede Regel, die anschlägt, hinterlässt einen Grund in
`Event.reasons`; dann ist das Event `unsicher` und landet in der Quarantäne.

Außerdem hier: das dreistufige Opt-out (Hashtag, Absender-Blockliste,
Event-Sperrliste). Opt-out verwirft ein Event komplett, es landet in keinem Feed.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from icalendar.prop import vRecur

from gi_kalender import config
from gi_kalender.models import Event, OptOut, Post, Status

# Gründe (stabile Codes, landen in events.json).
R_LOW_CONFIDENCE = "niedrige_konfidenz"
R_NO_EVIDENCE = "kein_beleg"
R_EVIDENCE_NOT_IN_POST = "beleg_nicht_im_post"
R_EVIDENCE_WITHOUT_DATE = "beleg_ohne_datum"
R_BEFORE_POST = "datum_vor_post"
R_TOO_FAR_AHEAD = "datum_zu_weit_entfernt"
R_END_BEFORE_START = "ende_vor_start"
R_TOO_LONG = "dauer_zu_lang"
R_NO_LOCATION = "kein_ort"
R_BAD_TITLE = "titel_ungueltig"
R_BAD_RRULE = "rrule_ungueltig"
R_RRULE_NOT_STATED = "rrule_nicht_im_post"
R_NO_PERMALINK = "kein_permalink"
# Gesetzt von extract.escalate: Das Eskalationsmodell hat das Event nicht bestätigt.
R_ESCALATION_NOT_CONFIRMED = "eskalation_nicht_bestaetigt"
# Gründe für den Status `gesperrt` (Event erscheint in keinem Feed).
R_PROBLEMATIC = "inhalt_problematisch"  # Inhaltsprüfung des LLM
R_SOURCE_DELETED = "quelle_geloescht"  # Quellpost existiert nicht mehr
R_OPTOUT = "opt_out"  # Event-Sperrliste oder Absender-Blockliste (auch über "sperren")

# Hinweise auf einen Terminbezug: Datum, Uhrzeit, Wochentag, Monat, relative Tage.
# Auch genutzt vom Vorfilter in extract.py.
DATE_HINT_RE = re.compile(
    r"\b\d{1,2}\.\s?\d{1,2}\.|\b\d{1,2}\.\s?(?:jan|feb|m(?:ä|ae)r|apr|mai|jun|jul|aug|sep|okt|"
    r"nov|dez)|\b\d{1,2}(?::\d{2})?\s?uhr\b|\b\d{1,2}:\d{2}\b|"
    r"\b(?:mo|di|mi|do|fr|sa|so)\.|\b(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|"
    r"sonntag|wochenende|heute|morgen|(?:ü|ue)bermorgen)",
    re.IGNORECASE,
)

# Formulierungen, mit denen ein Post eine Wiederholungsregel ausdrücklich nennt.
_RECURRENCE_RE = re.compile(
    r"\b("
    r"jede[nrs]?|jeweils|immer\s+(?:am|um|montags|dienstags|mittwochs|donnerstags|"
    r"freitags|samstags|sonntags)|w(?:ö|oe)chentlich|monatlich|t(?:ä|ae)glich|"
    r"zweiw(?:ö|oe)chentlich|(?:14|vierzehn)[- ]?t(?:ä|ae)gig|alle\s+\w+\s+wochen|"
    r"montags|dienstags|mittwochs|donnerstags|freitags|samstags|sonntags"
    r")\b",
    re.IGNORECASE,
)


def normalize(text: str) -> str:
    return " ".join(text.lower().split())


def _rrule_problem(rrule: str) -> str | None:
    value = rrule.removeprefix("RRULE:").strip()
    try:
        parsed = vRecur.from_ical(value)
    except (ValueError, TypeError):
        return R_BAD_RRULE
    if "FREQ" not in parsed:
        return R_BAD_RRULE
    return None


def check(event: Event, post: Post) -> list[str]:
    """Gibt alle Gründe zurück, aus denen `event` unsicher ist (leer = geprüft)."""
    reasons: list[str] = []

    if not event.permalink.startswith("https://"):
        reasons.append(R_NO_PERMALINK)

    title = event.title.strip()
    if not (config.TITLE_MIN_CHARS <= len(title) <= config.TITLE_MAX_CHARS):
        reasons.append(R_BAD_TITLE)

    if event.confidence < config.MIN_CONFIDENCE:
        reasons.append(R_LOW_CONFIDENCE)

    # Beleg: Bei Text muss das Zitat wörtlich im (gescrubbten) Post stehen.
    # Bei Sharepics lässt sich das Zitat nicht gegen den Text prüfen.
    if not event.evidence.strip():
        reasons.append(R_NO_EVIDENCE)
    elif event.evidence_source == "text":
        if normalize(event.evidence) not in normalize(post.text):
            reasons.append(R_EVIDENCE_NOT_IN_POST)
        # Ein Zitat ohne Datum oder Uhrzeit belegt keinen Termin, z. B. „trifft sich
        # regelmäßig“ als Beleg für selbst ausgedachte Folgetermine.
        if not DATE_HINT_RE.search(event.evidence):
            reasons.append(R_EVIDENCE_WITHOUT_DATE)

    post_day = post.posted_at.astimezone(config.TIMEZONE).date()
    if event.start_date < post_day:
        reasons.append(R_BEFORE_POST)
    if event.start_date > post_day + timedelta(days=config.MAX_DAYS_AHEAD):
        reasons.append(R_TOO_FAR_AHEAD)

    if event.end_date is not None:
        start = datetime.combine(event.start_date, event.start_time or datetime.min.time())
        end = datetime.combine(event.end_date, event.end_time or datetime.min.time())
        if end < start:
            reasons.append(R_END_BEFORE_START)
        elif (event.end_date - event.start_date).days > config.MAX_EVENT_DAYS:
            reasons.append(R_TOO_LONG)
    elif event.start_time and event.end_time and event.end_time < event.start_time:
        reasons.append(R_END_BEFORE_START)

    if not (event.location and event.location.strip()):
        reasons.append(R_NO_LOCATION)

    if event.rrule:
        problem = _rrule_problem(event.rrule)
        if problem:
            reasons.append(problem)
        if not _RECURRENCE_RE.search(post.text):
            reasons.append(R_RRULE_NOT_STATED)

    return reasons


def classify(event: Event, post: Post) -> Event:
    """Setzt `status` und `reasons` und gibt eine neue Event-Instanz zurück."""
    reasons = check(event, post)
    status = Status.UNSICHER if reasons else Status.GEPRUEFT
    return event.model_copy(update={"status": status, "reasons": reasons})


# --- Opt-out ---------------------------------------------------------------


def post_opted_out(post: Post, optout: OptOut) -> bool:
    """Stufe 1 und 2: Hashtag im Post oder Absender auf der Blockliste."""
    if config.OPTOUT_HASHTAG in post.text.lower():
        return True
    blocked = {s.lower() for s in optout.blocked_senders}
    candidates = {f"{post.source_type}:{post.source_id}".lower()}
    if post.sender:
        candidates.add(post.sender.lower())
    return bool(candidates & blocked)


def event_opted_out(event: Event, optout: OptOut) -> bool:
    """Stufe 3: Event-UID auf der Sperrliste. Zusätzlich die Absender-Blockliste: Absender des
    Events oder eine seiner Quellen (`<source_type>:<source_id>`, auch bei zusammengeführten)."""
    if event.uid in optout.blocked_event_uids:
        return True
    blocked = {s.lower() for s in optout.blocked_senders}
    if event.sender and event.sender.lower() in blocked:
        return True
    sources = {link.post_key.rpartition(":")[0].lower() for link in event.links}
    return bool(sources & blocked)


def block(event: Event, reason: str) -> Event:
    """Setzt `gesperrt` und hängt den Grund an (einmal)."""
    reasons = event.reasons if reason in event.reasons else [*event.reasons, reason]
    return event.model_copy(update={"status": Status.GESPERRT, "reasons": reasons})
