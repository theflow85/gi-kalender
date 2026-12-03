# SPDX-License-Identifier: AGPL-3.0-or-later
"""Feeds aus den Fixtures erzeugen, mit icalendar wieder einlesen, Opt-out prüfen.

Die Events entstehen wie in tests/test_extract.py über die echte Pipeline (Fake-LLM mit den
Soll-Werten der Fixtures). Beispiel-Feeds erzeugt `tests/make_example_feeds.py`.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from icalendar import Calendar

from gi_kalender import config, ics
from gi_kalender.config import OutputConfig, SourceConfig, SourcesFile
from gi_kalender.models import Event, OptOut, Status
from tests.test_extract import (
    FIXTURES,
    POST_FIXTURES,
    FakeLLM,
    expected_to_extracted,
    load_fixture,
    run,
    to_post,
)

CONTACT = "https://example.org/kontakt"
SETTINGS = SourcesFile(
    sources=[
        SourceConfig(
            id="beispielkanal_politik", type="telegram_public", username="beispielkanal_politik"
        )
    ],
    output=OutputConfig(contact=CONTACT),
)
BERLIN = ZoneInfo("Europe/Berlin")


def pipeline_events(opt: OptOut | None = None) -> list[Event]:
    events: list[Event] = []
    for path in [*POST_FIXTURES, FIXTURES / "erfunden" / "radikale_therapiegruppe.json"]:
        fx = load_fixture(path)
        answer = expected_to_extracted(fx)
        llm = FakeLLM(haiku=lambda p, a=answer: a, sonnet=lambda p, a=answer: a)
        events += run(to_post(fx), llm, optout=opt)
    return events


def parse(data: bytes) -> Calendar:
    return Calendar.from_ical(data)


def vevents(cal: Calendar) -> list:
    return cal.walk("VEVENT")


@pytest.fixture(scope="module")
def events() -> list[Event]:
    return pipeline_events()


@pytest.fixture(scope="module")
def feeds(events) -> dict[str, Calendar]:
    return {name: parse(raw) for name, raw in ics.build_feeds(events, OptOut(), SETTINGS).items()}


def test_events_are_split_into_the_two_feeds(events, feeds):
    checked = {e.uid for e in events if e.status is Status.GEPRUEFT}
    uncertain = {e.uid for e in events if e.status is Status.UNSICHER}
    assert checked and uncertain
    assert {str(v["UID"]) for v in vevents(feeds[config.FEED_CHECKED])} == checked
    assert {str(v["UID"]) for v in vevents(feeds[config.FEED_UNCERTAIN])} == uncertain


def test_calendar_properties(feeds):
    for name, title in (
        (config.FEED_CHECKED, config.FEED_NAME_CHECKED),
        (config.FEED_UNCERTAIN, config.FEED_NAME_UNCERTAIN),
    ):
        cal = feeds[name]
        assert str(cal["X-WR-CALNAME"]) == title
        assert cal["REFRESH-INTERVAL"].dt.total_seconds() == 6 * 3600
        assert str(cal["X-PUBLISHED-TTL"]) == "PT6H"
        assert CONTACT in str(cal["X-WR-CALDESC"])


def test_raw_output_has_refresh_interval_and_vtimezone(events):
    raw = ics.build_feeds(events, OptOut(), SETTINGS)[config.FEED_CHECKED].decode()
    assert "REFRESH-INTERVAL;VALUE=DURATION:PT6H" in raw
    assert "BEGIN:VTIMEZONE" in raw and "TZID:Europe/Berlin" in raw
    assert "DTSTART;TZID=Europe/Berlin:" in raw


def test_description_has_permalink_and_url(events, feeds):
    by_uid = {e.uid: e for e in events}
    for cal in feeds.values():
        for v in vevents(cal):
            event = by_uid[str(v["UID"])]
            assert event.permalink in str(v["DESCRIPTION"])
            assert str(v["URL"]) == event.permalink


def test_uncertain_description_starts_with_marker(feeds):
    for v in vevents(feeds[config.FEED_UNCERTAIN]):
        assert str(v["DESCRIPTION"]).startswith("[unsicher]")
    for v in vevents(feeds[config.FEED_CHECKED]):
        assert "[unsicher]" not in str(v["DESCRIPTION"])


def test_timed_events_use_berlin_time(events, feeds):
    by_uid = {e.uid: e for e in events}
    timed = 0
    for cal in feeds.values():
        for v in vevents(cal):
            event = by_uid[str(v["UID"])]
            if event.start_time is None:
                continue
            timed += 1
            start = v["DTSTART"].dt
            assert isinstance(start, datetime)
            assert start.tzinfo is not None and start.tzinfo.key == "Europe/Berlin"
            assert start.replace(tzinfo=None) == datetime.combine(
                event.start_date, event.start_time
            )
    assert timed


def test_all_day_event_is_date_with_exclusive_end():
    event = make_event(start_date=date(2026, 12, 5), start_time=None, end_date=date(2026, 12, 6))
    (v,) = vevents(parse(ics.build_feed([event], "x", CONTACT)))
    assert v["DTSTART"].dt == date(2026, 12, 5) and not isinstance(v["DTSTART"].dt, datetime)
    assert v["DTEND"].dt == date(2026, 12, 7)


def test_single_all_day_event_ends_next_day():
    event = make_event(start_date=date(2026, 12, 5), start_time=None)
    (v,) = vevents(parse(ics.build_feed([event], "x", CONTACT)))
    assert v["DTEND"].dt == date(2026, 12, 6)


def test_end_time_and_rrule_are_kept():
    event = make_event(end_time=time(21, 0), rrule="FREQ=WEEKLY;BYDAY=TH")
    (v,) = vevents(parse(ics.build_feed([event], "x", CONTACT)))
    assert v["DTEND"].dt == datetime(2026, 12, 3, 21, 0, tzinfo=BERLIN)
    assert v["RRULE"]["FREQ"] == ["WEEKLY"] and v["RRULE"]["BYDAY"] == ["TH"]


def test_broken_rrule_is_dropped_not_fatal():
    event = make_event(rrule="KEINE REGEL")
    (v,) = vevents(parse(ics.build_feed([event], "x", CONTACT)))
    assert "RRULE" not in v


def test_uids_are_stable_across_runs_and_output_is_deterministic(events):
    again = pipeline_events()
    assert [e.uid for e in again] == [e.uid for e in events]
    assert len({e.uid for e in events}) == len(events)
    assert ics.build_feeds(events, OptOut(), SETTINGS) == ics.build_feeds(again, OptOut(), SETTINGS)


def test_uid_survives_escalation_replacement():
    fx = load_fixture(FIXTURES / "erfunden" / "radikale_therapiegruppe.json")
    good = expected_to_extracted(fx, evidence="nächsten Donnerstag, 3.12., um 18:30 Uhr")
    unsure = [good[0].model_copy(update={"confidence": 0.5})]
    post = to_post(fx)
    (before,) = run(post, FakeLLM(haiku=lambda p: unsure, sonnet=lambda p: []))
    (after,) = run(post, FakeLLM(haiku=lambda p: unsure, sonnet=lambda p: good))
    assert after.status is Status.GEPRUEFT
    assert after.uid == before.uid


# --- Opt-out: landet in keinem Feed ------------------------------------------


def all_uids(feeds: dict[str, bytes]) -> set[str]:
    return {str(v["UID"]) for raw in feeds.values() for v in vevents(parse(raw))}


def test_opt_out_hashtag_post_is_in_no_feed():
    fx = load_fixture(FIXTURES / "erfunden" / "radikale_therapiegruppe.json")
    fx["text"] += " #nichtimkalender"
    answer = expected_to_extracted(fx)
    events = run(to_post(fx), FakeLLM(haiku=lambda p: answer))
    assert events == []
    assert all_uids(ics.build_feeds(events, OptOut(), SETTINGS)) == set()


def test_opt_out_blocked_sender_is_in_no_feed():
    optout = OptOut(blocked_senders=["telegram_public:beispielkanal"])
    events = pipeline_events(optout)
    uids = all_uids(ics.build_feeds(events, optout, SETTINGS))
    assert not any(e.source_id == "beispielkanal" for e in events)
    assert uids == {e.uid for e in events if e.status is not Status.GESPERRT}


def test_opt_out_blocked_event_uid_is_in_no_feed(events):
    checked = next(e for e in events if e.status is Status.GEPRUEFT)
    uncertain = next(e for e in events if e.status is Status.UNSICHER)
    optout = OptOut(blocked_event_uids=[checked.uid, uncertain.uid])
    uids = all_uids(ics.build_feeds(events, optout, SETTINGS))
    assert checked.uid not in uids and uncertain.uid not in uids
    assert len(uids) == len(events) - 2


def test_opt_out_added_after_extraction_still_removes_stored_event(events):
    # Event liegt ungesperrt in events.json; die UID kommt erst später auf die Sperrliste.
    target = next(e for e in events if e.status is Status.GEPRUEFT)
    assert target.uid in all_uids(ics.build_feeds(events, OptOut(), SETTINGS))
    optout = OptOut(blocked_event_uids=[target.uid])
    assert target.uid not in all_uids(ics.build_feeds(events, optout, SETTINGS))


def test_opt_out_blocked_sender_added_later_removes_stored_events():
    event = make_event(sender="Beispielverein")
    optout = OptOut(blocked_senders=["beispielverein"])
    assert all_uids(ics.build_feeds([event], optout, SETTINGS)) == set()


def test_gesperrt_status_is_in_no_feed():
    event = make_event(status=Status.GESPERRT)
    assert all_uids(ics.build_feeds([event], OptOut(), SETTINGS)) == set()


def test_optout_hashtag_inside_event_text_is_in_no_feed():
    event = make_event(description="Bitte nicht veröffentlichen #NichtImKalender")
    assert all_uids(ics.build_feeds([event], OptOut(), SETTINGS)) == set()


# --- Schreiben ---------------------------------------------------------------


def test_write_feeds_writes_all_files_atomically(events, tmp_path):
    paths = ics.write_feeds(events, OptOut(), SETTINGS, tmp_path)
    assert sorted(p.name for p in paths) == sorted(
        [
            config.FEED_CHECKED,
            config.FEED_UNCERTAIN,
            "kanal-beispielkanal_politik.ics",
            "index.html",
            "termine.json",
            "termine.xml",
        ]
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(p.name for p in paths)
    first = (tmp_path / config.FEED_CHECKED).read_bytes()
    ics.write_feeds(events, OptOut(), SETTINGS, tmp_path)
    assert (tmp_path / config.FEED_CHECKED).read_bytes() == first
    assert b"\r\n" in first


def make_event(**overrides) -> Event:
    from gi_kalender.models import ExtractedEvent
    from tests.test_validate import make_post

    data = {
        "title": "Offenes Treffen",
        "start_date": date(2026, 12, 3),
        "start_time": time(19, 0),
        "location": "Café Beispiel, Beispielstraße 1",
        "evidence": "am Donnerstag, 3.12. um 19 Uhr",
        "evidence_source": "text",
        "confidence": 0.95,
    }
    status = overrides.pop("status", Status.GEPRUEFT)
    sender = overrides.pop("sender", None)
    data.update(overrides)
    event = Event.from_extracted(ExtractedEvent(**data), make_post(), model="test")
    return event.model_copy(update={"status": status, "sender": sender})


# --- Kanal- und Kategorie-Feeds, CATEGORIES, index.html ----------------------
# Kanäle wie in der aktuellen sources.yaml; die Kategorien sind für den Test erfunden.

MULTI = SourcesFile(
    sources=[
        SourceConfig(
            id="beispielkanal_politik",
            type="telegram_public",
            username="beispielkanal_politik",
            name="Lahntal Leben Gießen",
            kategorie="Politik",
        ),
        SourceConfig(
            id="beispielkanal_klima",
            type="telegram_public",
            username="Beispielkanal_Klima",
            name="Beispielkanal_Klima",
            kategorie="Umwelt & Klima",
        ),
        SourceConfig(
            id="beispielkanal_technik",
            type="telegram_public",
            username="beispielkanal_technik",
            name="beispielkanal_technik",
            kategorie="Technik",
        ),
        SourceConfig(
            id="beispielkanal_kueche", type="telegram_public", username="beispielkanal_kueche"
        ),
    ],
    output=OutputConfig(contact=CONTACT, feed_url="https://example.org/feeds"),
)


def channel_event(source_id: str, post_id: str, **overrides) -> Event:
    from gi_kalender.models import ExtractedEvent, Post

    post = Post(
        source_id=source_id,
        source_type="telegram_public",
        post_id=post_id,
        permalink=f"https://t.me/{source_id}/{post_id}",
        posted_at=datetime(2026, 11, 28, 10, 0, tzinfo=BERLIN),
        text="Erfundener Beispieltext",
    )
    status = overrides.pop("status", Status.GEPRUEFT)
    data = {
        "title": "Offenes Treffen",
        "start_date": date(2026, 12, 10),
        "start_time": time(19, 0),
        "location": "Café Beispiel",
        "evidence": "am 10.12. um 19 Uhr",
        "confidence": 0.95,
    }
    data.update(overrides)
    event = Event.from_extracted(ExtractedEvent(**data), post, model="test")
    return event.model_copy(update={"status": status})


def uids_by_feed(events: list[Event], settings: SourcesFile = MULTI) -> dict[str, set[str]]:
    feeds = ics.build_feeds(events, OptOut(), settings, NOW_FEEDS)
    return {name: {str(v["UID"]) for v in vevents(parse(raw))} for name, raw in feeds.items()}


NOW_FEEDS = datetime(2026, 12, 1, 12, 0, tzinfo=BERLIN)


def test_feed_files_for_every_channel_and_category():
    assert list(uids_by_feed([])) == [
        config.FEED_CHECKED,
        config.FEED_UNCERTAIN,
        "kanal-beispielkanal_politik.ics",
        "kanal-beispielkanal_klima.ics",
        "kanal-beispielkanal_technik.ics",
        "kanal-beispielkanal_kueche.ics",
        "kategorie-politik.ics",
        "kategorie-technik.ics",
        "kategorie-umwelt-klima.ics",
    ]


def test_channel_and_category_feeds_contain_only_checked_events_of_their_source():
    llg = channel_event("beispielkanal_politik", "900")
    fff = channel_event("beispielkanal_klima", "10", title="Klimastreik", location="Kirchenplatz")
    unsure = channel_event(
        "beispielkanal_politik", "901", title="Kneipenabend", status=Status.UNSICHER
    )
    feeds = uids_by_feed([llg, fff, unsure])
    assert feeds[config.FEED_CHECKED] == {llg.uid, fff.uid}
    assert feeds[config.FEED_UNCERTAIN] == {unsure.uid}
    assert feeds["kanal-beispielkanal_politik.ics"] == {llg.uid}
    assert feeds["kanal-beispielkanal_klima.ics"] == {fff.uid}
    assert feeds["kanal-beispielkanal_technik.ics"] == set()
    assert feeds["kategorie-politik.ics"] == {llg.uid}
    assert feeds["kategorie-umwelt-klima.ics"] == {fff.uid}
    assert feeds["kategorie-technik.ics"] == set()


def test_merged_duplicate_is_in_every_involved_channel_and_category_feed():
    from gi_kalender.dedupe import dedupe

    result = dedupe(
        [
            channel_event("beispielkanal_politik", "900"),
            channel_event("beispielkanal_technik", "55"),
        ]
    )
    merged = result.events
    assert result.merged == 1
    (event,) = merged
    assert event.source_ids == ["beispielkanal_politik", "beispielkanal_technik"]
    feeds = uids_by_feed(merged)
    for name in (
        "kanal-beispielkanal_politik.ics",
        "kanal-beispielkanal_technik.ics",
        "kategorie-politik.ics",
        "kategorie-technik.ics",
    ):
        assert feeds[name] == {event.uid}, name
    assert feeds["kanal-beispielkanal_klima.ics"] == set()


def test_calendar_names_of_channel_and_category_feeds():
    feeds = ics.build_feeds([], OptOut(), MULTI, NOW_FEEDS)
    names = {name: str(parse(raw)["X-WR-CALNAME"]) for name, raw in feeds.items()}
    assert names["kanal-beispielkanal_politik.ics"] == "Lahntal Leben Gießen"
    assert names["kanal-beispielkanal_kueche.ics"] == "beispielkanal_kueche"  # ohne name: die ID
    assert names["kategorie-umwelt-klima.ics"] == "Gießen: Umwelt & Klima"


def test_every_event_has_categories_with_source_name_and_category():
    from gi_kalender.dedupe import dedupe

    merged = dedupe(
        [channel_event("beispielkanal_politik", "900"), channel_event("beispielkanal_klima", "10")]
    ).events
    other = channel_event("beispielkanal_kueche", "3", title="Soli-Küche")
    unsure = channel_event("beispielkanal_technik", "7", title="Hackabend", status=Status.UNSICHER)
    feeds = ics.build_feeds([*merged, other, unsure], OptOut(), MULTI, NOW_FEEDS)
    cats = {}
    for raw in (feeds[config.FEED_CHECKED], feeds[config.FEED_UNCERTAIN]):
        for v in vevents(parse(raw)):
            cats[str(v["SUMMARY"])] = [str(c) for c in v["CATEGORIES"].cats]
    assert cats["Offenes Treffen"] == [
        "Lahntal Leben Gießen",
        "Beispielkanal_Klima",
        "Politik",
        "Umwelt & Klima",
    ]
    assert cats["Soli-Küche"] == ["beispielkanal_kueche"]
    assert cats["Hackabend"] == ["beispielkanal_technik", "Technik"]


def test_categories_of_unknown_source_fall_back_to_id():
    event = channel_event("alter_kanal", "1")
    assert ics.categories(event, MULTI) == ["alter_kanal"]


def test_index_html_lists_all_feeds_with_webcal_and_https_links(tmp_path):
    ics.write_feeds([], OptOut(), MULTI, tmp_path)
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    for spec in ics.feed_specs(MULTI):
        if spec.filename == config.FEED_UNCERTAIN:
            assert f'href="webcal://example.org/feeds/{spec.filename}"' in page
            continue
        if spec.kind == "kategorie":  # standardmäßig nicht auf der Seite (show_categories)
            assert spec.filename not in page
            continue
        assert f'data-copy="https://example.org/feeds/{spec.filename}"' in page
        assert f'href="webcal://example.org/feeds/{spec.filename}"' in page
    assert "Google Kalender" in page and "paar Stunden" in page
    # keine externen Ressourcen (Details in tests/test_landing.py)
    assert "<img" not in page and "src=" not in page
    assert "@import" not in page and "url(" not in page


def test_slugify():
    assert config.slugify("Umwelt & Klima") == "umwelt-klima"
    assert config.slugify("Bündnisse/Soziales") == "buendnisse-soziales"
    assert config.slugify(" Straße ") == "strasse"


# --- Notbremse und Karenzzeit ------------------------------------------------


def test_paused_source_and_delay_min_hide_events_from_all_feeds():
    linke = channel_event("beispielkanal_politik", "900")
    ccc = channel_event("beispielkanal_technik", "55", title="Hackabend")
    paused = MULTI.model_copy(deep=True)
    paused.source("beispielkanal_politik").paused = True
    feeds = uids_by_feed([linke, ccc], paused)
    assert all(linke.uid not in uids for uids in feeds.values())
    assert ccc.uid in feeds[config.FEED_CHECKED]

    delayed = MULTI.model_copy(deep=True)
    delayed.source("beispielkanal_technik").delay_min = 60
    fresh = ccc.model_copy(update={"posted_at": NOW_FEEDS - timedelta(minutes=30)})
    assert fresh.uid not in uids_by_feed([fresh], delayed)[config.FEED_CHECKED]
    old = ccc.model_copy(update={"posted_at": NOW_FEEDS - timedelta(minutes=61)})
    assert old.uid in uids_by_feed([old], delayed)[config.FEED_CHECKED]


def test_feeds_digest_changes_with_content():
    a = ics.render_feeds([], OptOut(), MULTI, NOW_FEEDS)
    b = ics.render_feeds([channel_event("beispielkanal_technik", "55")], OptOut(), MULTI, NOW_FEEDS)
    assert ics.feeds_digest(a) == ics.feeds_digest(dict(a))
    assert ics.feeds_digest(a) != ics.feeds_digest(b)
