# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline-Tests für dedupe.py: Duplikate zusammenführen, Absagen zuordnen, Posts abkoppeln.

Die Duplikat-Fälle bilden die Paare aus dem Feed vom 3.12.2026 nach (gleiche Struktur, erfundene
Texte): Titel- und Ortsvarianten derselben Veranstaltung aus zwei Posts eines Kanals.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from gi_kalender import config
from gi_kalender.dedupe import (
    address_key,
    apply_cancellations,
    dedupe,
    detach_post,
    find_cancelled,
    locations_match,
    normalize_location,
    normalize_title,
    pair_key,
    prune_decisions,
    title_similarity,
    titles_match,
)
from gi_kalender.llm import LLMError
from gi_kalender.models import Cancellation, Event, Post, Status, make_uid

T0 = datetime(2026, 11, 1, 6, 0, tzinfo=UTC)


def event(
    source: str = "kanal_a",
    post_id: int = 1,
    *,
    title: str = "Offenes Plenum",
    day: date = date(2026, 12, 3),
    location: str | None = "Café Beispiel, Beispielstraße 1",
    status: Status = Status.GEPRUEFT,
    extracted_at: datetime = T0,
    sharepic: bool = False,
    start: time | None = time(19, 0),
    rrule: str | None = None,
    description: str | None = None,
    index: int = 0,
) -> Event:
    key = f"telegram_public:{source}:{post_id}"
    uid = make_uid(key, index)
    return Event(
        title=title,
        start_date=day,
        start_time=start,
        location=location,
        rrule=rrule,
        description=description,
        evidence="3.12. 19 Uhr",
        confidence=0.95,
        uid=uid,
        origin_uid=uid,
        source_id=source,
        post_key=key,
        permalink=f"https://t.me/{source}/{post_id}",
        status=status,
        extracted_at=extracted_at,
        sharepic=sharepic,
    )


def post(source: str = "kanal_a", post_id: int = 9, posted: datetime = T0) -> Post:
    return Post(
        source_id=source,
        source_type="telegram_public",
        post_id=str(post_id),
        permalink=f"https://t.me/{source}/{post_id}",
        posted_at=posted,
        text="Das Plenum fällt aus.",
    )


# --- Normalisierung --------------------------------------------------------


def test_normalize_title_ignores_case_punctuation_and_umlauts():
    assert normalize_title("Offenes  Plenum!") == normalize_title("offenes plenum")
    assert normalize_title("Café Größe") == normalize_title("CAFE GROESSE")


def test_normalize_location_handles_street_and_city_variants():
    assert normalize_location("Beispielstraße 1, Gießen") == normalize_location(
        "Beispielstr. 1 in Giessen"
    )
    assert normalize_location(None) == ""
    assert normalize_location("Marktplatz") != normalize_location("Bahnhof")


def dd(events, **kwargs):
    result = dedupe(events, **kwargs)
    return result.events, result.merged


# --- Duplikate ---------------------------------------------------------------


def test_same_date_title_location_are_merged_with_all_links():
    a = event("kanal_a", 5, sharepic=True)
    b = event(
        "kanal_b",
        7,
        title="offenes Plenum",
        location="Café Beispiel, Beispielstr. 1",
        extracted_at=T0 + timedelta(days=1),
    )
    merged, removed = dd([a, b])
    assert removed == 1
    (only,) = merged
    assert only.uid == a.uid
    assert only.permalinks == [a.permalink, b.permalink]
    assert only.sharepic_permalinks == [a.permalink]


def test_merge_keeps_oldest_uid_but_best_status():
    old_unsure = event("kanal_a", 5, status=Status.UNSICHER)
    new_checked = event("kanal_b", 7, extracted_at=T0 + timedelta(days=1))
    (only,), _ = dd([new_checked, old_unsure])
    assert only.uid == old_unsure.uid
    assert only.status is Status.GEPRUEFT
    assert only.permalink == new_checked.permalink
    assert only.permalinks == [new_checked.permalink, old_unsure.permalink]


def test_merge_is_idempotent_and_absorbs_later_duplicates():
    a, b = event("kanal_a", 5), event("kanal_b", 7)
    merged, _ = dd([a, b])
    again, removed = dd(merged)
    assert removed == 0 and again == merged
    c = event("kanal_c", 2, extracted_at=T0 + timedelta(days=2))
    (only,), removed = dd([*merged, c])
    assert removed == 1
    assert only.uid == a.uid
    assert only.permalinks == [a.permalink, b.permalink, c.permalink]


