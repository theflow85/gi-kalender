# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline-Tests für den Lauf (`python -m gi_kalender run`): Fake-Quellen, Fake-LLM, tmp-State.

Kernfall ist die (erfundene) Spurensuche-Reihe von beispielkanal_umwelt: Post 83 kündigt den Film
für den 25.08. an, Post 84 verschiebt ihn ohne neues Datum, Post 85 nennt den neuen Termin 01.09.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import ClassVar

import pytest
from icalendar import Calendar

from gi_kalender import __main__ as cli
from gi_kalender import config, store
from gi_kalender.__main__ import run
from gi_kalender.llm import LLMError
from gi_kalender.models import Event, ExtractedEvent, Extraction, Post, Status
from gi_kalender.sources import FetchError, ParseError, SourceAdapter
from tests.test_extract import (
    FIXTURES,
    FakeLLM,
    expected_extraction,
    load_fixture,
    to_post,
)

SETTINGS = config.load_sources(Path(__file__).parent / "fixtures" / "sources.yaml")
GP = "beispielkanal_umwelt"
SPURENSUCHE = {pid: load_fixture(FIXTURES / "posts" / f"{GP}_{pid}.json") for pid in (83, 84, 85)}
POSTS = {pid: to_post(fx) for pid, fx in SPURENSUCHE.items()}
# Kurz nach Post 85; die Pipeline vergleicht mit dem Postdatum, nie mit der echten Uhr.
NOW = datetime(2026, 8, 28, 10, 0, tzinfo=UTC)
OLD_DATE = date(2026, 8, 25)
NEW_DATE = date(2026, 9, 1)


class FakeAdapter(SourceAdapter):
    """Liefert vorgegebene Posts wie der echte Adapter: ohne gesehene, nur > since_id.

    `deleted` (Post-Keys) fehlen auf den Seiten und beim Einzelabruf, `edited` (Post-Key ->
    neuer Post) ersetzt einen Post, `hidden` (Post-Keys) steht nicht auf den abgerufenen Seiten,
    ist aber einzeln abrufbar, `lookup_fails` (Post-Keys) ergibt beim Einzelabruf `FetchError`.
    """

    type_name = "telegram_public"
    posts: ClassVar[dict[str, list[Post]]] = {}
    failing: ClassVar[set[str]] = set()
    calls: ClassVar[list[tuple[str, int | None]]] = []
    deleted: ClassVar[set[str]] = set()
    edited: ClassVar[dict[str, Post]] = {}
    hidden: ClassVar[set[str]] = set()
    lookup_fails: ClassVar[set[str]] = set()
    lookups: ClassVar[list[str]] = []

    def _current(self) -> list[Post]:
        return [
            self.edited.get(p.key, p)
            for p in self.posts.get(self.source.id, [])
            if p.key not in self.deleted
        ]

    def fetch(self, seen=None, since_id=None):
        FakeAdapter.calls.append((self.source.id, since_id))
        if self.source.id in self.failing:
            raise ParseError("keine Posts")
        current = self._current()
        self.observed = {p.post_id: p for p in current if p.key not in self.hidden}
        return [
            p
            for p in current
            if p.key not in (seen or set()) and (since_id is None or int(p.post_id) > since_id)
        ]

    def lookup(self, post_id):
        FakeAdapter.lookups.append(post_id)
        key = f"{self.type_name}:{self.source.id}:{post_id}"
        if key in self.lookup_fails:
            raise FetchError("unklar")
        return next((p for p in self._current() if p.post_id == post_id), None)


@pytest.fixture(autouse=True)
def reset_fake_adapter():
    FakeAdapter.posts, FakeAdapter.failing, FakeAdapter.calls = {}, set(), []
    FakeAdapter.deleted, FakeAdapter.edited, FakeAdapter.hidden = set(), {}, set()
    FakeAdapter.lookup_fails, FakeAdapter.lookups = set(), []


def answer_from_fixtures(post: Post) -> Extraction:
    fixture = FIXTURES / "posts" / f"{post.source_id}_{post.post_id}.json"
    return expected_extraction(load_fixture(fixture))


def make_llm(answer=answer_from_fixtures) -> FakeLLM:
    return FakeLLM(haiku=answer, sonnet=answer)


def do_run(
    tmp_path: Path,
    llm: FakeLLM | None = None,
    now: datetime = NOW,
    settings=SETTINGS,
    **kwargs,
):
    llm = llm or make_llm()
    report = run(
        settings,
        lambda: llm,
        state_dir=tmp_path / "state",
        feed_dir=tmp_path / "feed",
        now=now,
        adapters=FakeAdapter,
        **kwargs,
    )
    return report, llm


def feed(tmp_path: Path, name: str = config.FEED_CHECKED) -> Calendar:
    return Calendar.from_ical((tmp_path / "feed" / name).read_bytes())


def by_date(events: list[Event]) -> dict[date, Event]:
    return {e.start_date: e for e in events}


# --- Spurensuche: 83 -> 84 -> 85 -------------------------------------------------


