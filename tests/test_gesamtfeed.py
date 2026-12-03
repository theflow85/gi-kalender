# SPDX-License-Identifier: AGPL-3.0-or-later
"""Option `gesamtfeed: false`: Termine nur im eigenen Kanal-Feed."""

from __future__ import annotations

import json
from datetime import datetime

from gi_kalender import config, ics
from gi_kalender.config import SourceConfig, SourcesFile
from gi_kalender.dedupe import dedupe
from gi_kalender.models import OptOut, Status
from tests.test_ics import (
    MULTI,
    NOW_FEEDS,
    channel_event,
    parse,
    vevents,
)

SETTINGS = MULTI.model_copy(deep=True)
SETTINGS.sources.append(
    SourceConfig(
        id="tanz",
        type="telegram_public",
        username="tanz",
        name="Tanzgruppe",
        kategorie="Politik",
        gesamtfeed=False,
    )
)


def uids(events, settings=SETTINGS) -> dict[str, set[str]]:
    feeds = ics.build_feeds(events, OptOut(), settings, NOW_FEEDS)
    return {n: {str(v["UID"]) for v in vevents(parse(raw))} for n, raw in feeds.items()}


def test_default_is_true():
    assert SourceConfig(id="x", type="telegram_public", username="x").gesamtfeed is True


def test_checked_event_only_in_own_channel_feed():
    own = channel_event("tanz", "1", title="Tanzabend")
    by_feed = uids([own])
    assert by_feed["kanal-tanz.ics"] == {own.uid}
    others = {n: u for n, u in by_feed.items() if n != "kanal-tanz.ics"}
    assert all(own.uid not in u for u in others.values())
    assert "kategorie-politik.ics" in by_feed


def test_uncertain_event_only_in_own_uncertain_feed():
    own = channel_event("tanz", "1", status=Status.UNSICHER)
    by_feed = uids([own])
    assert by_feed["kanal-tanz-unsicher.ics"] == {own.uid}
    assert all(own.uid not in u for n, u in by_feed.items() if n != "kanal-tanz-unsicher.ics")
    assert "kanal-beispielkanal_politik-unsicher.ics" not in by_feed


def test_normal_sources_unchanged():
    normal = channel_event("beispielkanal_politik", "2")
    by_feed = uids([normal])
    assert normal.uid in by_feed[config.FEED_CHECKED]
    assert normal.uid in by_feed["kategorie-politik.ics"]


def test_category_feed_is_not_created_for_isolated_only_category():
    settings = SETTINGS.model_copy(deep=True)
    settings.sources[-1].kategorie = "Nur Tanz"
    assert "kategorie-nur-tanz.ics" not in uids([], settings)
    assert "Nur Tanz" not in settings.categories().values()


def test_not_in_agenda_json_atom_or_page():
    own = channel_event("tanz", "1", title="Geheimer Tanzabend")
    normal = channel_event("beispielkanal_politik", "2", title="Offenes Plenum")
    files = ics.render_feeds([own, normal], OptOut(), SETTINGS, NOW_FEEDS)
    for name in (config.FEED_JSON, config.FEED_ATOM):
        assert "Geheimer Tanzabend" not in files[name]
        assert "Offenes Plenum" in files[name]
    assert [t["uid"] for t in json.loads(files[config.FEED_JSON])["termine"]] == [normal.uid]
    page = files[config.FEED_INDEX]
    assert "Geheimer Tanzabend" not in page and "Offenes Plenum" in page
    # eigener Bereich mit dem geprüften Feed, nicht unter „Nur einzelne Linien“
    assert "Weitere Kalender" in page
    assert page.index("Weitere Kalender") < page.index("kanal-tanz.ics")
    assert page.index("Nur einzelne Linien") < page.index("kanal-beispielkanal_politik.ics")
    assert page.index("kanal-beispielkanal_politik.ics") < page.index("Weitere Kalender")
    # Der Unsicher-Feed der Quelle entsteht, steht aber nicht auf der Seite.
    assert "kanal-tanz-unsicher.ics" in files
    assert "kanal-tanz-unsicher.ics" not in page and "(unsicher)" not in page
    assert "Tanzgruppe" not in page.split("Weitere Kalender")[0]


def test_no_further_calendars_section_without_isolated_sources():
    page = ics.render_feeds([], OptOut(), MULTI, NOW_FEEDS)[config.FEED_INDEX]
    assert "Weitere Kalender" not in page


def test_no_cross_source_dedupe_with_isolated_source():
    a = channel_event("tanz", "1")
    b = channel_event("beispielkanal_politik", "2")
    assert dedupe([a, b]).merged == 1  # ohne Option würden sie vereint
    result = dedupe([a, b], isolated=SETTINGS.isolated_ids())
    assert result.merged == 0 and len(result.events) == 2
    by_feed = uids(result.events)
    assert by_feed["kanal-tanz.ics"] == {a.uid}
    assert a.uid not in by_feed[config.FEED_CHECKED]
    assert b.uid in by_feed[config.FEED_CHECKED]


def test_same_isolated_source_still_dedupes():
    a = channel_event("tanz", "1")
    b = channel_event("tanz", "2")
    assert dedupe([a, b], isolated=SETTINGS.isolated_ids()).merged == 1


def test_abuse_protection_still_applies():
    own = channel_event("tanz", "1")
    blocked = own.model_copy(update={"status": Status.GESPERRT})
    assert all(blocked.uid not in u for u in uids([blocked]).values())
    paused = SETTINGS.model_copy(deep=True)
    paused.source("tanz").paused = True
    assert all(own.uid not in u for u in uids([own], paused).values())
    delayed = SETTINGS.model_copy(deep=True)
    delayed.source("tanz").delay_min = 60
    fresh = own.model_copy(update={"posted_at": NOW_FEEDS})
    assert fresh.uid not in uids([fresh], delayed)["kanal-tanz.ics"]


def test_yaml_roundtrip_and_real_sources():
    assert isinstance(NOW_FEEDS, datetime)
    real = config.load_sources(config.SOURCES_PATH)
    assert real.source("ecstaticdancerheinmain").gesamtfeed is False
    assert real.source("widersetzengiessen").gesamtfeed is True
    assert isinstance(SourcesFile.model_validate(real.model_dump()), SourcesFile)