def test_different_date_title_or_location_are_not_merged():
    base = event("kanal_a", 5)
    others = [
        event("kanal_b", 7, day=date(2026, 12, 4)),
        event("kanal_b", 8, title="Kleidertausch"),
        event("kanal_b", 10, start=time(20, 0)),
        event("kanal_b", 9, location="Bahnhof"),
    ]
    merged, removed = dd([base, *others])
    assert removed == 0 and len(merged) == 5


def test_blocked_and_cancelled_events_are_not_merged():
    a = event("kanal_a", 5, status=Status.GESPERRT)
    b = event("kanal_b", 7)
    merged, removed = dd([a, b])
    assert removed == 0 and len(merged) == 2
    cancelled, _ = apply_cancellations(
        [b], [Cancellation(kind="abgesagt", title="Plenum", evidence="x")], post("kanal_b"), T0
    )
    merged, removed = dd([*cancelled, event("kanal_c", 3)])
    assert removed == 0 and len(merged) == 2


# --- Dedupe v2: Paare aus dem Feed vom 3.12. -----------------------------------

LATER = T0 + timedelta(hours=3)

# (Kanal, Post-IDs, Datum, Uhrzeit, Titel/Ort des ersten Posts, Titel/Ort des zweiten Posts,
#  RRULE des zweiten Posts)
FEED_PAIRS = [
    pytest.param(
        "beispielkanal_politik", (672, 673), date(2026, 11, 19), time(19, 0),
        ("Vortrag: Die Volksgemeinschaft", "AK44"),
        ("Vortrag Volksgemeinschaft und Ausgrenzung", "AK44 Gießen"),
        None, id="vortrag_volksgemeinschaft",
    ),
    pytest.param(
        "beispielkanal_kueche", (1143, 1148), date(2026, 11, 24), time(19, 0),
        ("Forró", "Küche, Beispielweg 2"),
        ("Forró Tanzabend", "Küche"),
        None, id="forro_24_11",
    ),
    pytest.param(
        "beispielkanal_politik", (676, 677), date(2026, 11, 25), time(16, 0),
        ("Lesekreis", "Infoladen, Beispielstraße 5"),
        ("Lesekreis Kapital", "Infoladen, Beispielstr. 5, 35390 Gießen"),
        "FREQ=MONTHLY;BYDAY=2WE,4WE", id="lesekreis_rrule",
    ),
    pytest.param(
        "beispielkanal_kueche", (1140, 1150), date(2026, 11, 25), time(17, 30),
        ("Offenes Plenum", "Küche"),
        ("Plenum der Küche (offen für alle)", None),
        None, id="offenes_plenum",
    ),
    pytest.param(
        "beispielkanal_politik", (678, 679), date(2026, 11, 26), time(19, 30),
        # ERFUNDEN (ersetzt den echten Termin vom 26.11.).
        ("Erzählabend", "Café Beispiel"),
        ("Erzählabend im Café", "Café Beispiel, Beispiel Straße 1"),
        None, id="erzaehlabend",
    ),
    pytest.param(
        "beispielkanal_kueche", (1154, 1158), date(2026, 12, 4), time(18, 0),
        ("Bachata Workshop", "Küche"),
        ("Bachata-Workshop für Anfänger*innen", "Küche Gießen"),
        None, id="bachata_workshop",
    ),
    pytest.param(
        "beispielkanal_kueche", (1143, 1157), date(2026, 12, 8), time(19, 0),
        ("Forró", "Küche"),
        ("Forró – Tanz und Musik", "Küche, Beispielweg 2, Gießen"),
        None, id="forro_08_12",
    ),
]  # fmt: skip


@pytest.mark.parametrize(("source", "ids", "day", "start", "first", "second", "rrule"), FEED_PAIRS)
def test_feed_pairs_from_december_are_merged(source, ids, day, start, first, second, rrule):
    a = event(source, ids[0], title=first[0], location=first[1], day=day, start=start)
    b = event(
        source,
        ids[1],
        title=second[0],
        location=second[1],
        day=day,
        start=start,
        rrule=rrule,
        extracted_at=LATER,
    )
    merged, removed = dd([a, b])  # ohne LLM: diese Paare sind keine Grenzfälle
    assert removed == 1
    (only,) = merged
    assert only.uid == a.uid  # UID des ältesten
    assert set(only.permalinks) == {a.permalink, b.permalink}
    if rrule:
        assert only.rrule == rrule  # RRULE gewinnt gegen das Einzelvorkommen


