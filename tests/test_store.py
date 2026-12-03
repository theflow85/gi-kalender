# SPDX-License-Identifier: AGPL-3.0-or-later
# Alle Beispieltexte sind erfunden.

import json
from datetime import date, datetime, time

import pytest

from gi_kalender import config, store
from gi_kalender.config import TIMEZONE
from gi_kalender.models import Event, ExtractedEvent, Post, Status

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=TIMEZONE)
SRC = "telegram_public:beispielkanal"


def make_event(title="Offenes Treffen", start=date(2026, 12, 1), end=None, post_id="42", **kw):
    post = Post(
        source_id="beispielkanal",
        source_type="telegram_public",
        post_id=post_id,
        permalink=f"https://t.me/beispielkanal/{post_id}",
        posted_at=NOW,
        text="erfundener, gescrubbter Text",
    )
    extracted = ExtractedEvent(
        title=title,
        start_date=start,
        start_time=time(19, 0),
        end_date=end,
        evidence="Dienstag, 1.12. um 19 Uhr",
        confidence=0.9,
    )
    event = Event.from_extracted(extracted, post, model="test-model")
    event.extracted_at = datetime(2026, 11, 29, 8, 0, tzinfo=TIMEZONE)
    return event.model_copy(update=kw)


def test_state_dir_default_from_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    seen = store.Seen()
    seen.mark(SRC, "1", NOW)
    store.save_seen(seen)
    assert (tmp_path / "seen.json").exists()
    assert store.load_seen().is_seen(SRC, "1")


def test_missing_files_give_empty_state(tmp_path):
    assert store.load_seen(tmp_path).sources == {}
    assert store.load_events(tmp_path) == []
    assert list(tmp_path.iterdir()) == []  # Laden schreibt nichts


def test_seen_roundtrip_and_max_id(tmp_path):
    seen = store.Seen()
    for pid in ["9", "100", "42"]:
        seen.mark(SRC, pid, NOW)
    assert seen.since_id(SRC) == "100"  # numerisch, nicht lexikografisch
    assert seen.since_id("telegram_public:andere") is None
    store.save_seen(seen, tmp_path)
    loaded = store.load_seen(tmp_path)
    assert loaded == seen
    assert loaded.is_seen(SRC, "42")
    assert not loaded.is_seen(SRC, "43")


def test_events_roundtrip(tmp_path):
    events = [make_event(), make_event("Zweiter Termin", status=Status.GESPERRT, post_id="43")]
    store.save_events(events, tmp_path)
    loaded = store.load_events(tmp_path)
    assert sorted(loaded, key=lambda e: e.uid) == sorted(events, key=lambda e: e.uid)
    assert {e.status for e in loaded} == {Status.UNSICHER, Status.GESPERRT}
    assert all(e.permalink.startswith("https://t.me/") for e in loaded)
    assert all(e.extracted_at.year == 2026 for e in loaded)


def test_save_is_idempotent_and_order_stable(tmp_path):
    a, b, c = (
        make_event("A", date(2026, 12, 5)),
        make_event("B"),
        make_event("C", date(2026, 12, 3)),
    )
    seen = store.Seen()
    for pid in ["3", "1", "2"]:
        seen.mark(SRC, pid, NOW)
    store.save_events([a, b, c], tmp_path)
    store.save_seen(seen, tmp_path)
    first = {n: (tmp_path / n).read_bytes() for n in ("events.json", "seen.json")}
    mtimes = {n: (tmp_path / n).stat().st_mtime_ns for n in first}

    store.save_events([c, a, b], tmp_path)  # andere Reihenfolge
    store.save_events(store.load_events(tmp_path), tmp_path)
    store.save_seen(store.load_seen(tmp_path), tmp_path)

    for name, content in first.items():
        assert (tmp_path / name).read_bytes() == content
        assert (tmp_path / name).stat().st_mtime_ns == mtimes[name]
    starts = [e["start_date"] for e in json.loads(first["events.json"])["events"]]
    assert starts == sorted(starts)


def test_atomic_write_leaves_no_tmp_and_keeps_old_on_error(tmp_path, monkeypatch):
    store.save_events([make_event()], tmp_path)
    before = (tmp_path / "events.json").read_bytes()
    assert [p.name for p in tmp_path.iterdir()] == ["events.json"]

    def boom(*_a, **_k):
        raise OSError("disk voll")

    monkeypatch.setattr(store.os, "replace", boom)
    with pytest.raises(OSError):
        store.save_events([make_event(), make_event("Neu", post_id="50")], tmp_path)
    assert (tmp_path / "events.json").read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["events.json"]


def test_prune_events_by_end_date():
    old = make_event("Alt", date(2026, 10, 1))  # Ende 61 Tage her
    edge = make_event("Grenze", date(2026, 10, 31))  # genau 30 Tage her: bleibt
    over = make_event("Knapp drüber", date(2026, 10, 30))  # 31 Tage her: weg
    long_running = make_event("Camp", date(2026, 10, 1), end=date(2026, 11, 20))  # Ende zählt
    future = make_event("Zukunft", date(2027, 1, 1))
    kept = store.prune_events([old, edge, over, long_running, future], NOW)
    assert {e.title for e in kept} == {"Grenze", "Camp", "Zukunft"}


