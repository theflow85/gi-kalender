# SPDX-License-Identifier: AGPL-3.0-or-later
"""Interface für die Event-Extraktion per LLM."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from importlib.resources import files

from gi_kalender.models import Event, Extraction, Post

_LEADING_COMMENT_RE = re.compile(r"\A\s*<!--.*?-->\s*", re.DOTALL)


class LLMError(RuntimeError):
    """Die Extraktion für einen Post ist fehlgeschlagen (API-Fehler, Ablehnung, kaputte Antwort).

    Der Aufrufer behandelt den Post dann als nicht verarbeitet und versucht es im nächsten Lauf
    erneut.
    """


def load_prompt(name: str) -> str:
    """Lädt prompts/<name>.md aus dem Paket, ohne den führenden SPDX-Kommentar."""
    text = files("gi_kalender").joinpath("prompts", f"{name}.md").read_text(encoding="utf-8")
    return _LEADING_COMMENT_RE.sub("", text, count=1)


class LLMClient(ABC):
    """Extrahiert Termine aus einem bereits gescrubbten Post.

    Die Implementierung lädt die Sharepics (`Post.image_urls`) selbst. `model` ist eine
    Modell-ID aus config.py (Standard oder Eskalation); None bedeutet den Standard der
    Implementierung. Die Rückgabe ist rohe LLM-Ausgabe: Der zweite PII-Durchlauf und die
    Einstufung passieren in `extract.py`.
    """

    default_model: str
    escalation_model: str

    @abstractmethod
    def extract(self, post: Post, model: str | None = None) -> Extraction:
        """Gibt alle im Post genannten Termine und Absagen/Verschiebungen zurück.

        Wirft `LLMError`, wenn keine verwertbare Antwort zustande kommt.
        """

    @abstractmethod
    def same_event(self, a: Event, b: Event) -> bool:
        """Grenzfall beim Zusammenführen: Beschreiben `a` und `b` dieselbe Veranstaltung?

        Beide Events haben denselben Start und einen passenden Ort, die Titel sind nur mäßig
        ähnlich. Titel und Beschreibungen sind bereits gescrubbt. Wirft `LLMError`, wenn keine
        verwertbare Antwort zustande kommt.
        """