def test_same_place_same_day_different_times_are_not_merged():
    workshop = event("beispielkanal_kueche", 1154, title="Bachata Workshop", location="Küche",
                     day=date(2026, 12, 4), start=time(18, 0))  # fmt: skip
    party = event("beispielkanal_kueche", 1155, title="Bachata Party", location="Küche",
                  day=date(2026, 12, 4), start=time(19, 0))  # fmt: skip
    merged, removed = dd([workshop, party])
    assert removed == 0 and len(merged) == 2


def test_cross_source_merge_and_missing_time_matches_same_date():
    a = event("beispielkanal_kueche", 1, title="Soli-Konzert", location="AK44", start=time(20, 0))
    b = event("beispielkanal_politik", 2, title="Solikonzert", location=None, start=None,
              extracted_at=LATER)  # fmt: skip
    (only,), removed = dd([a, b])
    assert removed == 1
    assert only.source_ids == ["beispielkanal_kueche", "beispielkanal_politik"]
    assert only.start_time == time(20, 0)  # Event mit Uhrzeit liefert den Inhalt


def test_events_of_the_same_post_are_never_merged():
    a = event("kanal_a", 5, title="Lesung", index=0)
    b = event("kanal_a", 5, title="Lesung", index=1)
    _, removed = dd([a, b])
    assert removed == 0


def test_longer_description_wins_and_rrule_beats_single_occurrence():
    single = event("kanal_a", 1, title="Lesekreis", description="Lesekreis.")
    series = event("kanal_a", 2, title="Lesekreis", rrule="FREQ=WEEKLY;BYDAY=WE",
                   description="Kurz", extracted_at=LATER)  # fmt: skip
    longer = event("kanal_b", 3, title="Lesekreis", extracted_at=LATER + timedelta(1),
                   description="Wir lesen gemeinsam Kapitel 3, neue Leute willkommen.")  # fmt: skip
    (only,), _ = dd([single, series, longer])
    assert only.rrule == "FREQ=WEEKLY;BYDAY=WE"
    assert only.permalink == series.permalink
    assert only.description == longer.description
    assert only.uid == single.uid


def test_title_similarity_and_location_rules():
    assert title_similarity("Offenes Plenum", "Plenum") == 1.0  # enthalten
    assert title_similarity("Forró Tanzabend", "Forró Workshop") == 0.5  # Grenzfall
    assert title_similarity("Kleidertausch", "Lesekreis") == 0.0
    assert title_similarity("Workshop", "Tanzworkshop") == 1.0  # Kompositum
    assert locations_match("Beispielstraße 1, 35390 Gießen", "Beispielstr. 1")
    assert locations_match("Beispiel Straße 1", "Beispielstr. 1")
    assert locations_match("AK44", "AK44 Gießen")
    assert locations_match(None, "Bahnhof")  # fehlender Ort passt
    assert not locations_match("Bahnhof", "Marktplatz")
    assert not locations_match("Küche", "Küchenstudio")  # ganze Wörter


# --- Dedupe v2.1: Paare, die v2 im echten Feed noch verfehlte ---------------------
# Titel und Orte wörtlich aus dem öffentlichen Feed (Veranstaltungsangaben, keine Personendaten),
# außer dem als ERFUNDEN markierten Fall 4. Die Kanal-IDs sind erfunden (beispielkanal_*).