@pytest.mark.parametrize("separate_runs", [False, True], ids=["ein_lauf", "drei_laeufe"])
def test_spurensuche_postponement_cancels_old_date(tmp_path, separate_runs):
    if separate_runs:
        for pid in (83, 84, 85):
            FakeAdapter.posts = {GP: [POSTS[p] for p in (83, 84, 85) if p <= pid]}
            report, _ = do_run(tmp_path, now=POSTS[pid].posted_at + timedelta(hours=1))
            assert report.ok
    else:
        FakeAdapter.posts = {GP: [POSTS[83], POSTS[84], POSTS[85]]}
        report, _ = do_run(tmp_path)
        assert report.ok
        assert report.sources[GP].processed == 3
        assert report.sources[GP].cancelled == 1

    events = by_date(store.load_events(tmp_path / "state"))
    assert set(events) == {OLD_DATE, NEW_DATE}
    old, new = events[OLD_DATE], events[NEW_DATE]
    assert old.cancelled is not None
    assert old.cancelled.kind == "verschoben"
    assert old.cancelled.permalink == SPURENSUCHE[84]["permalink"]  # 84 war zuerst
    assert new.cancelled is None
    assert new.status is Status.GEPRUEFT

    vevents = {str(v["UID"]): v for v in feed(tmp_path).walk("VEVENT")}
    cancelled = vevents[old.uid]
    assert cancelled["STATUS"] == "CANCELLED"
    assert str(cancelled["SUMMARY"]).startswith("[verschoben] ")
    assert int(cancelled["SEQUENCE"]) == 1
    assert SPURENSUCHE[84]["permalink"] in str(cancelled["DESCRIPTION"])
    assert "STATUS" not in vevents[new.uid]


def test_spurensuche_cancelled_event_leaves_feed_after_grace_period(tmp_path):
    FakeAdapter.posts = {GP: [POSTS[83], POSTS[84], POSTS[85]]}
    do_run(tmp_path)
    later = NOW + timedelta(days=config.CANCELLED_VISIBLE_DAYS, hours=1)
    report, _ = do_run(tmp_path, now=later)
    uids = [str(v["UID"]) for v in feed(tmp_path).walk("VEVENT")]
    events = by_date(store.load_events(tmp_path / "state"))
    assert uids == [events[NEW_DATE].uid]
    assert report.feed_cancelled == 0
    assert events[OLD_DATE].cancelled is not None  # bleibt im State bis zum Aufräumen


def test_spurensuche_postponement_without_old_date(tmp_path):
    """Liest das LLM das alte Datum nicht vom Bild ab, reicht der eindeutige Titel-Treffer."""

    def answer(post: Post) -> Extraction:
        result = answer_from_fixtures(post)
        if post.post_id == "84":
            (c,) = result.cancellations
            result.cancellations = [c.model_copy(update={"original_date": None})]
        return result

    FakeAdapter.posts = {GP: [POSTS[83], POSTS[84]]}
    do_run(tmp_path, make_llm(answer))
    (event,) = store.load_events(tmp_path / "state")
    assert event.cancelled is not None and event.cancelled.kind == "verschoben"


def test_spurensuche_85_alone_cancels_old_date(tmp_path):
    FakeAdapter.posts = {GP: [POSTS[83], POSTS[85]]}
    do_run(tmp_path)
    events = by_date(store.load_events(tmp_path / "state"))
    assert events[OLD_DATE].cancelled.permalink == SPURENSUCHE[85]["permalink"]
    assert events[NEW_DATE].cancelled is None


def test_cancellation_without_evidence_in_text_is_ignored(tmp_path):
    def answer(post: Post) -> Extraction:
        result = answer_from_fixtures(post)
        result.cancellations = [
            c.model_copy(update={"evidence": "fällt leider aus"}) for c in result.cancellations
        ]
        return result

    FakeAdapter.posts = {GP: [POSTS[83], POSTS[84]]}
    do_run(tmp_path, make_llm(answer))
    (event,) = store.load_events(tmp_path / "state")
    assert event.cancelled is None


# --- Feed-Inhalt ------------------------------------------------------------


def test_sharepic_line_without_image_urls(tmp_path):
    FakeAdapter.posts = {GP: [POSTS[83]]}
    do_run(tmp_path)
    raw = (tmp_path / "feed" / config.FEED_CHECKED).read_bytes()
    (vevent,) = Calendar.from_ical(raw).walk("VEVENT")
    description = str(vevent["DESCRIPTION"])
    assert f"Sharepic im Originalpost: {SPURENSUCHE[83]['permalink']}" in description
    assert b"telesco.pe" not in raw and b"cdn" not in raw


