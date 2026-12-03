# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live-Probe: extrahiert die neuesten Posts je Quelle und schreibt die Events als Tabelle.

Aufruf: `python -m gi_kalender.probe [--per-source N]`. Die Tabelle geht nach
`$GITHUB_STEP_SUMMARY` (sonst auf stdout). Schreibt keinen State und veröffentlicht nichts.
Ins Log kommen nur Zahlen, nie Posttexte.

Die Job-Summary ist öffentlich. Titel, Ort und Permalink stehen dort deshalb nur für Events,
die auch in einem öffentlichen Feed stünden (`ics.publishable`: nicht gesperrt, kein Opt-out,
keine pausierte Quelle, Karenzzeit abgelaufen). Alle anderen erscheinen nur als Zahl je Grund.
Pausierte Quellen werden nicht abgerufen. Ohne `optout.yaml` in `STATE_DIR` ist die
Blockliste unbekannt; dann zeigt die Probe gar keine Titel.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from gi_kalender import config, ics, store, validate
from gi_kalender.config import SourcesFile
from gi_kalender.extract import extract_post
from gi_kalender.llm import LLMClient, LLMError
from gi_kalender.llm.anthropic_client import AnthropicClient
from gi_kalender.models import Event, OptOut, Status
from gi_kalender.sources import FetchError, adapter_for

HEADER = "| Titel | Start | Ort | Status | Permalink |\n|---|---|---|---|---|\n"


def _cell(value: str | None) -> str:
    return (value or "–").replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").strip()


def _start(event: Event) -> str:
    start = event.start_date.isoformat()
    if event.start_time is not None:
        start += f" {event.start_time:%H:%M}"
    return start + (" (RRULE)" if event.rrule else "")


def row(event: Event) -> str:
    status = event.status.value
    if event.reasons:
        status += f" ({', '.join(event.reasons)})"
    return (
        f"| {_cell(event.title)} | {_start(event)} | {_cell(event.location)} | "
        f"{_cell(status)} | {event.permalink} |\n"
    )


# Gründe, aus denen ein Event in keinem öffentlichen Feed stünde (nur als Zahl in der Summary).
HIDDEN_OPTOUT_UNKNOWN = "opt_out_liste_fehlt"
HIDDEN_PAUSED = "quelle_pausiert"
HIDDEN_DELAY = "karenzzeit"
HIDDEN_HASHTAG = "opt_out_hashtag"
HIDDEN_OTHER = "nicht_veroeffentlicht"


def hidden_reason(
    event: Event, optout: OptOut | None, settings: SourcesFile, now: datetime
) -> str | None:
    """None, wenn das Event in einem öffentlichen Feed stünde (`ics.publishable`), sonst ein
    Grund ohne Inhalt des Posts."""
    if optout is None:
        return HIDDEN_OPTOUT_UNKNOWN
    if ics.publishable([event], optout, now, settings):
        return None
    if event.status is Status.GESPERRT:
        return f"gesperrt: {', '.join(event.reasons) or 'ohne Grund'}"
    if validate.event_opted_out(event, optout):
        return validate.R_OPTOUT
    if ics.paused(event, settings):
        return HIDDEN_PAUSED
    if not ics.delay_due(event, settings, now):
        return HIDDEN_DELAY
    if config.OPTOUT_HASHTAG in f"{event.title} {event.description or ''}".lower():
        return HIDDEN_HASHTAG
    return HIDDEN_OTHER


def probe(
    settings: SourcesFile,
    llm: LLMClient,
    per_source: int,
    optout: OptOut | None = None,
    now: datetime | None = None,
) -> tuple[str, bool]:
    """Gibt die Markdown-Zusammenfassung und ob alles fehlerfrei lief zurück.

    `optout` ist die Opt-out-Liste aus dem State; None heißt unbekannt (keine Titel).
    """
    allowed = settings.allowed_handles()
    lines = ["## Probe: Extraktion live\n\n"]
    if optout is None:
        lines.append("Opt-out-Liste nicht verfügbar: nur Zahlen, keine Titel.\n\n")
    ok = True
    for source in settings.sources:
        if source.paused:
            print(f"{source.id}: pausiert, nicht abgerufen")
            lines.append(f"### {source.id}: pausiert, nicht abgerufen\n\n")
            continue
        try:
            posts = adapter_for(source, settings).fetch()[-per_source:]
        except FetchError as exc:
            print(f"{source.id}: Abruf fehlgeschlagen ({type(exc).__name__})")
            lines.append(f"### {source.id}\n\nAbruf fehlgeschlagen: `{type(exc).__name__}`\n\n")
            ok = False
            continue
        events: list[Event] = []
        failed: list[str] = []
        opted_out_posts = 0
        for post in posts:
            if optout is not None and validate.post_opted_out(post, optout):
                opted_out_posts += 1
                continue
            try:
                events.extend(extract_post(post, llm, allowed_handles=allowed, optout=optout))
            except LLMError as exc:
                print(f"{source.id}/{post.post_id}: {exc}")
                failed.append(post.permalink)
        ok = ok and not failed
        at = now or datetime.now(UTC)
        shown: list[Event] = []
        hidden: Counter[str] = Counter()
        for event in events:
            reason = hidden_reason(event, optout, settings, at)
            if reason is None:
                shown.append(event)
            else:
                hidden[reason] += 1
        print(
            f"{source.id}: {len(posts)} Posts, {len(events)} Events, {len(shown)} sichtbar, "
            f"{sum(hidden.values())} nicht veröffentlicht, {len(failed)} Fehler"
        )
        lines.append(f"### {source.id}: {len(posts)} Posts, {len(events)} Events\n\n")
        lines.extend(f"Extraktion fehlgeschlagen: {link}\n\n" for link in failed)
        if opted_out_posts:
            lines.append(f"Posts mit Opt-out (nicht ausgewertet): {opted_out_posts}\n\n")
        if shown:
            lines.append(HEADER + "".join(row(e) for e in shown) + "\n")
        if hidden:
            counts = ", ".join(f"{reason} {n}" for reason, n in sorted(hidden.items()))
            lines.append(f"Nicht veröffentlicht (nur Anzahl): {counts}\n\n")
    return "".join(lines), ok


def load_optout_if_present() -> OptOut | None:
    """Opt-out-Liste aus `STATE_DIR`; None, wenn dort keine `optout.yaml` liegt."""
    if not (config.STATE_DIR / store.OPTOUT_FILE).exists():
        return None
    return store.load_optout(config.STATE_DIR)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--per-source", type=int, default=5)
    args = parser.parse_args(argv)

    settings = config.load_sources()
    llm = AnthropicClient(contact=settings.output.contact)
    summary, ok = probe(settings, llm, args.per_source, optout=load_optout_if_present())
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with Path(target).open("a", encoding="utf-8") as fh:
            fh.write(summary)
    else:
        sys.stdout.write(summary)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
