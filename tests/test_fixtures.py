# SPDX-License-Identifier: AGPL-3.0-or-later
"""Konsistenz der (erfundenen) Extraktions-Fixtures (tests/fixtures/posts/*.json)."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from gi_kalender import config, pii
from gi_kalender.sources.telegram_public import parse_page
from gi_kalender.validate import _RECURRENCE_RE

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = config.load_sources(Path(__file__).parent / "fixtures" / "sources.yaml")
SOURCES = {s.id: s for s in SETTINGS.sources}

CATEGORIES = {
    "termin",
    "sharepic",
    "mehrere_termine",
    "rrule",
    "regelmaessig_ein_datum",
    "kein_termin",
    "absage",
    "werbung",
}
KEYS = {
    "source_id",
    "post_id",
    "permalink",
    "posted_at",
    "text",
    "image_urls",
    "category",
    "expected_events",
    "notes",
}
OPTIONAL_KEYS = {"expected_cancellations"}
EVENT_KEYS = {"title", "start", "end", "location", "rrule", "from"}
CANCELLATION_KEYS = {"kind", "title", "original_date", "evidence", "from"}


def load_all():
    return [
        json.loads(p.read_text(encoding="utf-8")) for p in sorted(FIXTURES.glob("posts/*.json"))
    ]


ALL = load_all()


def parse_when(value: str) -> date | datetime:
    return datetime.fromisoformat(value) if "T" in value else date.fromisoformat(value)


def as_datetime(value: date | datetime) -> datetime:
    return value if isinstance(value, datetime) else datetime.combine(value, datetime.min.time())


def test_between_10_and_16_fixtures_with_all_categories():
    assert 10 <= len(ALL) <= 16
    assert {f["category"] for f in ALL} == CATEGORIES


# HTML-Auszüge gibt es nur für einen Teil der Quellen.
HTML_SOURCES = [s for s in SETTINGS.sources if (FIXTURES / "html" / f"{s.username}.html").exists()]


def test_html_fixtures_exist():
    assert {s.id for s in HTML_SOURCES} >= {"beispielkanal_politik"}


def test_all_fixtures_are_marked_as_invented():
    """Fixtures sind erfunden (beispielkanal_*) und als erfunden markiert."""
    assert all(s.id.startswith("beispielkanal_") for s in SETTINGS.sources)
    assert "ERFUNDEN" in (FIXTURES / "sources.yaml").read_text(encoding="utf-8")
    for f in ALL:
        assert f["notes"].startswith("ERFUNDEN"), f["post_id"]
    for path in sorted(FIXTURES.glob("html/*.html")):
        head = path.read_text(encoding="utf-8")[:500]
        assert "ERFUNDEN" in head and "SPDX-License-Identifier: AGPL-3.0-or-later" in head, path


@pytest.mark.parametrize("source", HTML_SOURCES, ids=lambda s: s.id)
def test_posts_in_html_excerpt_match_json_fixtures(source):
    """Wo ein Post in beiden Fixture-Arten vorkommt, liefert der Parser genau den JSON-Inhalt."""
    html = (FIXTURES / "html" / f"{source.username}.html").read_text(encoding="utf-8")
    by_key = {(f["source_id"], f["post_id"]): f for f in ALL}
    overlap = 0
    for post in parse_page(html, source, SETTINGS.allowed_handles()):
        fx = by_key.get((source.id, post.post_id))
        if fx is None:
            continue
        overlap += 1
        assert post.text == fx["text"]
        assert post.image_urls == fx["image_urls"]
        assert post.posted_at.isoformat() == fx["posted_at"]
        assert post.permalink == fx["permalink"]
    assert overlap >= 1


def test_file_names_match_content():
    for path in FIXTURES.glob("posts/*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert path.stem == f"{data['source_id']}_{data['post_id']}"


@pytest.mark.parametrize("fx", ALL, ids=lambda f: f"{f['source_id']}_{f['post_id']}")
class TestFixture:
    def test_structure(self, fx):
        assert KEYS <= set(fx) <= KEYS | OPTIONAL_KEYS
        assert fx["category"] in CATEGORIES
        assert fx["permalink"] == (
            f"https://t.me/{SOURCES[fx['source_id']].username}/{fx['post_id']}"
        )
        assert datetime.fromisoformat(fx["posted_at"]).utcoffset().total_seconds() == 0
        assert fx["notes"]

    def test_text_is_scrubbed(self, fx):
        assert pii.scrub(fx["text"], SETTINGS.allowed_handles()) == fx["text"]

    def test_expected_events(self, fx):
        events = fx["expected_events"]
        posted = datetime.fromisoformat(fx["posted_at"]).date()
        if fx["category"] in {"kein_termin", "absage", "werbung"}:
            assert events == []
        else:
            assert events
        if fx["category"] == "mehrere_termine":
            assert len(events) >= 2
        for event in events:
            assert set(event) == EVENT_KEYS
            assert event["title"] and event["location"]
            start = parse_when(event["start"])
            assert as_datetime(start).date() >= posted
            if event["end"]:
                assert as_datetime(parse_when(event["end"])) > as_datetime(start)
            assert event["from"] in {"text", "image", "text+image"}
            if "image" in event["from"]:
                assert fx["image_urls"], "Bildquelle ohne Bild im Post"

    def test_rrule_only_when_post_states_a_rule(self, fx):
        for event in fx["expected_events"]:
            if event["rrule"]:
                assert fx["category"] == "rrule"
                assert _RECURRENCE_RE.search(fx["text"])
            elif fx["category"] == "regelmaessig_ein_datum":
                assert len(fx["expected_events"]) == 1

    def test_expected_cancellations(self, fx):
        cancellations = fx.get("expected_cancellations", [])
        if fx["category"] == "absage":
            assert cancellations
        for item in cancellations:
            assert set(item) == CANCELLATION_KEYS
            assert item["kind"] in {"abgesagt", "verschoben"}
            assert item["title"] and item["evidence"]
            assert item["from"] in {"text", "image"}
            if item["from"] == "text":
                assert item["evidence"] in fx["text"]
            if item["original_date"]:
                date.fromisoformat(item["original_date"])
