# SPDX-License-Identifier: AGPL-3.0-or-later
"""Datenmodelle: Post (Quelle), ExtractedEvent (LLM-Ausgabe), Event (gespeichert)."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, time
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from gi_kalender import config


class Post(BaseModel):
    """Ein Quellpost. `text` ist IMMER bereits durch pii.scrub gelaufen."""

    source_id: str  # z. B. "beispielkanal" aus sources.yaml
    source_type: str  # z. B. "telegram_public"
    post_id: str  # eindeutig innerhalb der Quelle
    permalink: str  # Link auf den Quellpost, z. B. https://t.me/<kanal>/<id>
    posted_at: datetime  # zeitzonenbehaftet
    sender: str | None = None  # Kennung für die Absender-Blockliste
    text: str = ""
    image_urls: list[str] = Field(default_factory=list)

    @property
    def key(self) -> str:
        """Schlüssel für seen.json."""
        return f"{self.source_type}:{self.source_id}:{self.post_id}"

    @property
    def text_hash(self) -> str:
        """Fingerabdruck des (gescrubbten) Texts; erkennt Bearbeitungen des Posts."""
        return text_hash(self.text)


def text_hash(text: str) -> str:
    normalized = " ".join(text.split())
    return hashlib.sha256(normalized.encode()).hexdigest()[:16]


class ExtractedEvent(BaseModel):
    """Ein Termin, wie ihn das LLM nach prompts/extract.md liefert."""

    title: str
    start_date: date
    start_time: time | None = None  # None = ganztägig
    end_date: date | None = None
    end_time: time | None = None
    location: str | None = None
    description: str | None = None
    rrule: str | None = None  # nur, wenn der Post eine Regel ausdrücklich nennt
    evidence: str = ""  # wörtliches Zitat, das Datum/Uhrzeit belegt
    evidence_source: Literal["text", "image"] = "text"
    confidence: float = Field(ge=0.0, le=1.0)


class Cancellation(BaseModel):
    """Absage oder Verschiebung eines früher angekündigten Termins, wie das LLM sie meldet.

    Bezieht sich immer auf einen Termin, den dieselbe Quelle früher angekündigt hat. Den neuen
    Termin einer Verschiebung meldet das LLM zusätzlich als normales `ExtractedEvent`.
    """

    kind: Literal["abgesagt", "verschoben"]
    title: str  # Titel des betroffenen Termins, wie der Post ihn nennt
    original_date: date | None = None  # altes Datum, falls im Post oder Bild genannt
    evidence: str = ""  # wörtliches Zitat, das die Absage/Verschiebung belegt
    evidence_source: Literal["text", "image"] = "text"


class Extraction(BaseModel):
    """Gesamte LLM-Ausgabe für einen Post."""

    events: list[ExtractedEvent] = Field(default_factory=list)
    cancellations: list[Cancellation] = Field(default_factory=list)
    # Inhaltsprüfung im selben Aufruf: menschenverachtende, rassistische, antisemitische, extrem
    # rechte oder gewaltverherrlichende Inhalte, Aufrufe zu Gewalt, Veröffentlichung privater
    # Adressen oder Daten von Personen.
    problematic: bool = False
    problem_reason: str | None = None


class Status(StrEnum):
    GEPRUEFT = "geprueft"
    UNSICHER = "unsicher"
    # Opt-out, problematischer Inhalt oder gelöschter Quellpost: bleibt gespeichert, erscheint
    # in keinem Feed (auch nicht im Unsicher-Feed).
    GESPERRT = "gesperrt"


class SourceLink(BaseModel):
    """Ein weiterer Quellpost desselben Termins (nach `dedupe` zusammengeführt)."""

    post_key: str
    permalink: str
    sharepic: bool = False
    uid: str | None = None  # eigene UID des Events dieses Posts vor dem Zusammenführen
    post_hash: str | None = None  # `Post.text_hash` bei der Extraktion
    posted_at: datetime | None = None  # für die Karenzzeit der Quelle


class CancelledBy(BaseModel):
    """Vermerk an einem Event, das ein späterer Post abgesagt oder verschoben hat."""

    kind: Literal["abgesagt", "verschoben"]
    permalink: str  # Post mit der Absage/Verschiebung
    at: datetime  # Zeitpunkt der Verarbeitung; steuert, wie lange STATUS:CANCELLED im Feed steht


class Event(ExtractedEvent):
    """Gespeichertes Event mit Herkunft und maschineller Einstufung."""

    uid: str
    source_id: str
    post_key: str
    permalink: str
    sender: str | None = None
    model: str | None = None
    status: Status = Status.UNSICHER
    reasons: list[str] = Field(default_factory=list)
    extracted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    sharepic: bool = False  # Quellpost hatte Bilder
    more_sources: list[SourceLink] = Field(default_factory=list)  # von dedupe
    cancelled: CancelledBy | None = None  # von extract.apply_cancellations
    # Eigene UID aus Post und Index; `uid` ist nach dem Zusammenführen die des ältesten Events.
    origin_uid: str | None = None
    post_hash: str | None = None  # `Post.text_hash` bei der Extraktion (Bearbeitungen erkennen)
    posted_at: datetime | None = None  # Zeitpunkt des Quellposts (Karenzzeit)
    problem: str | None = None  # Begründung des LLM bei problematischem Inhalt (gescrubbt)

    @property
    def permalinks(self) -> list[str]:
        return [self.permalink, *(s.permalink for s in self.more_sources)]

    @property
    def own_uid(self) -> str:
        """UID, die das Event aus seinem eigenen Post hätte (ohne Zusammenführung)."""
        if self.origin_uid:
            return self.origin_uid
        return self.uid if not self.more_sources else make_uid(self.post_key, 0)

    @property
    def own_link(self) -> SourceLink:
        return SourceLink(
            post_key=self.post_key,
            permalink=self.permalink,
            sharepic=self.sharepic,
            uid=self.own_uid,
            post_hash=self.post_hash,
            posted_at=self.posted_at,
        )

    @property
    def links(self) -> list[SourceLink]:
        """Alle Quellposts: der eigene zuerst, dann `more_sources`."""
        return [self.own_link, *self.more_sources]

    @property
    def source_ids(self) -> list[str]:
        """Quellen (IDs aus sources.yaml) aller Posts dieses Events, ohne Doppelte."""
        ids = [self.source_id]
        for link in self.more_sources:
            # post_key = <source_type>:<source_id>:<post_id>
            source_id = link.post_key.split(":")[1] if link.post_key.count(":") >= 2 else None
            if source_id and source_id not in ids:
                ids.append(source_id)
        return ids

    @property
    def sharepic_permalinks(self) -> list[str]:
        own = [self.permalink] if self.sharepic else []
        return own + [s.permalink for s in self.more_sources if s.sharepic]

    @property
    def all_day(self) -> bool:
        return self.start_time is None

    @classmethod
    def from_extracted(
        cls, extracted: ExtractedEvent, post: Post, model: str | None = None, index: int = 0
    ) -> Event:
        uid = make_uid(post.key, index)
        return cls(
            **extracted.model_dump(),
            uid=uid,
            origin_uid=uid,
            source_id=post.source_id,
            post_key=post.key,
            permalink=post.permalink,
            sender=post.sender,
            model=model,
            sharepic=bool(post.image_urls),
            post_hash=post.text_hash,
            posted_at=post.posted_at,
        )


def make_uid(post_key: str, index: int) -> str:
    """Stabile UID aus Quelle, Post-ID (`post_key`) und Index des Events im Post.

    Unabhängig von Titel und Datum: Ändert das LLM bei einer erneuten Extraktion Wortlaut oder
    Datum, bleibt die UID gleich und Kalender-Abos zeigen kein Duplikat.
    """
    digest = hashlib.sha256(f"{post_key}|{index}".encode()).hexdigest()
    return f"{digest[:20]}@{config.UID_DOMAIN}"


class OptOut(BaseModel):
    """Inhalt von state/optout.yaml."""

    blocked_senders: list[str] = Field(default_factory=list)
    blocked_event_uids: list[str] = Field(default_factory=list)
