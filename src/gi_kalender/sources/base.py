# SPDX-License-Identifier: AGPL-3.0-or-later
"""Interface für Quellen-Adapter (v1: telegram_public, später: Bot für Weiterleitungen)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from gi_kalender.config import SourceConfig, SourcesFile
from gi_kalender.models import Post


class FetchError(RuntimeError):
    """Der Abruf einer Quelle ist nach allen Wiederholungen fehlgeschlagen."""


class ParseError(FetchError):
    """Die Seite ließ sich laden, aber nicht (vollständig) parsen, z. B. nach Layoutänderung."""


class SourceAdapter(ABC):
    """Liefert Posts einer Quelle.

    Vertrag:
    - Jeder Post hat einen Permalink auf den Quellpost.
    - `Post.text` ist bereits durch `pii.scrub` gelaufen (Allowlist: `settings.allowed_handles()`).
      Ungescrubbter Text verlässt den Adapter nie.
    - Posts in `seen` (Schlüssel `Post.key`) und Posts mit numerischer ID <= `since_id`
      werden nicht zurückgegeben.
    - Atomar: schlägt der Abruf fehl, wird `FetchError` geworfen und es werden keine Teilergebnisse
      geliefert. Der Aufrufer darf `since_id` also erst nach einem erfolgreichen Lauf anheben.
    - Liefert die Quelle gar keine Posts oder lässt sich ein Post nicht parsen, wird `ParseError`
      (Unterklasse von `FetchError`) geworfen statt eines leeren Ergebnisses. Ein leeres Ergebnis
      bedeutet also immer: die Quelle wurde gelesen, aber es gibt nichts Neues.
    - Rückgabe aufsteigend nach Post-ID (älteste zuerst).
    - Nach einem erfolgreichen `fetch` enthält `observed` ALLE Posts der dabei gelesenen Seiten
      (auch bereits gesehene), gescrubbt, Schlüssel Post-ID. Daraus erkennt der Lauf
      Bearbeitungen und dass ein Quellpost noch existiert.
    - `lookup(post_id)` liest einen einzelnen Post: der Post (gescrubbt), None, wenn die Quelle
      ihn sicher nicht mehr hat (gelöscht), oder `FetchError`, wenn das unklar ist.
    """

    type_name: ClassVar[str]

    def __init__(self, source: SourceConfig, settings: SourcesFile) -> None:
        self.source = source
        self.settings = settings
        self.observed: dict[str, Post] = {}

    @abstractmethod
    def fetch(self, seen: set[str] | None = None, since_id: int | None = None) -> list[Post]:
        """Gibt neue Posts der Quelle zurück."""

    def lookup(self, post_id: str) -> Post | None:
        """Einzelner Post, None = gelöscht. Ohne Unterstützung: `FetchError` (unbekannt)."""
        raise FetchError(f"{self.type_name}: Einzelabruf nicht unterstützt")
