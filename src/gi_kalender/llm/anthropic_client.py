# SPDX-License-Identifier: AGPL-3.0-or-later
"""LLMClient-Implementierung über die Anthropic-API.

Strukturierte Ausgabe per Tool-Use: Das Modell meldet alle Termine über das Werkzeug
`termine_melden`, dessen JSON-Schema `models.Extraction` entspricht (`strict: true`): neue
Termine (`events`) und Absagen/Verschiebungen früher angekündigter Termine (`cancellations`).
Im selben Aufruf meldet das Modell, ob der Post problematisch ist (`problematisch`, `grund`).
Der System-Prompt (prompts/extract.md) wird gecacht; alles Veränderliche (Postdatum, Text,
Bilder) steht in der User-Nachricht dahinter.

`same_event` beantwortet Grenzfälle beim Zusammenführen („gleiche Veranstaltung? ja/nein“) über
das Werkzeug `antwort_melden` mit dem Modell `config.LLM_MODEL_SAME_EVENT`.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import anthropic
from pydantic import ValidationError

from gi_kalender import config
from gi_kalender.llm.base import LLMClient, LLMError, load_prompt
from gi_kalender.llm.images import ImageLoader, PreparedImage
from gi_kalender.models import Cancellation, Event, ExtractedEvent, Extraction, Post

log = logging.getLogger(__name__)

TOOL_NAME = "termine_melden"
SAME_EVENT_TOOL_NAME = "antwort_melden"

_WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


# Entspricht models.ExtractedEvent (tests/test_llm.py prüft die Felder). Strict Tool Use kennt
# keine Zahlen- und Längengrenzen und keine Regex-Muster; die prüft pydantic danach.
EVENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string", "description": "Kurzer sachlicher Titel, max. 120 Zeichen."},
        "start_date": {"type": "string", "format": "date", "description": "YYYY-MM-DD"},
        "start_time": _nullable({"type": "string", "description": "HH:MM, Europe/Berlin"}),
        "end_date": _nullable({"type": "string", "format": "date", "description": "YYYY-MM-DD"}),
        "end_time": _nullable({"type": "string", "description": "HH:MM, Europe/Berlin"}),
        "location": _nullable({"type": "string"}),
        "description": _nullable({"type": "string"}),
        "rrule": _nullable(
            {"type": "string", "description": "iCalendar-RRULE ohne 'RRULE:'-Präfix"}
        ),
        "evidence": {"type": "string", "description": "Wörtliches Zitat aus Post oder Bild."},
        "evidence_source": {"type": "string", "enum": ["text", "image"]},
        "confidence": {"type": "number", "description": "0.0 bis 1.0"},
    },
}
EVENT_SCHEMA["required"] = list(EVENT_SCHEMA["properties"])

# Entspricht models.Cancellation: Der Post meldet, dass ein früher angekündigter Termin abgesagt
# oder verschoben ist.
CANCELLATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "kind": {"type": "string", "enum": ["abgesagt", "verschoben"]},
        "title": {
            "type": "string",
            "description": "Titel des betroffenen Termins, wie der Post ihn nennt.",
        },
        "original_date": _nullable(
            {
                "type": "string",
                "format": "date",
                "description": "Altes Datum YYYY-MM-DD, falls genannt.",
            }
        ),
        "evidence": {
            "type": "string",
            "description": "Wörtliches Zitat, das die Absage oder Verschiebung belegt.",
        },
        "evidence_source": {"type": "string", "enum": ["text", "image"]},
    },
}
CANCELLATION_SCHEMA["required"] = list(CANCELLATION_SCHEMA["properties"])

TOOL: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": (
        "Meldet alle Veranstaltungstermine aus dem Post (events) und alle Absagen oder "
        "Verschiebungen früher angekündigter Termine (cancellations). Genau einmal pro Post "
        "aufrufen, mit leeren Listen, wenn der Post nichts davon enthält."
    ),
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "events": {"type": "array", "items": EVENT_SCHEMA},
            "cancellations": {"type": "array", "items": CANCELLATION_SCHEMA},
            "problematisch": {
                "type": "boolean",
                "description": "true, wenn der Post nach Regel 13 problematisch ist.",
            },
            "grund": _nullable(
                {
                    "type": "string",
                    "description": "Kurze sachliche Begründung, wenn problematisch; sonst null.",
                }
            ),
        },
        "required": ["events", "cancellations", "problematisch", "grund"],
    },
    "strict": True,
}

SAME_EVENT_TOOL: dict[str, Any] = {
    "name": SAME_EVENT_TOOL_NAME,
    "description": "Meldet, ob beide Einträge dieselbe Veranstaltung beschreiben.",
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {"gleich": {"type": "boolean"}},
        "required": ["gleich"],
    },
    "strict": True,
}


def _describe_event(event: Event) -> str:
    when = event.start_date.isoformat()
    if event.start_time is not None:
        when += f" {event.start_time:%H:%M}"
    return (
        f"Titel: {event.title.strip()}\n"
        f"Beginn: {when}\n"
        f"Ort: {(event.location or '').strip() or '(keine Angabe)'}\n"
        f"Beschreibung: {(event.description or '').strip() or '(keine)'}"
    )


def build_same_event_content(a: Event, b: Event) -> str:
    return (
        f"<eintrag_a>\n{_describe_event(a)}\n</eintrag_a>\n\n"
        f"<eintrag_b>\n{_describe_event(b)}\n</eintrag_b>\n\n"
        f"Gleiche Veranstaltung? Antworte mit dem Werkzeug {SAME_EVENT_TOOL_NAME}."
    )


def build_user_content(post: Post, images: list[PreparedImage]) -> list[dict[str, Any]]:
    """Bilder zuerst, dann Postdatum (Bezugspunkt für relative Angaben) und Text."""
    posted = post.posted_at.astimezone(config.TIMEZONE)
    header = (
        f"Veröffentlicht: {posted.date().isoformat()} ({_WEEKDAYS[posted.weekday()]}), "
        f"{posted:%H:%M} Uhr (Europe/Berlin)\n"
        f"Bilder: {len(images)}\n"
    )
    text = (
        f"{header}\n<post>\n{post.text.strip() or '(kein Text)'}\n</post>\n\n"
        f"Melde die Termine mit dem Werkzeug {TOOL_NAME}."
    )
    return [*(img.to_block() for img in images), {"type": "text", "text": text}]


def describe_errors(exc: ValidationError) -> str:
    """Nur Feldpfad und Fehlertyp, nie die Eingabewerte (sie stammen aus dem Post-Text)."""
    return "; ".join(
        f"{'.'.join(str(part) for part in err['loc']) or '<root>'}: {err['type']}"
        for err in exc.errors(include_input=False, include_context=False, include_url=False)
    )


def parse_tool_input(data: Any) -> Extraction:
    """Validiert die Tool-Eingabe gegen `Extraction`. Wirft ValueError bei Abweichung."""
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise ValueError("Tool-Eingabe ohne 'events'-Liste")
    cancellations = data.get("cancellations", [])
    if not isinstance(cancellations, list):
        raise ValueError("Tool-Eingabe: 'cancellations' ist keine Liste")
    problematic = data.get("problematisch", False)
    if not isinstance(problematic, bool):
        raise ValueError("Tool-Eingabe: 'problematisch' ist kein Wahrheitswert")
    reason = data.get("grund")
    result = Extraction(
        problematic=problematic,
        problem_reason=reason.strip() or None if isinstance(reason, str) else None,
    )
    for index, item in enumerate(data["events"]):
        try:
            result.events.append(ExtractedEvent.model_validate(item))
        except ValidationError as exc:
            raise ValueError(f"Event {index} ungültig: {describe_errors(exc)}") from None
    for index, item in enumerate(cancellations):
        try:
            result.cancellations.append(Cancellation.model_validate(item))
        except ValidationError as exc:
            raise ValueError(f"Absage {index} ungültig: {describe_errors(exc)}") from None
    return result


class AnthropicClient(LLMClient):
    def __init__(
        self,
        default_model: str = config.LLM_MODEL_DEFAULT,
        escalation_model: str = config.LLM_MODEL_ESCALATION,
        client: anthropic.Anthropic | None = None,
        image_loader: ImageLoader | None = None,
        contact: str | None = None,
    ) -> None:
        self.default_model = default_model
        self.escalation_model = escalation_model
        self._client = client
        self._images = image_loader or ImageLoader(contact=contact)
        self._system = [
            {
                "type": "text",
                "text": load_prompt("extract"),
                "cache_control": {"type": "ephemeral"},
            }
        ]
        self._same_event_system = load_prompt("same_event")
        # Bilder des zuletzt bearbeiteten Posts: Die Eskalation lädt sie nicht erneut.
        self._last_images: tuple[str, list[PreparedImage]] | None = None

    @property
    def client(self) -> anthropic.Anthropic:
        if self._client is None:
            self._client = anthropic.Anthropic(
                api_key=os.environ.get(config.LLM_API_KEY_ENV),
                timeout=config.LLM_TIMEOUT_S,
            )
        return self._client

    def _images_for(self, post: Post) -> list[PreparedImage]:
        if self._last_images is None or self._last_images[0] != post.key:
            self._last_images = (post.key, self._images.load(post.image_urls))
        return self._last_images[1]

    def _request(
        self,
        model: str,
        content: list[dict[str, Any]] | str,
        *,
        system: Any = None,
        tool: dict[str, Any] = TOOL,
        max_tokens: int = config.LLM_MAX_TOKENS,
        effort: str = config.LLM_EFFORT,
    ) -> Any:
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": self._system if system is None else system,
            "tools": [tool],
            # Erzwungenes tool_choice lehnen neuere Modelle ab; der Prompt verlangt den Aufruf,
            # `strict` garantiert das Schema.
            "tool_choice": {"type": "auto"},
            "output_config": {"effort": effort},
            "messages": [{"role": "user", "content": content}],
        }
        if model in config.LLM_MODELS_WITH_FALLBACK:
            kwargs["betas"] = [config.LLM_FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        try:
            return self.client.beta.messages.create(**kwargs)
        except anthropic.APIError as exc:  # Wiederholungen bei 429/5xx macht das SDK selbst
            raise LLMError(f"API-Fehler ({model}): {type(exc).__name__}") from exc

    def extract(self, post: Post, model: str | None = None) -> Extraction:
        model = model or self.default_model
        content = build_user_content(post, self._images_for(post))

        problem = "keine Antwort"
        for _attempt in range(config.LLM_RETRIES + 1):
            response = self._request(model, content)
            if response.stop_reason == "refusal":
                raise LLMError(f"Modell hat abgelehnt ({model})")
            calls = [
                block
                for block in response.content
                if block.type == "tool_use" and block.name == TOOL_NAME
            ]
            if response.stop_reason == "max_tokens":
                problem = "max_tokens erreicht"  # Tool-Eingabe wäre abgeschnitten
            elif not calls:
                problem = "kein Tool-Aufruf"
            else:
                try:
                    parts = [parse_tool_input(call.input) for call in calls]
                except ValueError as exc:
                    problem = str(exc)
                else:
                    reasons = [p.problem_reason for p in parts if p.problem_reason]
                    return Extraction(
                        events=[e for part in parts for e in part.events],
                        cancellations=[c for part in parts for c in part.cancellations],
                        problematic=any(p.problematic for p in parts),
                        problem_reason="; ".join(reasons) or None,
                    )
            log.warning("Unbrauchbare Antwort von %s: %s", model, problem)
        raise LLMError(f"Keine gültige Extraktion ({model}): {problem}")

    def same_event(self, a: Event, b: Event) -> bool:
        model = config.LLM_MODEL_SAME_EVENT
        content = build_same_event_content(a, b)
        problem = "keine Antwort"
        for _attempt in range(config.LLM_RETRIES + 1):
            response = self._request(
                model,
                content,
                system=self._same_event_system,
                tool=SAME_EVENT_TOOL,
                max_tokens=config.LLM_SAME_EVENT_MAX_TOKENS,
                effort=config.LLM_SAME_EVENT_EFFORT,
            )
            if response.stop_reason == "refusal":
                raise LLMError(f"Modell hat abgelehnt ({model})")
            answers = [
                block.input.get("gleich")
                for block in response.content
                if block.type == "tool_use"
                and block.name == SAME_EVENT_TOOL_NAME
                and isinstance(block.input, dict)
            ]
            if answers and all(isinstance(x, bool) for x in answers):
                return all(answers)
            problem = (
                "max_tokens erreicht"
                if response.stop_reason == "max_tokens"
                else ("kein gültiger Tool-Aufruf")
            )
            log.warning("Unbrauchbare Antwort von %s: %s", model, problem)
        raise LLMError(f"Keine gültige Antwort ({model}): {problem}")