KUECHE = "Kü-Ché, Grünberger Str. 22, 35390 Gießen"
REAL_PAIRS = [
    pytest.param(
        "beispielkanal_kueche", date(2026, 11, 25), (time(17, 30), None),
        ("Offenes Plenum Kü-Ché", KUECHE),
        ("Offenes Plenum im Kü-Ché",
         "Kü-Ché Café auf Spendenbasis, Grünberger Str. 22, 35390 Gießen"),
        None, False, id="1_offenes_plenum",
    ),
    pytest.param(
        "beispielkanal_kueche", date(2026, 12, 8), (time(19, 0), time(22, 0)),
        ("Forró Tanzparty", KUECHE),
        ("Forró Workshop und DJ Set (Jahresabschluss)", KUECHE),
        None, True, id="2_forro_jahresabschluss",
    ),
    pytest.param(
        "beispielkanal_politik", date(2026, 11, 25), (time(16, 0), time(18, 0)),
        ("Antifaschistischer Lesekreis", "Goethestraße 55 (hinter Uni Hauptgebäude)"),
        ("Lesekreis: Faschismus in Geschichte und Gegenwart",
         "QFFR (queer feministisches Frauen-Referat), Goethestraße 55, hinter dem "
         "Unihauptgebäude"),
        "FREQ=MONTHLY;BYDAY=2WE,4WE", False, id="3_lesekreis_rrule",
    ),
    # ERFUNDEN (ersetzt einen echten Fall mit derselben Eigenheit): Straße einmal zusammen-
    # geschrieben und abgekürzt ("…str. 22"), einmal getrennt und ausgeschrieben ("… Straße 22").
    pytest.param(
        "beispielkanal_politik", date(2026, 11, 26), (time(19, 30), None),
        ("Nachbarschaftsvernetzung (offener Erzählabend)",
         "Nachbarschaftsraum, Lindenhoferstr. 22, Gießen"),
        ("Erzählabend (für alle Generationen)", "Nachbarschaftsraum, Lindenhofer Straße 22"),
        None, True, id="4_erzaehlabend",
    ),
]  # fmt: skip


@pytest.mark.parametrize(
    ("source", "day", "times", "first", "second", "rrule", "needs_llm"), REAL_PAIRS
)
def test_real_feed_pairs_are_merged(source, day, times, first, second, rrule, needs_llm):
    start, end = times
    a = event(source, 1, title=first[0], location=first[1], day=day, start=start)
    b = event(source, 2, title=second[0], location=second[1], day=day, start=start,
              rrule=rrule, extracted_at=LATER)  # fmt: skip
    a, b = (e.model_copy(update={"end_time": end}) for e in (a, b))
    assert locations_match(a.location, b.location)
    asked = []

    def judge(x, y):
        asked.append((x.uid, y.uid))
        return True

    result = dedupe([a, b], judge=judge)
    assert result.merged == 1
    assert len(asked) == (1 if needs_llm else 0)
    if needs_llm:
        assert result.decisions == {pair_key(a, b): True}
        assert dedupe([a, b]).merged == 0  # ohne LLM-Antwort getrennt
    (only,) = result.events
    assert only.uid == a.uid
    assert set(only.permalinks) == {a.permalink, b.permalink}
    if rrule:
        assert only.rrule == rrule
        assert only.title == second[0]


def test_real_negative_bachata_workshop_and_party_stay_separate():
    workshop = event("beispielkanal_kueche", 1, title="Bachata Workshop", location=KUECHE,
                     day=date(2026, 12, 4), start=time(18, 0))  # fmt: skip
    party = event("beispielkanal_kueche", 2, title="Salsa/Bachata-Party", location=KUECHE,
                  day=date(2026, 12, 4), start=time(19, 0), extracted_at=LATER)  # fmt: skip
    result = dedupe([workshop, party], judge=lambda x, y: pytest.fail("gefragt"))
    assert result.merged == 0 and len(result.events) == 2


def test_address_key_ignores_street_spelling_and_extras():
    assert address_key(KUECHE) == "gruenberger22"
    assert address_key("Anschlussverwendung, Grünbergerstr. 22, Gießen") == "gruenberger22"
    assert address_key("Anschlussverwendung, Grünberger Straße 22") == "gruenberger22"
    assert address_key("Goethestraße 55 (hinter Uni Hauptgebäude)") == "goethe55"
    assert address_key("Beispielweg 2") == "beispielweg2"
    assert address_key("AK44") is None
    assert address_key(None) is None
    assert not locations_match("Grünberger Str. 22", "Grünberger Str. 24")
    assert not locations_match("Café Beispiel, Goethestraße 55", "Café Beispiel, Beispielstr. 1")
    assert locations_match("Kü-Ché", KUECHE)  # nur einer mit Adresse: Ortsname reicht


def test_title_similarity_uses_word_stems():
    assert title_similarity(
        "Antifaschistischer Lesekreis", "Lesekreis: Faschismus in Geschichte und Gegenwart"
    ) == 1.0  # fmt: skip
    assert title_similarity("Tanzparty", "Tanzworkshop") == 0.0


