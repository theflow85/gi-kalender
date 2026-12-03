# SPDX-License-Identifier: AGPL-3.0-or-later
"""State-Persistenz: seen.json, events.json und optout.yaml unter STATE_DIR.

Gespeichert wird ausschließlich bereits PII-gescrubbter Inhalt (`Event` enthält nur
LLM-Ausgabe auf Basis gescrubbten Textes, `Seen` nur IDs und Daten). Rohtext kennt
dieses Modul nicht. Schreibzugriffe sind atomar (tmp-Datei + rename) und deterministisch
sortiert, damit Git-Diffs im State-Repo klein bleiben.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from gi_kalender import config
from gi_kalender.models import Event, OptOut

SEEN_FILE = "seen.json"
EVENTS_FILE = "events.json"
OPTOUT_FILE = "optout.yaml"


def _resolve(state_dir: Path | str | None) -> Path:
    return Path(state_dir) if state_dir is not None else Path(config.STATE_DIR)


def _today(now: datetime | None) -> date:
    return (now or datetime.now(config.TIMEZONE)).astimezone(config.TIMEZONE).date()


def _write_atomic(path: Path, text: str) -> None:
    """Schreibt `text` über eine tmp-Datei im selben Verzeichnis und benennt sie um."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return  # unverändert: Datei nicht anfassen
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _dump_json(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _post_id_order(post_id: str) -> tuple[int, int | str]:
    """Sortierschlüssel: numerische IDs numerisch, sonstige nach Text (hinter den numerischen)."""
    return (0, int(post_id)) if post_id.isdigit() else (1, post_id)


# --- seen.json -------------------------------------------------------------


class SeenSource(BaseModel):
    max_post_id: str | None = None  # höchste je verarbeitete ID, bleibt auch nach dem Aufräumen
    processed: dict[str, date] = Field(default_factory=dict)  # post_id -> Tag der Verarbeitung
    # post_id -> Zeitpunkt (UTC) des ersten gescheiterten Laufs
    failures: dict[str, datetime] = Field(default_factory=dict)


class Seen(BaseModel):
    """Verarbeitete Posts, je Quelle (Schlüssel: `<source_type>:<source_id>`)."""

    sources: dict[str, SeenSource] = Field(default_factory=dict)
    # Tag (Europe/Berlin), an dem die Feeds zuletzt erzeugt wurden. Ein Lauf ohne neue Posts
    # erzeugt sie nur, wenn das nicht heute war oder sich ihr Inhalt geändert hat.
    feeds_built_on: date | None = None
    feeds_hash: str | None = None  # Fingerabdruck der zuletzt geschriebenen Feeds
    # dedupe: LLM-Antworten auf Grenzfälle, Schlüssel "<uid>|<uid>" (sortiert) -> gleich?
    same_event: dict[str, bool] = Field(default_factory=dict)

    def is_seen(self, source_key: str, post_id: str) -> bool:
        src = self.sources.get(source_key)
        return src is not None and post_id in src.processed

    def since_id(self, source_key: str) -> str | None:
        src = self.sources.get(source_key)
        return src.max_post_id if src else None

    def record_failure(
        self, source_key: str, post_id: str, now: datetime | None = None
    ) -> datetime:
        """Vermerkt einen gescheiterten Lauf für den Post und gibt den Zeitpunkt des ersten
        Fehlschlags zurück (beim ersten Mal `now`)."""
        src = self.sources.setdefault(source_key, SeenSource())
        return src.failures.setdefault(post_id, (now or datetime.now(UTC)).astimezone(UTC))

    def mark(self, source_key: str, post_id: str, now: datetime | None = None) -> None:
        src = self.sources.setdefault(source_key, SeenSource())
        src.processed.setdefault(post_id, _today(now))
        src.failures.pop(post_id, None)
        if src.max_post_id is None or _post_id_order(post_id) > _post_id_order(src.max_post_id):
            src.max_post_id = post_id

    def prune(self, now: datetime | None = None) -> int:
        """Entfernt verarbeitete IDs älter als SEEN_RETENTION_DAYS. `max_post_id` bleibt."""
        cutoff = _today(now) - timedelta(days=config.SEEN_RETENTION_DAYS)
        removed = 0
        for src in self.sources.values():
            old = [pid for pid, seen_on in src.processed.items() if seen_on < cutoff]
            for pid in old:
                del src.processed[pid]
            removed += len(old)
        return removed


def _migrate_failures(data: dict, now: datetime | None) -> None:
    """Alte Zähler (`failures: {post_id: Anzahl}`) werden zum Zeitpunkt des Ladens: Der Post
    bekommt ab jetzt das volle Zeitfenster `LLM_POST_FAILURE_WINDOW_H`."""
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
    for src in (data.get("sources") or {}).values():
        failures = src.get("failures") or {}
        for post_id, value in failures.items():
            if isinstance(value, int):
                failures[post_id] = stamp


def load_seen(state_dir: Path | str | None = None, now: datetime | None = None) -> Seen:
    path = _resolve(state_dir) / SEEN_FILE
    if not path.exists():
        return Seen()
    data = json.loads(path.read_text(encoding="utf-8"))
    _migrate_failures(data, now)
    return Seen.model_validate(data)


def save_seen(seen: Seen, state_dir: Path | str | None = None) -> None:
    data = seen.model_dump(mode="json")
    for src in data["sources"].values():
        src["processed"] = dict(sorted(src["processed"].items(), key=lambda kv: kv[0]))
        src["failures"] = dict(sorted(src["failures"].items(), key=lambda kv: kv[0]))
    data["same_event"] = dict(sorted(data["same_event"].items()))
    _write_atomic(_resolve(state_dir) / SEEN_FILE, _dump_json(data))


# --- events.json -----------------------------------------------------------


def event_end_date(event: Event) -> date:
    return event.end_date or event.start_date


def prune_events(events: list[Event], now: datetime | None = None) -> list[Event]:
    """Behält nur Events, deren Ende höchstens EVENT_RETENTION_DAYS zurückliegt."""
    cutoff = _today(now) - timedelta(days=config.EVENT_RETENTION_DAYS)
    return [e for e in events if event_end_date(e) >= cutoff]


def load_events(state_dir: Path | str | None = None) -> list[Event]:
    path = _resolve(state_dir) / EVENTS_FILE
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [Event.model_validate(item) for item in raw["events"]]


def save_events(events: list[Event], state_dir: Path | str | None = None) -> None:
    ordered = sorted(events, key=lambda e: (e.start_date, e.uid))
    data = {"events": [e.model_dump(mode="json") for e in ordered]}
    _write_atomic(_resolve(state_dir) / EVENTS_FILE, _dump_json(data))


# --- optout.yaml -----------------------------------------------------------


def load_optout(state_dir: Path | str | None = None) -> OptOut:
    """Lädt optout.yaml; fehlende oder leere Datei ergibt leere Listen."""
    path = _resolve(state_dir) / OPTOUT_FILE
    if not path.exists():
        return OptOut()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return OptOut.model_validate({k: v or [] for k, v in data.items()})


_OPTOUT_HEADER = """\
# Opt-out für gi-kalender (privat). Siehe optout.example.yaml im Code-Repo.
# blocked_senders: Absender oder ganze Quellen ("telegram_public:<id>")
# blocked_event_uids: einzelne Events (UID aus dem Kalendereintrag)
"""


def save_optout(optout: OptOut, state_dir: Path | str | None = None) -> None:
    """Schreibt optout.yaml (sortiert, ohne Doppelte). Kommentare der alten Datei gehen verloren."""
    data = {
        "blocked_senders": sorted(set(optout.blocked_senders)),
        "blocked_event_uids": sorted(set(optout.blocked_event_uids)),
    }
    text = _OPTOUT_HEADER + yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    _write_atomic(_resolve(state_dir) / OPTOUT_FILE, text)


# --- Aufräumen -------------------------------------------------------------


def cleanup(state_dir: Path | str | None = None, now: datetime | None = None) -> None:
    """Lädt, räumt auf (Events > 30 Tage vorbei, seen > 60 Tage) und speichert zurück."""
    seen = load_seen(state_dir)
    seen.prune(now)
    save_seen(seen, state_dir)
    save_events(prune_events(load_events(state_dir), now), state_dir)