def test_duplicates_across_sources_are_merged(tmp_path):
    twin = POSTS[83].model_copy(
        update={
            "source_id": "beispielkanal_politik",
            "post_id": "700",
            "permalink": "https://t.me/beispielkanal_politik/700",
            "image_urls": [],
        }
    )
    FakeAdapter.posts = {GP: [POSTS[83]], "beispielkanal_politik": [twin]}
    original = expected_extraction(SPURENSUCHE[83])
    report, _ = do_run(tmp_path, make_llm(lambda p: original))
    assert report.duplicates_merged == 1
    (event,) = store.load_events(tmp_path / "state")
    # Gleiche Extraktionszeit: Reihenfolge nach Post-Schlüssel (politik vor umwelt).
    assert event.permalinks == [twin.permalink, SPURENSUCHE[83]["permalink"]]
    (vevent,) = feed(tmp_path).walk("VEVENT")
    description = str(vevent["DESCRIPTION"])
    assert twin.permalink in description
    assert f"Sharepic im Originalpost: {twin.permalink}" not in description  # ohne Bild


# --- Ablauf, Fehler, Optionen -------------------------------------------------


def test_second_run_skips_seen_posts(tmp_path):
    FakeAdapter.posts = {GP: [POSTS[83]]}
    do_run(tmp_path)
    report, llm = do_run(tmp_path)
    assert llm.calls == []
    assert report.sources[GP].fetched == 0
    assert (GP, 83) in FakeAdapter.calls


def test_failing_source_does_not_stop_others_but_fails_run(tmp_path):
    FakeAdapter.posts = {GP: [POSTS[83]]}
    FakeAdapter.failing = {"beispielkanal_politik"}
    report, _ = do_run(tmp_path)
    assert not report.ok
    assert report.sources["beispielkanal_politik"].failed
    assert report.sources[GP].processed == 1
    assert len(feed(tmp_path).walk("VEVENT")) == 1  # trotzdem veröffentlicht


def test_llm_error_stops_source_before_failed_post(tmp_path):
    def answer(post: Post) -> Extraction:
        if post.post_id == "84":
            raise LLMError("kaputt")
        return answer_from_fixtures(post)

    FakeAdapter.posts = {GP: [POSTS[83], POSTS[84], POSTS[85]]}
    report, _ = do_run(tmp_path, make_llm(answer))
    assert not report.ok
    assert report.sources[GP].processed == 1
    seen = store.load_seen(tmp_path / "state")
    assert seen.since_id(f"telegram_public:{GP}") == "83"  # 84 und 85 kommen im nächsten Lauf

    report, _ = do_run(tmp_path)
    assert report.ok and report.sources[GP].processed == 2


# Fehlergrenze und früher Abbruch: mit Posts von beispielkanal_politik (aktuelle sources.yaml).
LLG = "beispielkanal_politik"
LLG_KEY = f"telegram_public:{LLG}"
LLG_POSTS = {
    pid: to_post(load_fixture(FIXTURES / "posts" / f"{LLG}_{pid}.json")) for pid in (677, 680, 682)
}
LLG_NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def failing_on(post_id: str):
    def answer(post: Post) -> Extraction:
        if post.post_id == post_id:
            raise LLMError("kaputt")
        return answer_from_fixtures(post)

    return answer


def test_post_failing_longer_than_window_is_skipped(tmp_path):
    FakeAdapter.posts = {LLG: list(LLG_POSTS.values())}
    window = timedelta(hours=config.LLM_POST_FAILURE_WINDOW_H)
    first = LLG_NOW
    # Innerhalb des Fensters: jeder Lauf bricht vor 680 ab, der Zeitstempel bleibt der erste.
    for offset in (timedelta(0), timedelta(hours=1), window):
        report, _ = do_run(tmp_path, make_llm(failing_on("680")), now=first + offset)
        assert not report.ok and report.sources[LLG].skipped == []
        seen = store.load_seen(tmp_path / "state")
        assert seen.sources[LLG_KEY].failures == {"680": first}
        assert seen.since_id(LLG_KEY) == "677"  # Quelle bleibt vor 680 stehen

    later = first + window + timedelta(minutes=1)
    report, llm = do_run(tmp_path, make_llm(failing_on("680")), now=later)
    assert not report.ok  # der Lauf mit dem letzten Fehlversuch fällt auf
    assert report.sources[LLG].skipped == ["680"]
    assert [p.post_id for _, p in llm.calls] == ["680", "682"]  # 682 läuft weiter
    seen = store.load_seen(tmp_path / "state")
    assert seen.sources[LLG_KEY].failures == {}
    assert seen.since_id(LLG_KEY) == "682"
    assert seen.is_seen(LLG_KEY, "680")

    lines = [line for line in report.lines() if "übersprungen" in line]
    assert lines == [f"{LLG}: Post 680 übersprungen, erster Fehlschlag vor mehr als 24 h"]
    assert LLG_POSTS[680].text[:20] not in "\n".join(report.lines())

    report, llm = do_run(tmp_path, make_llm(failing_on("680")), now=later)
    assert report.ok and report.idle and llm.calls == []