def test_same_source_same_time_asks_even_for_different_titles():
    common = dict(location=KUECHE, start=time(19, 0))
    a = event("beispielkanal_kueche", 1, title="Kleidertausch", **common)
    b = event("beispielkanal_kueche", 2, title="Lesekreis", extracted_at=LATER, **common)
    asked = []
    result = dedupe([a, b], judge=lambda x, y: asked.append(1) or False)
    assert asked == [1] and result.merged == 0 and result.decisions == {pair_key(a, b): False}
    again = dedupe([a, b], judge=lambda x, y: pytest.fail("erneut"), decisions=result.decisions)
    assert again.asked == 0

    never = lambda x, y: pytest.fail("gefragt")  # noqa: E731
    other_source = event(
        "beispielkanal_politik", 3, title="Lesekreis", extracted_at=LATER, **common
    )
    assert dedupe([a, other_source], judge=never).merged == 0  # über Quellen: Titelbedingung
    no_time = event("beispielkanal_kueche", 4, title="Lesekreis", location=KUECHE, start=None)
    assert dedupe([a, no_time], judge=never).merged == 0  # Uhrzeit muss bei beiden stehen
    elsewhere = event("beispielkanal_kueche", 5, title="Lesekreis", location="Goethestraße 55",
                      start=time(19, 0))  # fmt: skip
    assert dedupe([a, elsewhere], judge=never).merged == 0  # Ort muss passen


def test_rrule_event_wins_merge_even_against_better_status():
    single = event("kanal_a", 1, title="Lesekreis")
    series = event("kanal_a", 2, title="Lesekreis", rrule="FREQ=WEEKLY;BYDAY=WE",
                   status=Status.UNSICHER, extracted_at=LATER)  # fmt: skip
    (only,), _ = dd([single, series])
    assert only.rrule == "FREQ=WEEKLY;BYDAY=WE"
    assert only.permalink == series.permalink
    assert only.uid == single.uid


BORDER_A = dict(title="Forró Tanzabend", location="Küche")
BORDER_B = dict(title="Forró Workshop", location="Küche", extracted_at=LATER)


def test_borderline_pair_asks_judge_once_and_remembers_answer():
    a, b = (
        event("beispielkanal_kueche", 1, **BORDER_A),
        event("beispielkanal_kueche", 2, **BORDER_B),
    )
    asked = []

    def judge(x, y):
        asked.append((x.title, y.title))
        return True

    result = dedupe([a, b], judge=judge)
    assert result.merged == 1 and result.asked == 1
    assert result.decisions == {pair_key(a, b): True}
    assert len(asked) == 1

    # Nein wird gemerkt: der nächste Lauf fragt nicht erneut und führt nicht zusammen.
    no = dedupe([a, b], judge=lambda x, y: False)
    assert no.merged == 0 and no.decisions == {pair_key(a, b): False}
    again = dedupe([a, b], judge=lambda x, y: pytest.fail("erneut gefragt"), decisions=no.decisions)
    assert again.merged == 0 and again.asked == 0


def test_borderline_without_judge_stays_separate_and_llm_error_is_not_remembered():
    a, b = (
        event("beispielkanal_kueche", 1, **BORDER_A),
        event("beispielkanal_kueche", 2, **BORDER_B),
    )
    assert dedupe([a, b]).merged == 0

    def broken(x, y):
        raise LLMError("kaputt")

    result = dedupe([a, b], judge=broken)
    assert result.merged == 0 and result.llm_errors == 1 and result.decisions == {}


def test_clearly_different_titles_are_never_asked():
    a = event("kanal_a", 1, title="Kleidertausch", location="Küche")
    b = event("kanal_b", 2, title="Lesekreis", location="Küche")
    assert dedupe([a, b], judge=lambda x, y: pytest.fail("gefragt")).merged == 0
    assert config.DEDUPE_TITLE_BORDERLINE < config.DEDUPE_TITLE_SIMILAR


def test_prune_decisions_drops_vanished_uids():
    a, b = event("kanal_a", 1), event("kanal_b", 2, title="Plenum offen")
    decisions = {pair_key(a, b): False, "x@gi-kalender|y@gi-kalender": True}
    assert prune_decisions(decisions, [a, b]) == {pair_key(a, b): False}


