# SPDX-License-Identifier: AGPL-3.0-or-later
"""Landingpage, termine.json und termine.xml (erfundene Beispieltermine)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta
from html.parser import HTMLParser
from itertools import pairwise
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import pytest
from icalendar import Calendar

from gi_kalender import agenda, config, ics, landing
from gi_kalender.config import OutputConfig
from gi_kalender.models import CancelledBy, Event, ExtractedEvent, OptOut, Post, SourceLink, Status

BERLIN = ZoneInfo("Europe/Berlin")
FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = config.load_sources(FIXTURES / "sources.yaml")
NOW = datetime(2026, 12, 3, 16, 0, tzinfo=BERLIN)  # Donnerstag
TODAY = NOW.date()
XSS = '<script>alert("x")</script> & <b onmouseover=1>'


def make(source_id: str, post_id: str, **overrides) -> Event:
    post = Post(
        source_id=source_id,
        source_type="telegram_public",
        post_id=post_id,
        permalink=f"https://t.me/{source_id}/{post_id}",
        posted_at=datetime(2026, 11, 28, 10, 0, tzinfo=BERLIN) + timedelta(minutes=int(post_id)),
        text="Erfundener Beispieltext",
    )
    status = overrides.pop("status", Status.GEPRUEFT)
    data = {
        "title": "Offenes Treffen",
        "start_date": TODAY,
        "start_time": time(19, 0),
        "location": "Café Beispiel, Beispielstraße 1",
        "evidence": "erfunden",
        "confidence": 0.95,
    }
    data.update(overrides)
    event = Event.from_extracted(ExtractedEvent(**data), post, model="test")
    extracted = datetime(2026, 11, 28, 12, 0, tzinfo=BERLIN)
    return event.model_copy(update={"status": status, "extracted_at": extracted})


def sample_events() -> list[Event]:
    cancelled = make(
        "beispielkanal_technik", "3", title="Konzert im Keller", start_date=TODAY + timedelta(1)
    )
    cancelled = cancelled.model_copy(
        update={
            "cancelled": CancelledBy(
                kind="abgesagt",
                permalink="https://t.me/beispielkanal_technik/9",
                at=datetime(2026, 12, 2, 9, 0, tzinfo=BERLIN),
            )
        }
    )
    merged = make(
        "beispielkanal_politik", "5", title="Demo Innenstadt", start_date=TODAY + timedelta(3)
    )
    merged = merged.model_copy(
        update={
            "more_sources": [
                SourceLink(
                    post_key="telegram_public:beispielkanal_klima:77",
                    permalink="https://t.me/beispielkanal_klima/77",
                )
            ]
        }
    )
    return [
        make(
            "beispielkanal_kueche",
            "1",
            title="Küche für alle",
            start_time=time(18, 0),
            end_time=time(20, 0),
            description="Linseneintopf gegen Spende.",
        ),
        make("beispielkanal_klima", "2", title="Plenum", location=None),
        cancelled,
        make(
            "beispielkanal_technik",
            "4",
            title="Werkstatt-Tag",
            start_date=TODAY + timedelta(2),
            end_date=TODAY + timedelta(3),
            start_time=None,
        ),
        merged,
        make(
            "beispielkanal_technik",
            "6",
            title="Hackabend",
            start_date=date(2026, 12, 1),
            rrule="FREQ=WEEKLY;BYDAY=TU",
        ),
        make("beispielkanal_politik", "7", title="Unsicheres Treffen", status=Status.UNSICHER),
        make("beispielkanal_politik", "8", title="Gesperrt", status=Status.GESPERRT),
        make(
            "beispielkanal_politik", "10", title=XSS, location=XSS, start_date=TODAY + timedelta(5)
        ),
        make("beispielkanal_politik", "11", title="Zu weit weg", start_date=TODAY + timedelta(61)),
        make("beispielkanal_politik", "12", title="Vorbei", start_date=TODAY - timedelta(1)),
        make(
            "beispielkanal_kueche",
            "13",
            title="Laufendes Festival",
            start_date=TODAY - timedelta(1),
            end_date=TODAY + timedelta(1),
            start_time=None,
        ),
    ]


@pytest.fixture(scope="module")
def occurrences() -> list[agenda.Occurrence]:
    return agenda.agenda(sample_events(), OptOut(), SETTINGS, NOW)


@pytest.fixture(scope="module")
def files() -> dict[str, str]:
    return ics.render_feeds(sample_events(), OptOut(), SETTINGS, NOW)


@pytest.fixture(scope="module")
def page(files) -> str:
    return files[config.FEED_INDEX]


def titles(occs) -> list[str]:
    return [o.event.title for o in occs]


# --- Terminansicht -------------------------------------------------------------------


def test_agenda_only_checked_events_in_window(occurrences):
    names = set(titles(occurrences))
    assert "Unsicheres Treffen" not in names and "Gesperrt" not in names
    assert "Zu weit weg" not in names and "Vorbei" not in names
    assert {"Küche für alle", "Plenum", "Konzert im Keller", "Laufendes Festival"} <= names


def test_agenda_window_is_inclusive_60_days():
    last = make("beispielkanal_politik", "20", title="Rand", start_date=TODAY + timedelta(60))
    assert titles(agenda.agenda([last], OptOut(), SETTINGS, NOW)) == ["Rand"]


def test_grouping_by_day_with_labels(occurrences, page):
    by_day: dict[date, list[str]] = {}
    for occ in occurrences:
        by_day.setdefault(occ.day, []).append(occ.event.title)
    # Laufendes mehrtägiges Event steht unter heute; ganztägige vor Uhrzeiten.
    assert by_day[TODAY][:3] == ["Laufendes Festival", "Küche für alle", "Plenum"]
    assert agenda.day_label(TODAY, TODAY) == "Heute"
    assert agenda.day_label(TODAY + timedelta(1), TODAY) == "Morgen"
    assert agenda.day_label(date(2026, 12, 5), TODAY) == "Sa 5.12."
    assert '<span class="tagname">Heute</span> <span class="datum">Do 3.12.</span>' in page
    assert '<span class="tagname">Morgen</span> <span class="datum">Fr 4.12.</span>' in page
    assert '<span class="tagname">Sa 5.12.</span></h3>' in page
    days = re.findall(r'<h3 id="tag-(\d{8})">', page)
    assert days == sorted(days) and len(days) == len(set(days))


def test_rrule_becomes_single_occurrences(occurrences, page):
    hack = [o for o in occurrences if o.event.title == "Hackabend"]
    tuesdays = [o.start_date for o in hack]
    assert tuesdays[0] == date(2026, 12, 8)  # der 1.12. ist vorbei
    assert all(d.weekday() == 1 for d in tuesdays)
    assert all(b - a == timedelta(days=7) for a, b in pairwise(tuesdays))
    assert tuesdays[-1] <= TODAY + timedelta(days=60) < tuesdays[-1] + timedelta(days=7)
    anchors = [o.anchor for o in hack]
    assert len(set(anchors)) == len(anchors)
    for anchor in anchors:
        assert f'id="{anchor}"' in page


def test_broken_rrule_shows_single_event():
    broken = make("beispielkanal_technik", "21", title="Kaputt", rrule="FREQ=NIE;BYDAY=XX")
    occs = agenda.agenda([broken], OptOut(), SETTINGS, NOW)
    assert [(o.start_date, o.recurring) for o in occs] == [(TODAY, False)]


def test_cancelled_event_struck_through_with_note(page):
    (block,) = [b for b in page.split("<li ") if "Konzert im Keller" in b]
    assert 'class="termin abgesagt' in block
    assert "Fällt aus." in block and 'href="https://t.me/beispielkanal_technik/9"' in block
    assert "(2.12.)" in block
    assert "In Google eintragen" not in block  # kein Eintragen bei abgesagten
    assert "Jemanden mitnehmen" not in block


def test_every_event_has_anchor_and_actions(occurrences, page):
    for occ in occurrences:
        assert f'id="{occ.anchor}"' in page
        assert f'href="#{occ.anchor}"' in page
    (block,) = [b for b in page.split("<li ") if "Küche für alle" in b]
    assert "In Google eintragen" in block
    assert 'download="termin-20261203-kueche-fuer-alle.ics"' in block
    assert 'href="data:text/calendar;charset=utf-8,BEGIN%3AVCALENDAR' in block
    assert 'href="https://t.me/beispielkanal_kueche/1"' in block
    share = (
        "Kommst du mit? Do 3.12., 18:00 Uhr: Küche für alle – Café Beispiel, Beispielstraße 1. "
        f"https://example.org/feeds/#{occurrences[1].anchor}"
    )
    assert occurrences[1].event.title == "Küche für alle"
    assert f'data-teilen="{share}"' in block
    assert 'href="mailto:?subject=K%C3%BCche%20f%C3%BCr%20alle&amp;body=Kommst%20du%20mit' in block


def test_share_text_escaped_and_without_feed_url(occurrences):
    occ = next(o for o in occurrences if o.event.title.startswith("<script>"))
    assert landing.share_message(occ, None).endswith(". https://t.me/beispielkanal_politik/10")


def test_merged_event_lists_both_channels(page):
    (block,) = [b for b in page.split("<li ") if "Demo Innenstadt" in b]
    assert 'data-kanal="beispielkanal_politik beispielkanal_klima"' in block
    assert 'data-kats="politik klima-umwelt"' in block
    assert "Lahntal Leben Gießen" in block and "KLB Gießen" in block
    assert 'href="https://t.me/beispielkanal_klima/77"' in block


def test_missing_location_hint(page):
    (block,) = [b for b in page.split("<li ") if ">Plenum<" in b]
    assert "Ort steht nicht im Post" in block


# --- Escaping ------------------------------------------------------------------------


class _Collect(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags: list[str] = []
        self.handlers: list[str] = []
        self.scripts: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.handlers += [k for k, _ in attrs if k.startswith("on")]
        self._in_script = tag == "script"

    def handle_endtag(self, tag):
        self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.scripts.append(data)


def test_event_texts_are_escaped(page, files):
    assert XSS not in page
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &lt;b onmouseover=1&gt;" in page
    parser = _Collect()
    parser.feed(page)
    assert "b" not in parser.tags and parser.handlers == []
    assert not any("alert" in s for s in parser.scripts)
    assert len(parser.scripts) == 2  # js-Klasse und das eigene Inline-Skript
    data = json.loads(files[config.FEED_JSON])
    assert XSS in [t["titel"] for t in data["termine"]]  # JSON: Rohtext, JSON-kodiert
    ET.fromstring(files[config.FEED_ATOM])  # XML bleibt gültig


def test_non_http_permalinks_are_not_linked():
    bad = make("beispielkanal_politik", "22", title="Böser Link")
    bad = bad.model_copy(update={"permalink": "javascript:alert(1)"})
    page = landing.build_page(agenda.agenda([bad], OptOut(), SETTINGS, NOW), SETTINGS, TODAY)
    assert "javascript:" not in page


def test_control_characters_are_removed():
    event = make("beispielkanal_politik", "23", title="Steuer\x00zeichen\x1b")
    files = ics.render_feeds([event], OptOut(), SETTINGS, NOW)
    assert "\x00" not in files[config.FEED_INDEX] and "\x1b" not in files[config.FEED_ATOM]
    ET.fromstring(files[config.FEED_ATOM])


# --- Einzeltermin-Links ----------------------------------------------------------------


def test_google_event_link(occurrences):
    occ = next(o for o in occurrences if o.event.title == "Küche für alle")
    url = landing.google_event_url(occ)
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == (
        "https",
        "calendar.google.com",
        "/calendar/render",
    )
    query = parse_qs(parts.query)
    assert query["action"] == ["TEMPLATE"]
    assert query["text"] == ["Küche für alle"]
    assert query["dates"] == ["20261203T180000/20261203T200000"]
    assert query["ctz"] == ["Europe/Berlin"]
    assert query["location"] == ["Café Beispiel, Beispielstraße 1"]
    assert "https://t.me/beispielkanal_kueche/1" in query["details"][0]
    assert " " not in url and "ü" not in url

    allday = next(o for o in occurrences if o.event.title == "Werkstatt-Tag")
    query = parse_qs(urlsplit(landing.google_event_url(allday)).query)
    assert query["dates"] == ["20261205/20261207"]  # Ende exklusiv
    assert "ctz" not in query


def test_single_ics_data_link(occurrences):
    occ = next(o for o in occurrences if o.event.title == "Hackabend")
    url = landing.ics_data_url(occ)
    assert url.startswith("data:text/calendar;charset=utf-8,")
    cal = Calendar.from_ical(unquote(url.split(",", 1)[1]))
    (vevent,) = cal.walk("VEVENT")
    assert vevent.decoded("DTSTART") == datetime(2026, 12, 8, 19, 0, tzinfo=BERLIN)
    assert "RRULE" not in vevent  # nur dieses Vorkommen
    assert str(vevent["UID"]) != occ.event.uid
    assert str(vevent["URL"]) == "https://t.me/beispielkanal_technik/6"


# --- Abonnieren --------------------------------------------------------------------------


def test_subscribe_links_are_url_encoded(page):
    https = "https://example.org/feeds/giessen.ics"
    webcal = "webcal://example.org/feeds/giessen.ics"
    google = "https://calendar.google.com/calendar/render?cid=webcal%3A%2F%2Fexample.org%2Ffeeds%2Fgiessen.ics"
    outlook = (
        "https://outlook.live.com/calendar/0/addfromweb?url=https%3A%2F%2Fexample.org%2Ffeeds"
        "%2Fgiessen.ics&amp;name=Gie%C3%9Fen%3A%20Termine"
    )
    assert landing.google_subscribe_url(webcal) == google
    assert landing.outlook_subscribe_url(https, "Gießen: Termine") == outlook.replace("&amp;", "&")
    assert f'href="{google}"' in page and f'href="{outlook}"' in page
    assert f'href="{webcal}"' in page
    assert f'href="{webcal}">Apple / iPhone / Mac / Thunderbird</a>' in page
    assert f'value="{https}"' in page and f'data-copy="{https}"' in page
    assert 'href="https://f-droid.org/packages/at.bitfire.icsdroid/"' in page
    for app in ("Thunderbird", "Nextcloud", "Proton Calendar", "Android ohne Google (ICSx⁵)"):
        assert f"<summary>{app}</summary>" in page
    assert "alle\n          paar Stunden" in page and "„stündlich“" in page


def listed_feeds(settings=SETTINGS):
    """Feeds mit Abo-Knöpfen auf der Seite (ohne Unsicher, Kategorien nur wenn eingeschaltet)."""
    return [
        s
        for s in ics.feed_specs(settings)
        if s.filename != config.FEED_UNCERTAIN
        and (s.kind != "kategorie" or settings.output.show_categories)
    ]


def test_every_feed_has_subscribe_links(page):
    for spec in listed_feeds():
        https = f"https://example.org/feeds/{spec.filename}"
        assert f'data-copy="{https}"' in page
        assert landing.outlook_subscribe_url(https, spec.name).replace("&", "&amp;") in page
    # Unsicher-Feed nur als Link unten, ohne Abo-Knöpfe.
    assert page.count("giessen-unsicher.ics") == 1
    assert page.index("giessen-unsicher.ics") > page.index('id="wie"')


def test_qr_codes_inline(page):
    feeds = listed_feeds()
    assert '<symbol id="qr-haupt"' in page and '<use href="#qr-haupt"/>' in page
    # Hauptfeed als Symbol (Karte + Druckkopf), alle anderen inline.
    assert page.count('class="qr"') == len(feeds)
    assert page.count("QR-Code zeigen") == 1 + len(feeds) - 1
    svg = landing.qr_svg("https://example.org/feeds/giessen.ics")
    assert svg.startswith("<svg") and "<path" in svg


def test_categories_hidden_by_default(page, files):
    assert not SETTINGS.output.show_categories
    assert 'data-filter="kat"' not in page and 'id="f-kat"' not in page
    assert 'data-filter="kanal"' in page
    assert "kategorie-" not in page and "Gießen: Politik" not in page
    assert "Politik" not in page.split("<body>", 1)[1].split("<script>\n", 1)[0]
    # Die Kategorie-Feeds entstehen weiter, nur ohne Eintrag auf der Seite.
    assert "kategorie-politik.ics" in files
    assert json.loads(files[config.FEED_JSON])["termine"][0]["kanaele"][0]["kategorie"]


def test_categories_shown_when_switched_on():
    output = SETTINGS.output.model_copy(update={"show_categories": True})
    settings = SETTINGS.model_copy(update={"output": output})
    page = ics.render_feeds(sample_events(), OptOut(), settings, NOW)[config.FEED_INDEX]
    assert 'data-filter="kat" data-wert="politik"' in page
    for spec in listed_feeds(settings):
        assert f'data-copy="https://example.org/feeds/{spec.filename}"' in page
    assert 'data-copy="https://example.org/feeds/kategorie-politik.ics"' in page


def test_without_feed_url_links_relatively():
    settings = SETTINGS.model_copy(update={"output": OutputConfig(contact="https://x.example")})
    page = landing.build_page([], settings, TODAY)
    assert 'href="giessen.ics"' in page and "webcal://" not in page
    assert "calendar.google.com" not in page and "<symbol" not in page
    assert "Gerade stehen keine geprüften Termine an." in page


# --- Rahmen ------------------------------------------------------------------------------


def test_page_frame(page):
    assert '<meta name="robots" content="noindex">' in page
    assert '<meta name="color-scheme" content="light">' in page
    assert "prefers-color-scheme" not in page
    assert "Maschinell aus öffentlichen Telegram-Kanälen erstellt, ohne Gewähr" in page
    assert 'href="https://example.org/kontakt"' in page
    assert "AGPL-3.0-or-later" in page
    assert "Stand: Do 3.12.2026<!--stand-->, 16:00 Uhr<!--/stand-->" in page
    assert "Stand Do 3.12.2026<!--stand-->, 16:00 Uhr<!--/stand-->" in page  # Druckkopf
    assert "Termine vom 3.12. bis 16.12.2026" in page


def test_noindex_can_be_switched_off():
    output = SETTINGS.output.model_copy(update={"noindex": False, "code_url": "https://c.example"})
    settings = SETTINGS.model_copy(update={"output": output})
    page = landing.build_page([], settings, TODAY)
    assert "robots" not in page and 'href="https://c.example">Quellcode' in page


def test_no_external_resources(page):
    assert "src=" not in page and "@import" not in page and "url(" not in page
    assert "<img" not in page and "<iframe" not in page
    assert re.findall(r"<link [^>]*>", page) == [
        '<link rel="alternate" type="application/atom+xml" title="Neue Termine" href="termine.xml">'
    ]
    assert "http://" not in page


def test_print_layout_marks_days_after_14(page):
    assert "@media print" in page
    later = re.findall(r'<section class="tag spaeter" aria-labelledby="tag-(\d{8})"', page)
    assert later and min(later) == "20261222"  # Hackabend; der 15.12. liegt im Aushang
    early = re.findall(r'<section class="tag(?: heute)?" aria-labelledby="tag-(\d{8})"', page)
    assert max(early) <= "20261216"


def test_page_depends_only_on_date():
    later = NOW + timedelta(hours=5)
    a = ics.render_feeds(sample_events(), OptOut(), SETTINGS, NOW)
    b = ics.render_feeds(sample_events(), OptOut(), SETTINGS, later)
    assert ics.feeds_digest(a) == ics.feeds_digest(b)
    # Nur die Uhrzeit beim Stand unterscheidet sich; sie zählt nicht zum Fingerabdruck.
    assert a[config.FEED_INDEX] != b[config.FEED_INDEX]
    assert "21:00 Uhr" in b[config.FEED_INDEX]
    c = ics.render_feeds(sample_events(), OptOut(), SETTINGS, NOW + timedelta(days=1))
    assert c[config.FEED_INDEX] != a[config.FEED_INDEX]


def test_category_letters_are_unique():
    letters = agenda.category_letters(SETTINGS)
    assert letters == {"politik": "P", "klima-umwelt": "U", "kultur": "K", "soziales": "S"}


def test_channel_badges_from_names():
    badges = [c.badge for c in agenda.channels(SETTINGS).values()]
    assert badges == ["LL", "KLB", "KÜ", "TKB", "GR"]
    assert agenda.badge_from_name("Erlebnis Dorf Rhein-Main") == "EDR"  # erfunden
    assert agenda.badge_from_name("Wiesenhof Gießen") == "WI"  # erfunden
    assert agenda.badge_from_name("Gießen") == "GI"


def test_channel_badge_override_and_duplicates():
    settings = SETTINGS.model_copy(deep=True)
    settings.source("beispielkanal_technik").kuerzel = "Hack"
    settings.source("beispielkanal_umwelt").name = "Lahntal Leben"
    badges = {sid: c.badge for sid, c in agenda.channels(settings).items()}
    assert badges["beispielkanal_technik"] == "Hack"
    assert badges["beispielkanal_politik"] == "LL" and badges["beispielkanal_umwelt"] == "LL2"


# --- termine.json ------------------------------------------------------------------------


def test_json_schema(files, occurrences):
    data = json.loads(files[config.FEED_JSON])
    assert data["schema"] == 1
    assert data["stand"] == "2026-12-03" and data["zeitzone"] == "Europe/Berlin"
    assert data["zeitraum"] == {"von": "2026-12-03", "bis": "2027-02-01"}
    assert data["quelle"] == "https://example.org/feeds/"
    assert [t["id"] for t in data["termine"]] == [o.anchor for o in occurrences]
    keys = {
        "id",
        "uid",
        "titel",
        "beginn",
        "ende",
        "ganztaegig",
        "ort",
        "beschreibung",
        "status",
        "absage_quelle",
        "wiederkehrend",
        "rrule",
        "quellen",
        "kanaele",
        "url",
    }
    for item in data["termine"]:
        assert set(item) == keys
        assert item["status"] in {"findet_statt", "abgesagt", "verschoben"}
        assert item["url"] == f"https://example.org/feeds/#{item['id']}"
        for chan in item["kanaele"]:
            assert set(chan) == {"id", "name", "kategorie"}
    kitchen = next(t for t in data["termine"] if t["titel"] == "Küche für alle")
    assert kitchen["beginn"] == "2026-12-03T18:00:00+01:00"
    assert kitchen["ende"] == "2026-12-03T20:00:00+01:00"
    assert kitchen["kanaele"] == [
        {"id": "beispielkanal_kueche", "name": "Kü-Bé", "kategorie": "Soziales"}
    ]
    workshop = next(t for t in data["termine"] if t["titel"] == "Werkstatt-Tag")
    assert (workshop["beginn"], workshop["ende"], workshop["ganztaegig"]) == (
        "2026-12-05",
        "2026-12-06",
        True,
    )
    concert = next(t for t in data["termine"] if t["titel"] == "Konzert im Keller")
    assert concert["status"] == "abgesagt"
    assert concert["absage_quelle"] == "https://t.me/beispielkanal_technik/9"
    hack = [t for t in data["termine"] if t["titel"] == "Hackabend"]
    assert len(hack) > 1 and all(t["wiederkehrend"] and t["rrule"] for t in hack)


# --- termine.xml (Atom) ------------------------------------------------------------------

A = "{http://www.w3.org/2005/Atom}"


def test_atom_schema(files):
    feed = ET.fromstring(files[config.FEED_ATOM])
    assert feed.tag == f"{A}feed"
    assert feed.findtext(f"{A}title") == "Gießen-Kalender: Neue Termine"
    for tag in ("id", "updated", "author"):
        assert feed.find(f"{A}{tag}") is not None
    self_link = feed.find(f"{A}link[@rel='self']")
    assert self_link.get("href") == "https://example.org/feeds/termine.xml"
    entries = feed.findall(f"{A}entry")
    # je Termin ein Eintrag: Hackabend nur einmal
    titles_ = [e.findtext(f"{A}title") for e in entries]
    assert sum("Hackabend" in t for t in titles_) == 1
    assert len(entries) == 8
    published = [e.findtext(f"{A}published") for e in entries]
    assert published == sorted(published, reverse=True)  # neueste zuerst
    stamp = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
    for entry in entries:
        for tag in ("id", "title", "updated", "published", "content"):
            assert entry.findtext(f"{A}{tag}"), tag
        assert stamp.match(entry.findtext(f"{A}updated"))
        alt = entry.find(f"{A}link[@rel='alternate']").get("href")
        assert alt.startswith("https://example.org/feeds/#")
    assert len({e.findtext(f"{A}id") for e in entries}) == len(entries)
    concert = next(e for e in entries if "Konzert" in e.findtext(f"{A}title"))
    assert concert.findtext(f"{A}title").startswith("[abgesagt] Fr 4.12., 19:00 Uhr: ")


def test_atom_without_events_is_valid():
    xml = agenda.to_atom([], SETTINGS, TODAY)
    feed = ET.fromstring(xml)
    assert feed.findall(f"{A}entry") == []
    assert feed.findtext(f"{A}updated") == "2026-12-02T23:00:00Z"


def test_last_check_from_github_api():
    output = SETTINGS.output.model_copy(
        update={"code_url": "https://github.com/beispiel/gi-kalender"}
    )
    settings = SETTINGS.model_copy(update={"output": output})
    url = (
        "https://api.github.com/repos/beispiel/gi-kalender/actions/workflows/run.yml/runs"
        "?status=success&amp;per_page=1"
    )
    page = landing.build_page([], settings, TODAY, NOW)
    assert f'<span class="nur-js" id="geprueft" data-api="{url}" hidden></span></p>' in page
    # Ohne GitHub-Repo als code_url kein Abruf.
    for code_url in (None, "https://codeberg.org/beispiel/gi-kalender"):
        output = SETTINGS.output.model_copy(update={"code_url": code_url})
        other = SETTINGS.model_copy(update={"output": output})
        assert "api.github.com" not in landing.build_page([], other, TODAY, NOW)