def test_prune_seen_keeps_max_id():
    seen = store.Seen()
    seen.mark(SRC, "10", datetime(2026, 9, 1, tzinfo=TIMEZONE))  # 90 Tage
    seen.mark(SRC, "20", datetime(2026, 10, 1, tzinfo=TIMEZONE))  # 60 Tage: bleibt
    seen.mark(SRC, "30", datetime(2026, 9, 30, tzinfo=TIMEZONE))  # 61 Tage: weg
    assert seen.prune(NOW) == 2
    assert list(seen.sources[SRC].processed) == ["20"]
    assert seen.since_id(SRC) == "30"  # bleibt trotz Aufräumen


def test_cleanup_roundtrip(tmp_path):
    seen = store.Seen()
    seen.mark(SRC, "1", datetime(2026, 8, 1, tzinfo=TIMEZONE))
    seen.mark(SRC, "2", NOW)
    store.save_seen(seen, tmp_path)
    store.save_events([make_event("Alt", date(2026, 9, 1)), make_event()], tmp_path)
    store.cleanup(tmp_path, NOW)
    assert [e.title for e in store.load_events(tmp_path)] == ["Offenes Treffen"]
    assert list(store.load_seen(tmp_path).sources[SRC].processed) == ["2"]


def test_optout_missing_file_gives_empty_lists(tmp_path):
    optout = store.load_optout(tmp_path)
    assert optout.blocked_senders == []
    assert optout.blocked_event_uids == []


def test_optout_loaded(tmp_path):
    (tmp_path / "optout.yaml").write_text(
        "blocked_senders:\n  - telegram_public:beispielkanal\n"
        "blocked_event_uids:\n  - abc@gi-kalender\n",
        encoding="utf-8",
    )
    optout = store.load_optout(tmp_path)
    assert optout.blocked_senders == ["telegram_public:beispielkanal"]
    assert optout.blocked_event_uids == ["abc@gi-kalender"]


@pytest.mark.parametrize(
    "content", ["", "# nur Kommentar\n", "blocked_senders:\nblocked_event_uids: []\n"]
)
def test_optout_empty_variants(tmp_path, content):
    (tmp_path / "optout.yaml").write_text(content, encoding="utf-8")
    optout = store.load_optout(tmp_path)
    assert optout.blocked_senders == [] and optout.blocked_event_uids == []


# --- Fehlschläge: Zeitstempel und Migration --------------------------------


def test_record_failure_keeps_first_timestamp(tmp_path):
    from datetime import UTC, timedelta

    seen = store.Seen()
    first = seen.record_failure(SRC, "84", NOW)
    assert first == NOW.astimezone(UTC)
    assert seen.record_failure(SRC, "84", NOW + timedelta(hours=5)) == first
    store.save_seen(seen, tmp_path)
    raw = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert raw["sources"][SRC]["failures"] == {"84": "2026-11-30T11:00:00Z"}
    assert store.load_seen(tmp_path).sources[SRC].failures == {"84": first}
    seen.mark(SRC, "84", NOW)
    assert seen.sources[SRC].failures == {}


def test_old_failure_counters_are_migrated_to_load_time(tmp_path):
    from datetime import UTC

    old = {"sources": {SRC: {"max_post_id": "83", "processed": {}, "failures": {"84": 2}}}}
    (tmp_path / "seen.json").write_text(json.dumps(old), encoding="utf-8")
    seen = store.load_seen(tmp_path, NOW)
    assert seen.sources[SRC].failures == {"84": NOW.astimezone(UTC)}
    assert seen.feeds_built_on is None
    store.save_seen(seen, tmp_path)
    assert store.load_seen(tmp_path).sources[SRC].failures == {"84": NOW.astimezone(UTC)}


def test_feeds_built_on_roundtrip(tmp_path):
    seen = store.Seen(feeds_built_on=date(2026, 12, 3))
    store.save_seen(seen, tmp_path)
    assert store.load_seen(tmp_path).feeds_built_on == date(2026, 12, 3)


def test_seen_keeps_same_event_decisions_and_feed_hash(tmp_path):
    seen = store.Seen(same_event={"b@x|a@x": False}, feeds_hash="abc")
    store.save_seen(seen, tmp_path)
    loaded = store.load_seen(tmp_path)
    assert loaded.same_event == {"b@x|a@x": False} and loaded.feeds_hash == "abc"


def test_save_optout_roundtrip_sorted_without_duplicates(tmp_path):
    from gi_kalender.models import OptOut

    store.save_optout(OptOut(blocked_senders=["b", "a", "b"], blocked_event_uids=["u"]), tmp_path)
    text = (tmp_path / "optout.yaml").read_text(encoding="utf-8")
    assert text.startswith("# Opt-out")
    loaded = store.load_optout(tmp_path)
    assert loaded.blocked_senders == ["a", "b"] and loaded.blocked_event_uids == ["u"]