# --- Post abkoppeln (gelöscht/bearbeitet) -------------------------------------


def test_detach_single_source_event_removes_it():
    a = event("kanal_a", 1)
    kept, removed = detach_post([a], a.post_key)
    assert kept == [] and removed == [a]


def test_detach_primary_of_merged_event_promotes_next_source_with_own_uid():
    a = event("kanal_a", 1)  # ältestes: UID und Inhalt
    b = event("kanal_b", 2, extracted_at=LATER)
    (merged,), _ = dd([a, b])
    assert merged.uid == a.uid
    (kept,), removed = detach_post([merged], a.post_key)
    assert removed == []
    assert kept.permalink == b.permalink and kept.post_key == b.post_key
    assert kept.more_sources == []
    assert kept.uid == b.uid  # a's UID wird frei für eine erneute Extraktion von a
    assert kept.source_ids == ["kanal_b"]


def test_detach_secondary_source_keeps_uid():
    a, b = event("kanal_a", 1), event("kanal_b", 2, extracted_at=LATER)
    (merged,), _ = dd([a, b])
    (kept,), _ = detach_post([merged], b.post_key)
    assert kept.uid == a.uid and kept.permalinks == [a.permalink]


# --- Absagen -----------------------------------------------------------------


def test_titles_match_on_shared_word_and_compounds():
    assert titles_match("Filmvorführung", "Open-Air-Filmvorführung: Urgewald")
    assert titles_match("Filmvorführung", "Kinofilmvorführung")
    assert titles_match("Kino", "Open Air Kino")
    assert titles_match("Kino", "Kinofilm") is False  # zu kurz für ein Kompositum
    assert titles_match("Das Event", "Das Treffen") is False  # nur Füllwörter
    assert titles_match("Lesekreis", "Kinofilm: Urgewald") is False


def cancel(title="Plenum", original=None, kind="abgesagt"):
    return Cancellation(kind=kind, title=title, original_date=original, evidence="fällt aus")


def test_cancellation_with_date_marks_matching_earlier_event():
    target = event("kanal_a", 5)
    other_day = event("kanal_a", 6, day=date(2026, 12, 10))
    events, n = apply_cancellations(
        [target, other_day], [cancel(original=date(2026, 12, 3))], post(), T0
    )
    assert n == 1
    assert events[0].cancelled is not None
    assert events[0].cancelled.kind == "abgesagt"
    assert events[0].cancelled.permalink == "https://t.me/kanal_a/9"
    assert events[0].cancelled.at == T0
    assert events[1].cancelled is None


def test_cancellation_only_affects_earlier_posts_of_the_same_source():
    other_source = event("kanal_b", 5)
    later_post = event("kanal_a", 12)
    same_post = event("kanal_a", 9)
    _, n = apply_cancellations(
        [other_source, later_post, same_post], [cancel(original=date(2026, 12, 3))], post(), T0
    )
    assert n == 0


def test_cancellation_reaches_merged_event_via_secondary_source():
    merged, _ = dd([event("kanal_b", 5), event("kanal_a", 6, extracted_at=T0 + timedelta(1))])
    events, n = apply_cancellations(merged, [cancel()], post("kanal_a", 9), T0)
    assert n == 1 and events[0].cancelled is not None


def test_cancellation_without_date_needs_a_unique_upcoming_event():
    upcoming = event("kanal_a", 5)
    assert find_cancelled([upcoming], cancel(), post()) == [upcoming]
    second = event("kanal_a", 6, day=date(2026, 12, 10))
    assert find_cancelled([upcoming, second], cancel(), post()) == []  # mehrdeutig
    past = event("kanal_a", 4, day=date(2026, 10, 1))
    assert find_cancelled([past], cancel(), post()) == []


def test_cancellation_with_unrelated_title_does_nothing():
    _, n = apply_cancellations([event("kanal_a", 5)], [cancel("Kleidertausch")], post(), T0)
    assert n == 0


def test_already_cancelled_event_keeps_first_cancellation():
    events, _ = apply_cancellations([event("kanal_a", 5)], [cancel()], post("kanal_a", 8), T0)
    later = T0 + timedelta(days=1)
    events, n = apply_cancellations(events, [cancel(kind="verschoben")], post(), later)
    assert n == 0
    assert events[0].cancelled.kind == "abgesagt"
    assert events[0].cancelled.at == T0