def test_failure_timestamp_resets_after_success(tmp_path):
    FakeAdapter.posts = {LLG: [LLG_POSTS[677]]}
    do_run(tmp_path, make_llm(failing_on("677")), now=LLG_NOW)
    seen = store.load_seen(tmp_path / "state")
    assert seen.sources[LLG_KEY].failures == {"677": LLG_NOW}
    report, _ = do_run(tmp_path, now=LLG_NOW + timedelta(hours=2))
    assert report.ok and report.sources[LLG].processed == 1
    seen = store.load_seen(tmp_path / "state")
    assert seen.sources[LLG_KEY].failures == {}


def test_old_failure_counter_is_migrated_and_gets_full_window(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    old = {"sources": {LLG_KEY: {"max_post_id": "677", "processed": {}, "failures": {"680": 2}}}}
    (state / "seen.json").write_text(json.dumps(old), encoding="utf-8")
    FakeAdapter.posts = {LLG: [LLG_POSTS[680], LLG_POSTS[682]]}

    report, _ = do_run(tmp_path, make_llm(failing_on("680")), now=LLG_NOW)
    assert report.sources[LLG].skipped == []  # der alte Zähler 2 zählt nicht mehr
    seen = store.load_seen(tmp_path / "state")
    assert seen.sources[LLG_KEY].failures == {"680": LLG_NOW}

    later = LLG_NOW + timedelta(hours=config.LLM_POST_FAILURE_WINDOW_H, minutes=1)
    report, _ = do_run(tmp_path, make_llm(failing_on("680")), now=later)
    assert report.sources[LLG].skipped == ["680"]


# --- Früher Abbruch ohne neue Posts -------------------------------------------


def snapshot(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(directory.iterdir())}


def no_llm():
    pytest.fail("ohne neue Posts darf kein LLM erzeugt werden")


def test_no_new_posts_ends_run_without_llm_and_without_writing(tmp_path):
    FakeAdapter.posts = {LLG: [LLG_POSTS[677]]}
    do_run(tmp_path, now=LLG_NOW)
    state_before = snapshot(tmp_path / "state")
    assert snapshot(tmp_path / "feed")  # der erste Lauf hat geschrieben
    FakeAdapter.calls = []

    report = run(
        SETTINGS,
        no_llm,
        state_dir=tmp_path / "state",
        feed_dir=tmp_path / "out",  # wie in der Action: FEED_DIR ist zu Beginn leer
        now=LLG_NOW + timedelta(hours=1),
        adapters=FakeAdapter,
    )
    assert report.ok and report.idle
    assert snapshot(tmp_path / "state") == state_before
    assert not (tmp_path / "out").exists()
    assert report.lines()[-1] == "keine neuen Posts"
    assert {source_id for source_id, _ in FakeAdapter.calls} == {s.id for s in SETTINGS.sources}


def test_no_new_posts_rebuilds_feeds_once_a_day(tmp_path):
    FakeAdapter.posts = {LLG: [LLG_POSTS[680]]}
    do_run(tmp_path, now=LLG_NOW)
    next_morning = datetime(2026, 11, 29, 6, 17, tzinfo=UTC)  # 07:17 in Berlin

    kwargs = dict(state_dir=tmp_path / "state", feed_dir=tmp_path / "out", adapters=FakeAdapter)
    report = run(SETTINGS, no_llm, now=next_morning, **kwargs)
    assert report.ok and not report.idle and report.daily_rebuild
    assert (tmp_path / "out" / config.FEED_CHECKED).exists()
    assert (tmp_path / "out" / "index.html").exists()
    assert "keine neuen Posts; Feeds werden neu erzeugt" in report.lines()
    assert store.load_seen(tmp_path / "state").feeds_built_on == date(2026, 11, 29)

    # Am selben Tag (Berlin) nicht noch einmal.
    report = run(SETTINGS, no_llm, now=next_morning + timedelta(hours=14), **kwargs)
    assert report.idle


def test_first_run_without_posts_writes_feeds(tmp_path):
    report, llm = do_run(tmp_path, now=LLG_NOW)
    assert report.ok and report.daily_rebuild and llm.calls == []
    assert (tmp_path / "feed" / config.FEED_CHECKED).exists()
    assert (tmp_path / "feed" / f"kanal-{LLG}.ics").exists()


def test_failing_source_without_new_posts_is_idle_but_fails_run(tmp_path):
    FakeAdapter.posts = {LLG: [LLG_POSTS[677]]}
    do_run(tmp_path, now=LLG_NOW)
    FakeAdapter.failing = {"beispielkanal_klima"}
    report, llm = do_run(tmp_path, now=LLG_NOW + timedelta(hours=1))
    assert report.idle and not report.ok and llm.calls == []


def test_pending_failed_post_counts_as_new(tmp_path):
    """Ein Post, dessen Extraktion scheiterte, wird erneut geliefert: kein früher Abbruch."""
    FakeAdapter.posts = {LLG: [LLG_POSTS[677]]}
    do_run(tmp_path, make_llm(failing_on("677")), now=LLG_NOW)
    report, llm = do_run(tmp_path, now=LLG_NOW + timedelta(hours=1))
    assert not report.idle and report.sources[LLG].processed == 1
    assert [p.post_id for _, p in llm.calls] == ["677"]


# --- Kanal- und Kategorie-Feeds im Lauf ---------------------------------------


def test_run_writes_channel_category_feeds_and_index(tmp_path):
    FakeAdapter.posts = {LLG: [LLG_POSTS[682]]}
    do_run(tmp_path, now=LLG_NOW)
    names = {p.name for p in (tmp_path / "feed").iterdir()}
    assert names == {f"kanal-{s.id}.ics" for s in SETTINGS.sources} | {
        config.FEED_CHECKED,
        config.FEED_UNCERTAIN,
        "kategorie-politik.ics",
        "kategorie-klima-umwelt.ics",
        "kategorie-soziales.ics",
        "kategorie-kultur.ics",
        "index.html",
        "termine.json",
        "termine.xml",
    }
    (event,) = store.load_events(tmp_path / "state")
    channel = feed(tmp_path, f"kanal-{LLG}.ics")
    assert str(channel["X-WR-CALNAME"]) == "Lahntal Leben Gießen"
    (vevent,) = channel.walk("VEVENT")
    assert str(vevent["UID"]) == event.uid
    assert [str(c) for c in vevent["CATEGORIES"].cats] == ["Lahntal Leben Gießen", "Politik"]
    assert feed(tmp_path, "kanal-beispielkanal_klima.ics").walk("VEVENT") == []
    assert len(feed(tmp_path, "kategorie-politik.ics").walk("VEVENT")) == 1
    assert feed(tmp_path, "kategorie-kultur.ics").walk("VEVENT") == []


def test_limit_processes_oldest_posts_first(tmp_path):
    FakeAdapter.posts = {GP: [POSTS[83], POSTS[84], POSTS[85]]}
    report, llm = do_run(tmp_path, limit=1)
    assert report.sources[GP].fetched == 1
    assert [p.post_id for _, p in llm.calls] == ["83"]


def test_dry_run_calls_no_llm_and_writes_nothing(tmp_path):
    FakeAdapter.posts = {GP: [POSTS[83], POSTS[84]]}
    report = run(
        SETTINGS,
        lambda: pytest.fail("LLM darf im Testlauf nicht erzeugt werden"),
        dry_run=True,
        state_dir=tmp_path / "state",
        feed_dir=tmp_path / "feed",
        now=NOW,
        adapters=FakeAdapter,
    )
    assert report.ok
    assert report.sources[GP].fetched == 2
    assert report.sources[GP].processed == 0
    assert not (tmp_path / "state").exists()
    assert not (tmp_path / "feed").exists()


def test_report_lines_contain_only_numbers(tmp_path):
    FakeAdapter.posts = {GP: [POSTS[83], POSTS[84], POSTS[85]]}
    report, _ = do_run(tmp_path)
    text = "\n".join(report.lines())
    for fx in SPURENSUCHE.values():
        for line in fx["text"].splitlines():
            if len(line.strip()) > 10:
                assert line.strip() not in text
    assert "Spurensuche" not in text and "t.me" not in text


def test_state_is_scrubbed_json(tmp_path):
    FakeAdapter.posts = {GP: [POSTS[83], POSTS[84], POSTS[85]]}
    do_run(tmp_path)
    data = json.loads((tmp_path / "state" / "events.json").read_text(encoding="utf-8"))
    assert all("image_urls" not in e for e in data["events"])
    assert "telesco.pe" not in json.dumps(data)


# --- Kommandozeile ------------------------------------------------------------


def test_cli_exit_code_and_output(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(config, "FEED_DIR", tmp_path / "feed")
    monkeypatch.setattr(config, "load_sources", lambda: SETTINGS)
    monkeypatch.setattr(cli, "adapter_for", FakeAdapter)
    monkeypatch.setattr(cli, "run", _run_with_fake_adapter)
    FakeAdapter.posts = {GP: [POSTS[83]]}

    assert cli.main(["run", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "kein LLM-Aufruf" in out and f"{GP}: 1 neue Posts" in out

    FakeAdapter.failing = {GP}
    assert cli.main(["run", "--dry-run", "--limit", "3"]) == 1
    assert "fehlgeschlagen" in capsys.readouterr().out

    with pytest.raises(SystemExit):
        cli.main(["run", "--limit", "0"])


_real_run = run


def _run_with_fake_adapter(*args, **kwargs):
    return _real_run(*args, adapters=FakeAdapter, now=NOW, **kwargs)


# --- Löschungen und Bearbeitungen ---------------------------------------------

PLENUM = LLG_POSTS[682]  # Termin am 02.12., also nach LLG_NOW künftig


def all_feed_uids(tmp_path: Path, folder: str = "feed") -> set[str]:
    uids = set()
    for path in (tmp_path / folder).glob("*.ics"):
        cal = Calendar.from_ical(path.read_bytes())
        uids |= {str(v["UID"]) for v in cal.walk("VEVENT")}
    return uids


def test_deleted_source_post_leaves_all_feeds_without_llm(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=LLG_NOW)
    (event,) = store.load_events(tmp_path / "state")
    assert event.uid in all_feed_uids(tmp_path)

    FakeAdapter.deleted = {PLENUM.key}
    kwargs = dict(state_dir=tmp_path / "state", feed_dir=tmp_path / "feed", adapters=FakeAdapter)
    report = run(SETTINGS, no_llm, now=LLG_NOW + timedelta(hours=1), **kwargs)
    assert not report.idle and report.ok
    assert FakeAdapter.lookups == ["682"]  # nicht auf den Seiten: einzeln nachgesehen
    assert report.sources[LLG].deleted == 1
    (event,) = store.load_events(tmp_path / "state")
    assert event.status is Status.GESPERRT
    assert "quelle_geloescht" in event.reasons
    assert event.uid not in all_feed_uids(tmp_path)  # auch nicht im Unsicher-Feed
    (alert,) = report.alerts
    assert alert.uid == event.uid and alert.reasons == ("quelle_geloescht",)

    # Kein zweites Mal melden, nicht erneut nachsehen.
    FakeAdapter.lookups = []
    report = run(SETTINGS, no_llm, now=LLG_NOW + timedelta(hours=2), **kwargs)
    assert report.idle and report.alerts == [] and FakeAdapter.lookups == []


def test_existing_post_on_page_needs_no_lookup(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=LLG_NOW)
    report, llm = do_run(tmp_path, now=LLG_NOW + timedelta(hours=1))
    assert report.idle and llm.calls == []
    assert report.sources[LLG].checked == 1 and FakeAdapter.lookups == []


def test_post_not_on_pages_is_looked_up_individually(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=LLG_NOW)
    FakeAdapter.hidden = {PLENUM.key}
    report, _ = do_run(tmp_path, now=LLG_NOW + timedelta(hours=1))
    assert report.idle and FakeAdapter.lookups == ["682"]
    assert report.sources[LLG].checked == 1 and report.sources[LLG].deleted == 0


def test_unclear_lookup_keeps_event(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=LLG_NOW)
    (event,) = store.load_events(tmp_path / "state")
    FakeAdapter.hidden = FakeAdapter.lookup_fails = {PLENUM.key}
    report, _ = do_run(tmp_path, now=LLG_NOW + timedelta(hours=1))
    assert report.idle and report.sources[LLG].check_errors == 1
    assert event.uid in all_feed_uids(tmp_path)


def test_edited_post_is_extracted_again(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=LLG_NOW)
    (before,) = store.load_events(tmp_path / "state")
    assert before.post_hash == PLENUM.text_hash

    new_text = PLENUM.text.replace("17:30", "18:30") + "\nNEU: eine Stunde später!"
    FakeAdapter.edited = {PLENUM.key: PLENUM.model_copy(update={"text": new_text})}

    def answer(post: Post) -> Extraction:
        result = answer_from_fixtures(post)
        if "NEU:" in post.text:
            result.events = [
                e.model_copy(update={"start_time": time(18, 30)}) for e in result.events
            ]
        return result

    report, llm = do_run(tmp_path, make_llm(answer), now=LLG_NOW + timedelta(hours=1))
    assert [p.post_id for _, p in llm.calls] == ["682"]
    assert report.sources[LLG].edited == 1 and report.sources[LLG].fetched == 0
    (after,) = store.load_events(tmp_path / "state")
    assert after.uid == before.uid  # Abos sehen eine Änderung, kein neues Event
    assert after.start_time == time(18, 30)
    assert after.post_hash != before.post_hash

    report, llm = do_run(tmp_path, make_llm(answer), now=LLG_NOW + timedelta(hours=2))
    assert report.idle and llm.calls == []


def test_old_events_without_hash_get_it_filled_instead_of_reextraction(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=LLG_NOW)
    path = tmp_path / "state" / "events.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data["events"]:
        item.pop("post_hash")
    path.write_text(json.dumps(data), encoding="utf-8")
    FakeAdapter.posts = {LLG: [PLENUM], GP: [POSTS[83]]}  # neuer Post: Lauf schreibt
    report, llm = do_run(tmp_path, now=LLG_NOW + timedelta(hours=1))
    assert report.sources[LLG].edited == 0
    assert [p.post_id for _, p in llm.calls] == ["83"]
    events = {e.post_key: e for e in store.load_events(tmp_path / "state")}
    assert events[PLENUM.key].post_hash == PLENUM.text_hash


# --- Karenzzeit und Notbremse --------------------------------------------------


def settings_with(**changes):
    settings = SETTINGS.model_copy(deep=True)
    source = settings.source(LLG)
    for name, value in changes.items():
        setattr(source, name, value)
    return settings


def test_delay_min_holds_event_back_until_post_is_old_enough(tmp_path):
    settings = settings_with(delay_min=120)
    FakeAdapter.posts = {LLG: [PLENUM]}
    report, _ = do_run(tmp_path, now=PLENUM.posted_at + timedelta(hours=1), settings=settings)
    (event,) = store.load_events(tmp_path / "state")
    assert event.uid not in all_feed_uids(tmp_path)
    assert report.feed[Status.GEPRUEFT.value] == 0

    # Ohne neue Posts: Die Feeds ändern sich, sobald die Karenzzeit vorbei ist.
    kwargs = dict(state_dir=tmp_path / "state", feed_dir=tmp_path / "out", adapters=FakeAdapter)
    report = run(settings, no_llm, now=PLENUM.posted_at + timedelta(minutes=121), **kwargs)
    assert not report.idle and report.daily_rebuild
    assert event.uid in all_feed_uids(tmp_path, "out")


def test_delay_min_and_deletion_within_grace_period(tmp_path):
    settings = settings_with(delay_min=120)
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=PLENUM.posted_at + timedelta(minutes=10), settings=settings)
    FakeAdapter.deleted = {PLENUM.key}
    report, _ = do_run(tmp_path, now=PLENUM.posted_at + timedelta(hours=3), settings=settings)
    assert all_feed_uids(tmp_path) == set()
    assert len(report.alerts) == 1


def test_paused_source_is_not_fetched_and_its_events_vanish(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=LLG_NOW)
    (event,) = store.load_events(tmp_path / "state")
    FakeAdapter.calls = []
    settings = settings_with(paused=True)
    report, _ = do_run(tmp_path, now=LLG_NOW + timedelta(hours=1), settings=settings)
    assert LLG not in {source_id for source_id, _ in FakeAdapter.calls}
    assert report.sources[LLG].paused and f"{LLG}: pausiert" in report.lines()
    assert not report.idle  # die Feeds ändern sich
    assert event.uid not in all_feed_uids(tmp_path)
    assert store.load_events(tmp_path / "state")[0].status is Status.GEPRUEFT  # umkehrbar


# --- Inhaltsprüfung und Meldungen ----------------------------------------------


def problematic(post: Post) -> Extraction:
    result = answer_from_fixtures(post)
    result.problematic = True
    result.problem_reason = "Ruft zu Gewalt gegen eine Person auf."
    return result


def test_problematic_post_is_blocked_everywhere_and_reported(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    report, llm = do_run(tmp_path, make_llm(problematic), now=LLG_NOW)
    assert llm.models_called == [config.LLM_MODEL_DEFAULT]
    (event,) = store.load_events(tmp_path / "state")
    assert event.status is Status.GESPERRT
    assert "inhalt_problematisch" in event.reasons
    assert event.problem == "Ruft zu Gewalt gegen eine Person auf."
    assert all_feed_uids(tmp_path) == set()
    assert report.feed[Status.UNSICHER.value] == 0
    assert report.sources[LLG].events == {"gesperrt": 1}
    (alert,) = report.alerts
    assert alert.reasons == ("inhalt_problematisch",)

    summary, issue = tmp_path / "summary.md", tmp_path / "issue.md"
    lines = cli.report_alerts(
        report.alerts, SETTINGS, summary_path=str(summary), alert_path=str(issue)
    )
    assert lines == ["::warning title=gi-kalender::1 Events gesperrt oder gelöscht"]
    public = summary.read_text(encoding="utf-8")
    assert event.uid in public and "inhalt_problematisch" in public and "2026-12-02 17:30" in public
    assert event.title not in public  # Job-Summary ist öffentlich lesbar
    private = issue.read_text(encoding="utf-8")
    assert event.title in private and "Lahntal Leben Gießen" in private
    assert "Ruft zu Gewalt" in private and PLENUM.permalink in private
    for line in PLENUM.text.splitlines():
        if len(line.strip()) > 20:
            assert line.strip() not in private  # kein Posttext
    assert cli.report_alerts([], SETTINGS, summary_path=str(summary)) == []


# --- sperren ------------------------------------------------------------------


def test_block_entry_by_uid_rebuilds_feeds_immediately(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=LLG_NOW)
    (event,) = store.load_events(tmp_path / "state")
    report = cli.block_entry(
        event.uid,
        SETTINGS,
        state_dir=tmp_path / "state",
        feed_dir=tmp_path / "out",
        now=LLG_NOW + timedelta(minutes=5),
    )
    assert report.blocked_entry == event.uid
    assert store.load_optout(tmp_path / "state").blocked_event_uids == [event.uid]
    (stored,) = store.load_events(tmp_path / "state")
    assert stored.status is Status.GESPERRT and "opt_out" in stored.reasons
    assert (tmp_path / "out" / config.FEED_CHECKED).exists()
    assert all_feed_uids(tmp_path, "out") == set()
    assert [a.uid for a in report.alerts] == [event.uid]


def test_block_entry_by_source_and_invalid_value(tmp_path):
    FakeAdapter.posts = {LLG: [PLENUM]}
    do_run(tmp_path, now=LLG_NOW)
    kwargs = dict(state_dir=tmp_path / "state", feed_dir=tmp_path / "out", now=LLG_NOW)
    report = cli.block_entry(LLG, SETTINGS, **kwargs)
    assert report.blocked_entry == f"telegram_public:{LLG}"
    assert store.load_optout(tmp_path / "state").blocked_senders == [f"telegram_public:{LLG}"]
    assert all_feed_uids(tmp_path, "out") == set()
    assert len(report.alerts) == 1
    with pytest.raises(ValueError):
        cli.block_entry("irgendwas", SETTINGS, **kwargs)
    # Ein zweiter Eintrag erhält den ersten.
    cli.block_entry("x1@gi-kalender", SETTINGS, **kwargs)
    optout = store.load_optout(tmp_path / "state")
    assert optout.blocked_senders == [f"telegram_public:{LLG}"]
    assert optout.blocked_event_uids == ["x1@gi-kalender"]


def test_cli_sperren(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(config, "FEED_DIR", tmp_path / "feed")
    monkeypatch.setattr(config, "load_sources", lambda: SETTINGS)
    monkeypatch.delenv(config.STEP_SUMMARY_ENV, raising=False)
    assert cli.main(["sperren", "beispielkanal_klima"]) == 0
    assert "Gesperrt: telegram_public:beispielkanal_klima" in capsys.readouterr().out
    assert (tmp_path / "feed" / config.FEED_CHECKED).exists()
    assert cli.main(["sperren", "kein-kanal"]) == 2


# --- Dedupe v2 im Lauf -----------------------------------------------------------


def invented_post(source: str, post_id: int, text: str) -> Post:
    return Post(
        source_id=source,
        source_type="telegram_public",
        post_id=str(post_id),
        permalink=f"https://t.me/{source}/{post_id}",
        posted_at=datetime(2026, 11, 28, 9, 0, tzinfo=UTC),
        text=text,
    )


FORRO_TEXT = "Am Freitag, 4.12. um 18 Uhr in der Küche: {}. Kommt vorbei!"
FORRO = {
    ("beispielkanal_kueche", "Forró Tanzabend"): invented_post(
        "beispielkanal_kueche", 2001, FORRO_TEXT.format("Forró Tanzabend")
    ),
    ("beispielkanal_politik", "Forró Workshop"): invented_post(
        "beispielkanal_politik", 2002, FORRO_TEXT.format("Forró Workshop")
    ),
}


def forro_answer(post: Post) -> Extraction:
    title = next(t for (s, t), p in FORRO.items() if p.key == post.key)
    return Extraction(
        events=[
            ExtractedEvent(
                title=title,
                start_date=date(2026, 12, 4),
                start_time=time(18, 0),
                location="Küche",
                evidence="4.12. um 18 Uhr",
                confidence=0.95,
            )
        ]
    )


def test_borderline_duplicate_asks_llm_once_across_runs(tmp_path):
    posts = list(FORRO.values())
    FakeAdapter.posts = {"beispielkanal_kueche": [posts[0]], LLG: [posts[1]]}
    llm = FakeLLM(haiku=forro_answer, sonnet=forro_answer, same=lambda a, b: False)
    report, _ = do_run(tmp_path, llm, now=LLG_NOW)
    assert llm.same_calls == [("Forró Workshop", "Forró Tanzabend")] or llm.same_calls == [
        ("Forró Tanzabend", "Forró Workshop")
    ]
    assert report.duplicates_merged == 0 and report.same_event_asked == 1
    assert "Duplikate zusammengeführt: 0 (Grenzfälle per LLM entschieden: 1" in "\n".join(
        report.lines()
    )
    assert len(store.load_seen(tmp_path / "state").same_event) == 1

    # Nächster Lauf mit einem neuen Post: das LLM wird zum Grenzfall nicht erneut gefragt.
    FakeAdapter.posts[GP] = [POSTS[83]]

    def answer(post: Post) -> Extraction:
        return forro_answer(post) if post.source_id != GP else answer_from_fixtures(post)

    llm2 = FakeLLM(haiku=answer, sonnet=answer, same=lambda a, b: pytest.fail("erneut"))
    report, _ = do_run(tmp_path, llm2, now=LLG_NOW + timedelta(hours=1))
    assert report.same_event_asked == 0
    titles = sorted(e.title for e in store.load_events(tmp_path / "state"))
    assert titles == ["Forró Tanzabend", "Forró Workshop"]  # Spurensuche (August) ist aufgeräumt


def test_borderline_duplicate_yes_is_merged_across_sources(tmp_path):
    posts = list(FORRO.values())
    FakeAdapter.posts = {"beispielkanal_kueche": [posts[0]], LLG: [posts[1]]}
    llm = FakeLLM(haiku=forro_answer, sonnet=forro_answer, same=lambda a, b: True)
    report, _ = do_run(tmp_path, llm, now=LLG_NOW)
    assert report.duplicates_merged == 1
    (event,) = store.load_events(tmp_path / "state")
    assert set(event.source_ids) == {"beispielkanal_kueche", LLG}
    assert "Duplikate zusammengeführt: 1" in "\n".join(report.lines())
