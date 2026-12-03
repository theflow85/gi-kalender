# SPDX-License-Identifier: AGPL-3.0-or-later
"""Post -> PII-Scrubber -> Vorfilter -> LLM -> PII-Scrubber -> Einstufung -> Eskalation.

Der zweite Scrubber-Durchlauf über die LLM-Ausgabe ist nötig, weil Kontaktdaten aus Sharepics
erst dort als Text auftauchen. Eskalation: Stuft `validate` ein Event als `unsicher` ein, wird
der Post genau einmal unabhängig vom Eskalationsmodell extrahiert. Liefert es für denselben
Termin ein Event, das `validate` als `geprueft` einstuft, ersetzt dieses das unsichere Event
(bestätigt). Sonst bleibt das ursprüngliche Event `unsicher`.

Inhaltsprüfung: Meldet das Standard- oder das Eskalationsmodell den Post als problematisch
(menschenverachtend, rassistisch, antisemitisch, extrem rechts, gewaltverherrlichend, Aufruf zu
Gewalt, private Adressen oder Daten), werden alle Events des Posts `gesperrt` (Grund
`inhalt_problematisch`) und seine Absagen verworfen.

Absagen und Verschiebungen (`Cancellation`) liefert das Standardmodell mit. Sie werden
gescrubbt und nur übernommen, wenn ein Beleg vorliegt; angewendet auf frühere Events werden
sie in `dedupe.apply_cancellations`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from gi_kalender import config, pii, validate
from gi_kalender.llm import LLMClient
from gi_kalender.models import (
    Cancellation,
    Event,
    ExtractedEvent,
    Extraction,
    OptOut,
    Post,
    Status,
)

# Felder der LLM-Ausgabe, die frei formulierten Text enthalten. `evidence` ist ein Zitat aus dem
# (bereits gescrubbten) Text oder aus dem Bild und wird deshalb ebenfalls gescrubbt.
SCRUBBED_FIELDS = ("title", "description", "location", "evidence")
SCRUBBED_CANCELLATION_FIELDS = ("title", "evidence")

# Ausdrückliche Werbekennzeichnung.
_AD_RE = re.compile(
    r"#(?:anzeige|werbung|ad|sponsored)\b|\b(?:rabattcode|gutscheincode|promo-?code)\b",
    re.IGNORECASE,
)

PROBLEM_NOTE_MAX_CHARS = 200

PREFILTER_TOO_SHORT = "zu_kurz"
PREFILTER_AD = "werbung"


def prefilter(post: Post) -> str | None:
    """Grund, aus dem der Post gar nicht erst ans LLM geht, oder None.

    Verworfen werden nur Werbung und sehr kurze Nachrichten, beides nur ohne Terminbezug und
    ohne Bild (ein Sharepic kann den Termin enthalten).
    """
    if post.image_urls:
        return None
    text = post.text.strip()
    if validate.DATE_HINT_RE.search(text):
        return None
    if len(text) < config.PREFILTER_MIN_CHARS:
        return PREFILTER_TOO_SHORT
    if _AD_RE.search(text):
        return PREFILTER_AD
    return None


def _scrub_fields[T: (ExtractedEvent, Cancellation)](
    item: T, fields: tuple[str, ...], allowed_handles: Iterable[str]
) -> T:
    allowed = frozenset(allowed_handles)
    update = {
        name: pii.scrub(value, allowed)
        for name in fields
        if isinstance(value := getattr(item, name), str)
    }
    return item.model_copy(update=update)


def scrub_extracted(event: ExtractedEvent, allowed_handles: Iterable[str]) -> ExtractedEvent:
    """Zweiter PII-Durchlauf über die Textfelder der LLM-Ausgabe."""
    return _scrub_fields(event, SCRUBBED_FIELDS, allowed_handles)


def cancellation_is_backed(cancellation: Cancellation, post: Post) -> bool:
    """Eine Absage zählt nur mit Beleg; ein Textbeleg muss wörtlich im Post stehen.

    Eine Absage entfernt ein Event aus dem Feed. Eine erfundene Absage wäre deshalb schlimmer
    als eine übersehene, die Prüfung ist bewusst streng.
    """
    evidence = validate.normalize(cancellation.evidence)
    if not evidence or not cancellation.title.strip():
        return False
    if cancellation.evidence_source == "text":
        return evidence in validate.normalize(post.text)
    return True


@dataclass
class PostResult:
    """Ergebnis für einen Post: neue Events und belegte Absagen/Verschiebungen."""

    events: list[Event] = field(default_factory=list)
    cancellations: list[Cancellation] = field(default_factory=list)
    problematic: bool = False


def _to_events(
    extracted: list[ExtractedEvent],
    post: Post,
    model: str,
    allowed_handles: frozenset[str],
    now: datetime,
) -> list[Event]:
    events = []
    for index, item in enumerate(extracted):
        event = Event.from_extracted(
            scrub_extracted(item, allowed_handles), post, model=model, index=index
        )
        event = event.model_copy(update={"extracted_at": now})
        events.append(validate.classify(event, post))
    return events


def _find_confirmation(event: Event, candidates: list[Event]) -> Event | None:
    """Das Event des Eskalationsmodells zum selben Termin (gleicher Tag, bevorzugt gleiche Zeit)."""
    same_day = [c for c in candidates if c.start_date == event.start_date]
    exact = [c for c in same_day if c.start_time == event.start_time]
    if exact:
        return exact[0]
    return same_day[0] if len(same_day) == 1 else None


def escalate(
    events: list[Event],
    post: Post,
    llm: LLMClient,
    allowed_handles: frozenset[str],
    now: datetime,
) -> tuple[list[Event], Extraction | None]:
    """Lässt unsichere Events einmal vom Eskalationsmodell nachprüfen.

    Gibt die Events und die Antwort des Eskalationsmodells zurück (None ohne Eskalation).
    """
    if not any(e.status is Status.UNSICHER for e in events):
        return events, None
    extraction = llm.extract(post, model=llm.escalation_model)
    second = _to_events(
        extraction.events,
        post,
        llm.escalation_model,
        allowed_handles,
        now,
    )
    result = []
    for event in events:
        if event.status is not Status.UNSICHER:
            result.append(event)
            continue
        match = _find_confirmation(event, second)
        if match is not None:
            second.remove(match)  # jedes Event bestätigt höchstens eines
        if match is not None and match.status is Status.GEPRUEFT:
            # UID des ersetzten Events behalten: Abos sehen eine Änderung, kein Duplikat.
            result.append(match.model_copy(update={"uid": event.uid}))
        else:
            reasons = [*event.reasons, validate.R_ESCALATION_NOT_CONFIRMED]
            result.append(event.model_copy(update={"reasons": reasons}))
    return result, extraction


def extract_post(
    post: Post,
    llm: LLMClient,
    *,
    allowed_handles: Iterable[str] = (),
    optout: OptOut | None = None,
    now: datetime | None = None,
) -> list[Event]:
    """Alle Events eines Posts (ohne Absagen), siehe `process_post`."""
    return process_post(post, llm, allowed_handles=allowed_handles, optout=optout, now=now).events


def process_post(
    post: Post,
    llm: LLMClient,
    *,
    allowed_handles: Iterable[str] = (),
    optout: OptOut | None = None,
    now: datetime | None = None,
) -> PostResult:
    """Alle Events eines Posts, eingestuft als `geprueft`, `unsicher` oder `gesperrt`, und die
    belegten Absagen/Verschiebungen, die der Post meldet.

    Opt-out per Hashtag oder Absender-Blockliste verhindert schon den LLM-Aufruf. Wirft
    `LLMError`, wenn die Extraktion scheitert; der Post gilt dann als nicht verarbeitet.
    """
    allowed = frozenset(allowed_handles)
    now = now or datetime.now(UTC)

    # Erster Scrubber-Durchlauf. Der Adapter liefert bereits gescrubbten Text; das hier ist
    # die Garantie für jeden Adapter (scrub ist idempotent).
    post = post.model_copy(update={"text": pii.scrub(post.text, allowed)})

    if validate.post_opted_out(post, optout or OptOut()):
        return PostResult()
    if prefilter(post) is not None:
        return PostResult()

    extraction = llm.extract(post)
    events = _to_events(extraction.events, post, llm.default_model, allowed, now)
    second = None
    if not extraction.problematic:  # gesperrt wird ohnehin, die Eskalation lohnt nicht
        events, second = escalate(events, post, llm, allowed, now)
    flagged = [x for x in (extraction, second) if x is not None and x.problematic]
    if flagged:
        reason = "; ".join(x.problem_reason for x in flagged if x.problem_reason)
        note = pii.scrub(reason, allowed)[:PROBLEM_NOTE_MAX_CHARS].strip() or None
        events = [
            validate.block(e, validate.R_PROBLEMATIC).model_copy(update={"problem": note})
            for e in events
        ]
        # Ein problematischer Post sagt nichts ab.
        return PostResult(events=events, problematic=True)
    cancellations = [
        c
        for c in (
            _scrub_fields(c, SCRUBBED_CANCELLATION_FIELDS, allowed)
            for c in extraction.cancellations
        )
        if cancellation_is_backed(c, post)
    ]

    if optout is not None:
        events = [
            validate.block(e, validate.R_OPTOUT) if validate.event_opted_out(e, optout) else e
            for e in events
        ]
    return PostResult(events=events, cancellations=cancellations)
