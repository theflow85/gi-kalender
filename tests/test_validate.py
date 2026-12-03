# SPDX-License-Identifier: AGPL-3.0-or-later
# Alle Beispieltexte sind erfunden.

from datetime import date, datetime, time

import pytest

from gi_kalender import validate as v
from gi_kalender.config import TIMEZONE
from gi_kalender.models import Event, ExtractedEvent, OptOut, Post, Status, make_uid

POST_TEXT = (
    "Offenes Treffen! Wir treffen uns regelmäßig – das nächste Mal am Dienstag, 1.12. "
    "um 19 Uhr im Café Beispiel, Beispielstraße 1."
)


def make_post(text: str = POST_TEXT, sender: str | None = None) -> Post:
    return Post(
        source_id="beispielkanal",
        source_type="telegram_public",
        post_id="42",
        permalink="https://t.me/beispielkanal/42",
        posted_at=datetime(2026, 11, 28, 10, 0, tzinfo=TIMEZONE),
        sender=sender,
        text=text,
    )


def make_event(post: Post | None = None, **overrides) -> Event:
    post = post or make_post()
    data = {
        "title": "Offenes Treffen",
        "start_date": date(2026, 12, 1),
        "start_time": time(19, 0),
        "location": "Café Beispiel, Beispielstraße 1",
        "evidence": "am Dienstag, 1.12. um 19 Uhr",
        "evidence_source": "text",
        "confidence": 0.95,
    }
    data.update(overrides)
    return Event.from_extracted(ExtractedEvent(**data), post, model="test")


def test_clean_event_is_geprueft():
    post = make_post()
    event = v.classify(make_event(post), post)
    assert event.status is Status.GEPRUEFT
    assert event.reasons == []


def test_event_links_to_source_post():
    event = make_event()
    assert event.permalink == "https://t.me/beispielkanal/42"
    assert event.uid.endswith("@gi-kalender")


def test_uid_is_stable():
    # Hash aus Quelle + Post-ID + Event-Index, unabhängig von Titel und Datum.
    assert make_event().uid == make_event().uid
    assert make_event().uid == make_event(title="Anderes Treffen").uid
    assert make_event().uid != make_uid(make_post().key, 1)


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"confidence": 0.5}, v.R_LOW_CONFIDENCE),
        ({"evidence": ""}, v.R_NO_EVIDENCE),
        ({"evidence": "am Mittwoch um 20 Uhr"}, v.R_EVIDENCE_NOT_IN_POST),
        ({"evidence": "im Café Beispiel"}, v.R_EVIDENCE_WITHOUT_DATE),
        ({"start_date": date(2026, 11, 20)}, v.R_BEFORE_POST),
        ({"start_date": date(2028, 6, 1)}, v.R_TOO_FAR_AHEAD),
        ({"end_date": date(2026, 11, 30)}, v.R_END_BEFORE_START),
        ({"end_time": time(18, 0)}, v.R_END_BEFORE_START),
        ({"end_date": date(2027, 1, 30)}, v.R_TOO_LONG),
        ({"location": None}, v.R_NO_LOCATION),
        ({"location": "  "}, v.R_NO_LOCATION),
        ({"title": "x"}, v.R_BAD_TITLE),
        ({"rrule": "FREQ=WEEKLY;BYDAY=TU"}, v.R_RRULE_NOT_STATED),
    ],
)
def test_rule_violations_make_event_unsicher(overrides, reason):
    post = make_post()
    event = v.classify(make_event(post, **overrides), post)
    assert event.status is Status.UNSICHER
    assert reason in event.reasons


def test_evidence_match_ignores_case_and_whitespace():
    post = make_post()
    event = v.classify(make_event(post, evidence="AM DIENSTAG,   1.12.\num 19 uhr"), post)
    assert v.R_EVIDENCE_NOT_IN_POST not in event.reasons


def test_image_evidence_is_not_matched_against_text():
    post = make_post(text="Kommt alle! Infos im Bild.")
    event = v.classify(make_event(post, evidence="Di 1.12. 19:00", evidence_source="image"), post)
    assert event.status is Status.GEPRUEFT


def test_rrule_allowed_when_post_states_rule():
    text = "Jeden Dienstag um 19 Uhr Plenum im Café Beispiel, Beispielstraße 1."
    post = make_post(text=text)
    event = v.classify(
        make_event(post, rrule="FREQ=WEEKLY;BYDAY=TU", evidence="Jeden Dienstag um 19 Uhr"), post
    )
    assert event.status is Status.GEPRUEFT, event.reasons


def test_invalid_rrule_is_flagged():
    text = "Jeden Dienstag um 19 Uhr Plenum im Café Beispiel."
    post = make_post(text=text)
    event = v.classify(
        make_event(post, rrule="BYDAY=TU", evidence="Jeden Dienstag um 19 Uhr"), post
    )
    assert v.R_BAD_RRULE in event.reasons


def test_regular_group_with_single_date_must_not_have_rrule():
    # "regelmäßig" allein ist keine ausdrückliche Regel.
    post = make_post()
    event = v.classify(make_event(post, rrule="FREQ=WEEKLY;BYDAY=TU"), post)
    assert v.R_RRULE_NOT_STATED in event.reasons


def test_all_day_event():
    post = make_post()
    event = v.classify(make_event(post, start_time=None), post)
    assert event.all_day
    assert event.status is Status.GEPRUEFT


# --- Opt-out ---------------------------------------------------------------


def test_hashtag_opt_out():
    post = make_post(text=POST_TEXT + " #NichtImKalender")
    assert v.post_opted_out(post, OptOut())


def test_sender_blocklist_by_source():
    assert v.post_opted_out(make_post(), OptOut(blocked_senders=["telegram_public:beispielkanal"]))


def test_sender_blocklist_by_sender():
    post = make_post(sender="Beispiel Person")
    assert v.post_opted_out(post, OptOut(blocked_senders=["beispiel person"]))


def test_post_not_opted_out_by_default():
    assert not v.post_opted_out(make_post(), OptOut())


def test_event_uid_blocklist():
    event = make_event()
    assert v.event_opted_out(event, OptOut(blocked_event_uids=[event.uid]))
    assert not v.event_opted_out(event, OptOut())


def test_event_blocked_via_any_of_its_sources():
    event = make_event()
    assert v.event_opted_out(event, OptOut(blocked_senders=["telegram_public:beispielkanal"]))
    assert not v.event_opted_out(event, OptOut(blocked_senders=["telegram_public:anderer"]))


def test_block_sets_status_and_reason_once():
    event = v.block(v.block(make_event(), v.R_SOURCE_DELETED), v.R_SOURCE_DELETED)
    assert event.status is Status.GESPERRT
    assert event.reasons.count(v.R_SOURCE_DELETED) == 1
