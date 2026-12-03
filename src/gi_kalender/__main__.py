# SPDX-License-Identifier: AGPL-3.0-or-later
"""Einstiegspunkt: `python -m gi_kalender run [--dry-run] [--limit N]` und
`python -m gi_kalender sperren <UID oder Quellen-ID>`.

Ein Lauf: State laden, alle Quellen abrufen (pausierte nicht), die Quellposts künftiger Events
prüfen, neue und bearbeitete Posts extrahieren, Absagen anwenden, Duplikate zusammenführen,
aufräumen, State speichern und alle Feeds (Haupt-, Kanal- und Kategorie-Feeds, dazu index.html)
nach `FEED_DIR` schreiben.

Quellposts prüfen (bei jedem Lauf, auch ohne neue Posts): Für alle künftigen Events wird
nachgesehen, ob ihr Quellpost noch existiert, zuerst auf den ohnehin abgerufenen Seiten, sonst
einzeln (`SourceAdapter.lookup`). Ein gelöschter Post nimmt seine Events sofort aus allen Feeds
(Status `gesperrt`, Grund `quelle_geloescht`); ein zusammengeführtes Event verliert nur diesen
Link. Hat sich der Text eines Posts geändert, wird er neu extrahiert (nur dafür braucht ein Lauf
ohne neue Posts das LLM).

Früher Abbruch: Liefert keine Quelle einen neuen Post, ist nichts gelöscht oder bearbeitet und
ergäben die Feeds denselben Inhalt wie zuletzt (Fingerabdruck in seen.json), endet der Lauf ohne
LLM und ohne etwas zu schreiben ("keine neuen Posts"). Einmal am Tag (Europe/Berlin) werden die
Feeds trotzdem neu erzeugt. Ändert sich ihr Inhalt ohne neue Posts (Karenzzeit abgelaufen,
Absage abgelaufen), werden sie ebenfalls geschrieben.

Meldungen: Events, die in diesem Lauf gesperrt wurden (problematischer Inhalt, gelöschter
Quellpost, Opt-out), stehen in `RunReport.alerts`. `main` schreibt sie in die Job-Summary (ohne
Titel, das Log ist öffentlich), gibt eine Warnung aus und legt den Text für ein Issue im privaten
State-Repo unter `ALERT_PATH` ab. Der Exit-Code bleibt davon unberührt.

- `--dry-run` ruft nur die Quellen ab: kein LLM-Aufruf, nichts wird geschrieben.
- `--limit N` verarbeitet je Quelle höchstens die N ältesten neuen Posts (der Rest folgt im
  nächsten Lauf).

Fällt eine Quelle aus (`FetchError`, auch wenn sie gar keine Posts liefert) oder scheitert eine
Extraktion, werden die übrigen Quellen trotzdem verarbeitet und veröffentlicht; der Exit-Code
ist dann 1, damit der Workflow-Lauf als fehlgeschlagen erscheint. Scheitert die Extraktion
eines Posts, endet die Quelle für diesen Lauf vor dem Post. Liegt der erste Fehlschlag des Posts
(Zeitstempel in seen.json) mehr als `LLM_POST_FAILURE_WINDOW_H` Stunden zurück, wird er
stattdessen übersprungen.

Ins Log kommen nur Zahlen (und die Kennungen der Quellen aus sources.yaml), nie Posttexte.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from gi_kalender import config, ics, store, validate
from gi_kalender.config import SourceConfig, SourcesFile
from gi_kalender.dedupe import (
    apply_cancellations,
    dedupe,
    detach_post,
    prune_decisions,
    source_of,
)
from gi_kalender.extract import process_post
from gi_kalender.llm import LLMClient, LLMError
from gi_kalender.models import Event, OptOut, Post, Status
from gi_kalender.sources import FetchError, SourceAdapter, adapter_for

AdapterFactory = Callable[[SourceConfig, SourcesFile], SourceAdapter]


@dataclass
class SourceReport:
    fetched: int = 0  # neue Posts laut Adapter (nach --limit)
    processed: int = 0  # davon erfolgreich verarbeitet und als gesehen markiert
    llm_errors: int = 0
    skipped: list[str] = field(default_factory=list)  # Post-IDs, endgültig übersprungen
    events: Counter[str] = field(default_factory=Counter)  # neue Events je Status
    cancelled: int = 0  # frühere Events, die dieser Lauf als abgesagt markiert hat
    failed: bool = False  # Abruf fehlgeschlagen
    paused: bool = False  # paused: true in sources.yaml, nicht abgerufen
    checked: int = 0  # geprüfte Quellposts künftiger Events
    deleted: int = 0  # davon gelöscht
    edited: int = 0  # davon bearbeitet und neu extrahiert
    check_errors: int = 0  # Einzelabruf ohne klares Ergebnis (Post bleibt, wie er ist)

    def line(self, source_id: str) -> str:
        if self.paused:
            return f"{source_id}: pausiert"
        if self.failed:
            return f"{source_id}: Abruf fehlgeschlagen"
        statuses = ", ".join(f"{s.value} {self.events[s.value]}" for s in Status)
        return (
            f"{source_id}: {self.fetched} neue Posts, {self.processed} verarbeitet, "
            f"{self.llm_errors} LLM-Fehler; neue Events: {statuses}; abgesagt: {self.cancelled}; "
            f"Quellposts geprüft: {self.checked}, gelöscht: {self.deleted}, "
            f"bearbeitet: {self.edited}, unklar: {self.check_errors}"
        )

    def skip_lines(self, source_id: str) -> list[str]:
        return [
            f"{source_id}: Post {pid} übersprungen, erster Fehlschlag vor mehr als "
            f"{config.LLM_POST_FAILURE_WINDOW_H} h"
            for pid in self.skipped
        ]


@dataclass(frozen=True)
class Alert:
    """Ein in diesem Lauf gesperrtes Event (für Job-Summary und Issue; nie der Posttext)."""

    uid: str
    title: str
    start_date: date
    start_time: time | None
    source_ids: tuple[str, ...]
    permalinks: tuple[str, ...]
    reasons: tuple[str, ...]
    problem: str | None = None

    @classmethod
    def of(cls, event: Event) -> Alert:
        blocking = {validate.R_PROBLEMATIC, validate.R_SOURCE_DELETED, validate.R_OPTOUT}
        return cls(
            uid=event.uid,
            title=event.title,
            start_date=event.start_date,
            start_time=event.start_time,
            source_ids=tuple(event.source_ids),
            permalinks=tuple(event.permalinks),
            reasons=tuple(r for r in event.reasons if r in blocking) or tuple(event.reasons),
            problem=event.problem,
        )

    @property
    def when(self) -> str:
        day = self.start_date.isoformat()
        return f"{day} {self.start_time:%H:%M}" if self.start_time is not None else day


@dataclass
class RunReport:
    sources: dict[str, SourceReport] = field(default_factory=dict)
    duplicates_merged: int = 0
    same_event_asked: int = 0  # Grenzfälle, die das LLM in diesem Lauf beantwortet hat
    same_event_errors: int = 0
    feed: Counter[str] = field(default_factory=Counter)  # Events je Feed-Status
    feed_cancelled: int = 0  # davon mit STATUS:CANCELLED
    dry_run: bool = False  # nur abgerufen
    idle: bool = False  # keine neuen Posts, nichts geschrieben
    daily_rebuild: bool = False  # keine neuen Posts, Feeds trotzdem neu erzeugt
    feed_files: int = 0  # Zahl der geschriebenen Feeds
    alerts: list[Alert] = field(default_factory=list)  # in diesem Lauf gesperrte Events
    blocked_entry: str | None = None  # nur `sperren`: neuer Eintrag in optout.yaml

    @property
    def ok(self) -> bool:
        return not self.same_event_errors and not any(
            r.failed or r.llm_errors for r in self.sources.values()
        )

    def lines(self) -> list[str]:
        out = []
        for source_id, report in self.sources.items():
            out.append(report.line(source_id))
            out.extend(report.skip_lines(source_id))
        if self.dry_run:
            return out
        if self.idle:
            out.append("keine neuen Posts")
            return out
        if self.daily_rebuild:
            out.append("keine neuen Posts; Feeds werden neu erzeugt")
        out.append(
            f"Duplikate zusammengeführt: {self.duplicates_merged} "
            f"(Grenzfälle per LLM entschieden: {self.same_event_asked}, "
            f"LLM-Fehler: {self.same_event_errors})"
        )
        if self.feed_files:
            out.append(f"Feeds geschrieben: {self.feed_files}")
        out.append(
            f"Feed {config.FEED_CHECKED}: {self.feed[Status.GEPRUEFT.value]}, "
            f"{config.FEED_UNCERTAIN}: {self.feed[Status.UNSICHER.value]}, "
            f"davon abgesagt: {self.feed_cancelled}"
        )
        out.append(f"In diesem Lauf gesperrt oder gelöscht: {len(self.alerts)}")
        return out


def _source_key(adapter: SourceAdapter) -> str:
    return f"{adapter.type_name}:{adapter.source.id}"


def _merge_new(events: list[Event], new: list[Event]) -> list[Event]:
    """Hängt neue Events an; ein Event mit bereits vorhandener UID ersetzt das alte."""
    uids = {e.uid for e in new}
    return [e for e in events if e.uid not in uids] + new


def _upcoming(event: Event, today: date) -> bool:
    return bool(event.rrule) or (event.end_date or event.start_date) >= today


def _numeric_desc(post_id: str) -> tuple:
    return (0, -int(post_id)) if post_id.isdigit() else (1, post_id)


@dataclass
class _CheckResult:
    events: list[Event]
    edited: list[tuple[SourceReport, str, Post]]  # (Bericht, Quellen-Schlüssel, neuer Post)
    deleted: int = 0


def _fill_hash(event: Event, post_key: str, text_hash: str) -> Event:
    """Trägt den Fingerabdruck nach (Events aus der Zeit vor der Bearbeitungsprüfung)."""
    update: dict = {}
    if event.post_key == post_key and event.post_hash is None:
        update["post_hash"] = text_hash
    links = [
        link.model_copy(update={"post_hash": text_hash})
        if link.post_key == post_key and link.post_hash is None
        else link
        for link in event.more_sources
    ]
    if links != event.more_sources:
        update["more_sources"] = links
    return event.model_copy(update=update) if update else event


def check_sources(
    events: list[Event],
    adapters: dict[str, SourceAdapter],
    reports: dict[str, SourceReport],
    today: date,
) -> _CheckResult:
    """Prüft die Quellposts künftiger Events: gelöscht, bearbeitet oder unverändert."""
    wanted: dict[str, dict[str, set[str | None]]] = defaultdict(lambda: defaultdict(set))
    for event in events:
        if validate.R_SOURCE_DELETED in event.reasons or not _upcoming(event, today):
            continue
        for link in event.links:
            source_id = source_of(link.post_key)
            if source_id in adapters:
                wanted[source_id][link.post_key].add(link.post_hash)

    edited: list[tuple[SourceReport, str, Post]] = []
    deleted_keys: list[str] = []
    for source_id, posts in wanted.items():
        adapter, report = adapters[source_id], reports[source_id]
        lookups = 0
        for post_key in sorted(posts, key=lambda k: _numeric_desc(k.rpartition(":")[2])):
            post_id = post_key.rpartition(":")[2]
            post = adapter.observed.get(post_id)
            if post is None:
                if lookups >= config.SOURCE_CHECK_MAX_LOOKUPS:
                    continue  # im nächsten Lauf
                lookups += 1
                try:
                    post = adapter.lookup(post_id)
                except FetchError:
                    report.check_errors += 1
                    continue
                if post is None:
                    report.checked += 1
                    report.deleted += 1
                    deleted_keys.append(post_key)
                    continue
            report.checked += 1
            known = {h for h in posts[post_key] if h is not None}
            if known and post.text_hash not in known:
                edited.append((report, _source_key(adapter), post))
            elif None in posts[post_key]:
                events = [_fill_hash(e, post_key, post.text_hash) for e in events]

    result = _CheckResult(events=events, edited=edited)
    for post_key in deleted_keys:
        kept, removed = detach_post(result.events, post_key)
        result.events = kept + [validate.block(e, validate.R_SOURCE_DELETED) for e in removed]
        result.deleted += 1
    return result


def apply_optout(events: list[Event], optout: OptOut) -> list[Event]:
    """Sperrt gespeicherte Events, die (inzwischen) auf einer Opt-out-Liste stehen."""
    return [
        validate.block(e, validate.R_OPTOUT)
        if e.status is not Status.GESPERRT and validate.event_opted_out(e, optout)
        else e
        for e in events
    ]


def _new_alerts(events: list[Event], blocked_before: set[str]) -> list[Alert]:
    fresh = [e for e in events if e.status is Status.GESPERRT and e.uid not in blocked_before]
    return [Alert.of(e) for e in sorted(fresh, key=lambda e: (e.start_date, e.uid))]


def _publish(
    events: list[Event],
    optout: OptOut,
    settings: SourcesFile,
    seen: store.Seen,
    report: RunReport,
    *,
    state_dir: Path | str | None,
    feed_dir: Path | str | None,
    now: datetime,
) -> None:
    """Speichert State und schreibt alle Feeds; füllt die Feed-Zahlen im Bericht."""
    files = ics.render_feeds(events, optout, settings, now)
    seen.prune(now)
    seen.feeds_built_on = now.astimezone(config.TIMEZONE).date()
    seen.feeds_hash = ics.feeds_digest(files)
    seen.same_event = prune_decisions(seen.same_event, events)
    store.save_seen(seen, state_dir)
    store.save_events(events, state_dir)
    paths = ics.write_files(files, feed_dir)
    report.feed_files = sum(p.suffix == ".ics" for p in paths)
    published = ics.publishable(events, optout, now, settings)
    report.feed.update(e.status.value for e in published)
    report.feed_cancelled = sum(e.cancelled is not None for e in published)


def run(
    settings: SourcesFile,
    llm_factory: Callable[[], LLMClient],
    *,
    dry_run: bool = False,
    limit: int | None = None,
    state_dir: Path | str | None = None,
    feed_dir: Path | str | None = None,
    now: datetime | None = None,
    adapters: AdapterFactory = adapter_for,
) -> RunReport:
    now = now or datetime.now(UTC)
    today = now.astimezone(config.TIMEZONE).date()
    report = RunReport()
    seen = store.load_seen(state_dir, now)

    # 1. Alle Quellen abrufen (pausierte nicht).
    fetched: list[tuple[SourceReport, str, list[Post]]] = []
    active: dict[str, SourceAdapter] = {}
    for source in settings.sources:
        source_report = report.sources[source.id] = SourceReport()
        if source.paused:
            source_report.paused = True
            continue
        adapter = adapters(source, settings)
        key = _source_key(adapter)
        known = seen.sources.get(key)
        seen_keys = {f"{key}:{pid}" for pid in known.processed} if known else set()
        since = seen.since_id(key)
        try:
            posts = adapter.fetch(seen_keys, int(since) if since and since.isdigit() else None)
        except FetchError:
            source_report.failed = True
            continue
        active[source.id] = adapter
        if limit is not None:
            posts = posts[:limit]
        source_report.fetched = len(posts)
        fetched.append((source_report, key, posts))

    if dry_run:
        report.dry_run = True
        return report

    # 2. Quellposts künftiger Events prüfen: gelöscht oder bearbeitet?
    events = store.load_events(state_dir)
    optout = store.load_optout(state_dir)
    blocked_before = {e.uid for e in events if e.status is Status.GESPERRT}
    checked = check_sources(events, active, report.sources, today)
    events = apply_optout(checked.events, optout)

    has_new = any(posts for _, _, posts in fetched)
    needs_llm = has_new or bool(checked.edited)
    if not needs_llm and not checked.deleted:
        files = ics.render_feeds(events, optout, settings, now)
        if seen.feeds_built_on == today and seen.feeds_hash == ics.feeds_digest(files):
            report.idle = True  # nichts zu tun: kein LLM, nichts schreiben
            return report
        report.daily_rebuild = True

    # 3. Neue Posts extrahieren.
    allowed = settings.allowed_handles()
    llm = llm_factory() if needs_llm else None
    window = timedelta(hours=config.LLM_POST_FAILURE_WINDOW_H)
    for source_report, key, posts in fetched:
        for post in posts:  # aufsteigend nach Post-ID
            try:
                result = process_post(post, llm, allowed_handles=allowed, optout=optout, now=now)
            except LLMError:
                source_report.llm_errors += 1
                first_failure = seen.record_failure(key, post.post_id, now)
                if now - first_failure <= window:
                    # Abbrechen statt überspringen: Sonst stiege `max_post_id` über den Post
                    # hinaus und er würde nie wieder abgerufen. Der nächste Lauf beginnt hier.
                    break
                # Scheitert seit über einem Tag: als gesehen markieren, die Quelle läuft weiter.
                seen.mark(key, post.post_id, now)
                source_report.skipped.append(post.post_id)
                continue
            events, cancelled = apply_cancellations(events, result.cancellations, post, now)
            events = _merge_new(events, result.events)
            seen.mark(key, post.post_id, now)
            source_report.processed += 1
            source_report.cancelled += cancelled
            source_report.events.update(e.status.value for e in result.events)

    # 4. Bearbeitete Posts neu extrahieren; ihre alten Events weichen den neuen.
    for source_report, _key, post in checked.edited:
        try:
            result = process_post(post, llm, allowed_handles=allowed, optout=optout, now=now)
        except LLMError:
            source_report.llm_errors += 1  # alte Events bleiben, nächster Lauf versucht es
            continue
        events, _removed = detach_post(events, post.key)
        events, cancelled = apply_cancellations(events, result.cancellations, post, now)
        events = _merge_new(events, result.events)
        source_report.edited += 1
        source_report.cancelled += cancelled
        source_report.events.update(e.status.value for e in result.events)

    # 5. Zusammenführen, aufräumen, speichern, Feeds schreiben.
    merged = dedupe(
        events,
        llm.same_event if llm is not None else None,
        seen.same_event,
        settings.isolated_ids(),
    )
    events = store.prune_events(merged.events, now)
    seen.same_event = merged.decisions
    report.duplicates_merged = merged.merged
    report.same_event_asked = merged.asked
    report.same_event_errors = merged.llm_errors
    report.alerts = _new_alerts(events, blocked_before)
    _publish(
        events, optout, settings, seen, report, state_dir=state_dir, feed_dir=feed_dir, now=now
    )
    return report


# --- sperren -------------------------------------------------------------------


def block_entry(
    value: str,
    settings: SourcesFile,
    *,
    state_dir: Path | str | None = None,
    feed_dir: Path | str | None = None,
    now: datetime | None = None,
) -> RunReport:
    """Notbremse: trägt eine Event-UID oder eine ganze Quelle in optout.yaml ein, sperrt die
    betroffenen Events im State und baut alle Feeds sofort neu (ohne Abruf, ohne LLM).

    Wirft `ValueError`, wenn `value` weder eine UID noch eine Quellen-ID aus sources.yaml ist.
    """
    now = now or datetime.now(UTC)
    value = value.strip()
    optout = store.load_optout(state_dir)
    source = settings.source(value)
    if source is not None:
        entry = f"{source.type}:{source.id}"
        optout.blocked_senders.append(entry)
    elif value.endswith(f"@{config.UID_DOMAIN}") and len(value) > len(config.UID_DOMAIN) + 1:
        entry = value
        optout.blocked_event_uids.append(entry)
    else:
        raise ValueError("weder eine Event-UID (…@gi-kalender) noch eine Quellen-ID")
    store.save_optout(optout, state_dir)
    optout = store.load_optout(state_dir)

    seen = store.load_seen(state_dir, now)
    events = store.load_events(state_dir)
    blocked_before = {e.uid for e in events if e.status is Status.GESPERRT}
    events = apply_optout(events, optout)
    report = RunReport(blocked_entry=entry, alerts=_new_alerts(events, blocked_before))
    _publish(
        events, optout, settings, seen, report, state_dir=state_dir, feed_dir=feed_dir, now=now
    )
    return report


# --- Meldungen ------------------------------------------------------------------


def _source_names(alert: Alert, settings: SourcesFile) -> str:
    names = []
    for source_id in alert.source_ids:
        source = settings.source(source_id)
        names.append(source.display_name if source is not None else source_id)
    return ", ".join(names)


def summary_markdown(alerts: list[Alert]) -> str:
    """Für die Job-Summary (öffentlich lesbar): ohne Titel und ohne Posttext."""
    rows = [
        f"| {a.when} | `{a.uid}` | {', '.join(a.source_ids)} | {', '.join(a.reasons)} |"
        for a in alerts
    ]
    return "\n".join(
        [
            f"### Gesperrt oder gelöscht: {len(alerts)}",
            "",
            "| Termin | UID | Quelle | Grund |",
            "|---|---|---|---|",
            *rows,
            "",
            "Details (mit Titel) im Issue des privaten State-Repos.",
            "",
        ]
    )


def issue_markdown(alerts: list[Alert], settings: SourcesFile) -> str:
    """Für das Issue im privaten State-Repo: Titel, Datum, Quelle, Grund, kein Posttext."""
    parts = [
        "Diese Termine wurden in diesem Lauf aus allen Feeds genommen.",
        "",
        "| Termin | Titel | Quelle | Grund | Links |",
        "|---|---|---|---|---|",
    ]
    for a in alerts:
        reason = ", ".join(a.reasons)
        if a.problem:
            reason += f": {a.problem}"
        cells = [
            a.when,
            a.title,
            _source_names(a, settings),
            reason,
            " ".join(a.permalinks),
        ]
        cells = [c.replace("|", "/").replace("\n", " ") for c in cells]
        parts.append("| " + " | ".join(cells) + " |")
    parts += ["", "UIDs:", *(f"- `{a.uid}`" for a in alerts), ""]
    return "\n".join(parts)


def report_alerts(
    alerts: list[Alert],
    settings: SourcesFile,
    *,
    summary_path: str | None = None,
    alert_path: str | None = None,
) -> list[str]:
    """Schreibt Job-Summary und Issue-Text; gibt die Zeilen fürs Log zurück (Warnung)."""
    if not alerts:
        return []
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as fh:
            fh.write(summary_markdown(alerts))
    if alert_path:
        Path(alert_path).write_text(issue_markdown(alerts, settings), encoding="utf-8")
    return [f"::warning title=gi-kalender::{len(alerts)} Events gesperrt oder gelöscht"]


def _default_llm(settings: SourcesFile) -> Callable[[], LLMClient]:
    def factory() -> LLMClient:
        # Import erst hier: --dry-run braucht weder das SDK noch einen API-Key.
        from gi_kalender.llm.anthropic_client import AnthropicClient

        return AnthropicClient(contact=settings.output.contact)

    return factory


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("muss mindestens 1 sein")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m gi_kalender", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="Quellen abrufen, extrahieren, Feeds schreiben")
    run_parser.add_argument(
        "--dry-run", action="store_true", help="nur abrufen: kein LLM, nichts schreiben"
    )
    run_parser.add_argument(
        "--limit", type=_positive, metavar="N", help="höchstens N neue Posts je Quelle"
    )
    block_parser = commands.add_parser(
        "sperren", help="Event-UID oder Quelle sperren und Feeds sofort neu bauen"
    )
    block_parser.add_argument("wert", help="Event-UID (…@gi-kalender) oder Quellen-ID")
    args = parser.parse_args(argv)

    settings = config.load_sources()
    if args.command == "sperren":
        try:
            report = block_entry(args.wert, settings)
        except ValueError as exc:
            print(f"Nicht gesperrt: {exc}")
            return 2
        print(f"Gesperrt: {report.blocked_entry}")
    else:
        report = run(settings, _default_llm(settings), dry_run=args.dry_run, limit=args.limit)
        if args.dry_run:
            print("Testlauf (--dry-run): kein LLM-Aufruf, nichts geschrieben")
    for line in report.lines():
        print(line)
    for line in report_alerts(
        report.alerts,
        settings,
        summary_path=os.environ.get(config.STEP_SUMMARY_ENV),
        alert_path=config.ALERT_PATH,
    ):
        print(line)
    if not report.ok:
        print("Lauf unvollständig: mindestens eine Quelle oder Extraktion ist fehlgeschlagen")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
