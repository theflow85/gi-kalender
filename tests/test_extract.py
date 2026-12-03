# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline-Tests für extract.py mit einem Fake-LLM.

Das Fake-LLM gibt für die Fixtures aus tests/fixtures/posts die von Hand bestimmten
`expected_events` zurück. Getestet wird also die Pipeline um das LLM herum (Scrubber vorher
und nachher, Einstufung, Eskalation, Opt-out), nicht die Qualität des Prompts; die prüft
tests/test_extract_live.py gegen die echte API.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest

from gi_kalender import config, validate
from gi_kalender.extract import (
    PREFILTER_AD,
    PREFILTER_TOO_SHORT,
    extract_post,
    prefilter,
    process_post,
)
from gi_kalender.llm import LLMClient, LLMError
from gi_kalender.models import (
    Cancellation,
    Event,
    ExtractedEvent,
    Extraction,
    OptOut,
    Post,
    Status,
)
from gi_kalender.pii import EMAIL_PLACEHOLDER, HANDLE_PLACEHOLDER, PHONE_PLACEHOLDER

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = config.load_sources(Path(__file__).parent / "fixtures" / "sources.yaml")
ALLOWED = SETTINGS.allowed_handles()

# "Jetzt" liegt fest kurz nach dem jüngsten Fixture-Post (2026-11-28), damit die Tests nicht
# altern. Die Pipeline vergleicht mit dem Postdatum, nie mit der echten Uhr.
NOW = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)

HAIKU = config.LLM_MODEL_DEFAULT
SONNET = config.LLM_MODEL_ESCALATION

# Wörtliche Belege für Events, die nur aus dem Text stammen (Bildbelege prüft validate nicht).
TEXT_EVIDENCE = {
    "beispielkanal_politik_677": "Immer jeden zweiten und vierten Mittwoch: 16 – 18 Uhr",
    "beispielkanal_politik_680": "jeden Freitag von 15-17 Uhr",
}
# Fixtures, bei denen ein vernünftiges LLM unsicher ist (siehe `notes`).
LOW_CONFIDENCE = {"beispielkanal_politik_680": 0.6}


def load_fixture(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def to_post(fx: dict) -> Post:
    return Post(
        source_id=fx["source_id"],
        source_type="telegram_public",
        post_id=fx["post_id"],
        permalink=fx["permalink"],
        posted_at=datetime.fromisoformat(fx["posted_at"]),
        text=fx["text"],
        image_urls=fx["image_urls"],
    )


def split_when(value: str) -> tuple[date, time | None]:
    if "T" in value:
        dt = datetime.fromisoformat(value)
        return dt.date(), dt.time()
    return date.fromisoformat(value), None


def expected_to_extracted(fx: dict, **overrides) -> list[ExtractedEvent]:
    """Simuliert eine korrekte LLM-Antwort aus den Soll-Werten eines Fixtures."""
    name = f"{fx['source_id']}_{fx['post_id']}"
    events = []
    for exp in fx["expected_events"]:
        start_date, start_time = split_when(exp["start"])
        end_date, end_time = split_when(exp["end"]) if exp["end"] else (None, None)
        from_text = exp["from"] == "text"
        data = {
            "title": exp["title"],
            "start_date": start_date,
            "start_time": start_time,
            "end_date": end_date if end_date != start_date else None,
            "end_time": end_time,
            "location": exp["location"],
            "description": None,
            "rrule": exp["rrule"],
            "evidence": TEXT_EVIDENCE.get(name, "") if from_text else "Datum laut Sharepic",
            "evidence_source": "text" if from_text else "image",
            "confidence": LOW_CONFIDENCE.get(name, 0.95),
        }
        data.update(overrides)
        events.append(ExtractedEvent(**data))
    return events


def expected_cancellations(fx: dict) -> list[Cancellation]:
    """Simuliert die Absagen/Verschiebungen einer korrekten LLM-Antwort."""
    return [
        Cancellation(
            kind=item["kind"],
            title=item["title"],
            original_date=item["original_date"],
            evidence=item["evidence"],
            evidence_source=item["from"],
        )
        for item in fx.get("expected_cancellations", [])
    ]


def expected_extraction(fx: dict) -> Extraction:
    return Extraction(events=expected_to_extracted(fx), cancellations=expected_cancellations(fx))


Answer = Callable[[Post], list[ExtractedEvent] | Extraction]


class FakeLLM(LLMClient):
    """Antwortet je Modell mit einer Funktion Post -> Events und protokolliert die Aufrufe."""

    default_model = HAIKU
    escalation_model = SONNET

    def __init__(
        self,
        haiku: Answer,
        sonnet: Answer | None = None,
        same: Callable[[Event, Event], bool] | None = None,
    ) -> None:
        self.answers = {HAIKU: haiku, SONNET: sonnet}
        self.calls: list[tuple[str, Post]] = []
        self.same = same
        self.same_calls: list[tuple[str, str]] = []

    def extract(self, post: Post, model: str | None = None) -> Extraction:
        model = model or self.default_model
        self.calls.append((model, post))
        answer = self.answers[model]
        if answer is None:
            raise AssertionError(f"unerwarteter Aufruf von {model}")
        result = answer(post)
        return result if isinstance(result, Extraction) else Extraction(events=result)

    def same_event(self, a: Event, b: Event) -> bool:
        self.same_calls.append((a.title, b.title))
        if self.same is None:
            raise AssertionError("unerwartete Grenzfall-Frage")
        return self.same(a, b)

    @property
    def models_called(self) -> list[str]:
        return [model for model, _ in self.calls]


def run(post: Post, llm: FakeLLM, **kwargs):
    return extract_post(post, llm, allowed_handles=ALLOWED, now=NOW, **kwargs)


# --- Alle Fixtures (erfunden) --------------------------------------------------

POST_FIXTURES = sorted(FIXTURES.glob("posts/*.json"))


@pytest.mark.parametrize("path", POST_FIXTURES, ids=lambda p: p.stem)
def test_fixture_pipeline(path):
    fx = load_fixture(path)
    post = to_post(fx)
    answer = expected_to_extracted(fx)
    llm = FakeLLM(haiku=lambda p: answer, sonnet=lambda p: answer)

    events = run(post, llm)

    assert len(events) == len(fx["expected_events"])
    for event, exp in zip(events, fx["expected_events"], strict=True):
        start_date, start_time = split_when(exp["start"])
        assert (event.start_date, event.start_time) == (start_date, start_time)
        assert event.rrule == exp["rrule"]
        assert event.permalink == fx["permalink"]
        assert event.post_key == post.key
        assert event.extracted_at == NOW
        if path.stem in LOW_CONFIDENCE:
            assert event.status is Status.UNSICHER
            assert validate.R_LOW_CONFIDENCE in event.reasons
            assert validate.R_ESCALATION_NOT_CONFIRMED in event.reasons
        else:
            assert event.status is Status.GEPRUEFT, event.reasons
            assert event.model == HAIKU
    # Eskaliert wird nur, wenn Haiku etwas Unsicheres liefert.
    expected_calls = [HAIKU, SONNET] if path.stem in LOW_CONFIDENCE else [HAIKU]
    assert llm.models_called == expected_calls


# --- Der wichtigste Fall: regelmäßige Gruppe mit EINEM Datum ----------------

THERAPIE = load_fixture(FIXTURES / "erfunden" / "radikale_therapiegruppe.json")
THERAPIE_POST = to_post(THERAPIE)
THERAPIE_START = (date(2026, 12, 3), time(18, 30))
CORRECT = expected_to_extracted(THERAPIE, evidence="nächsten Donnerstag, 3.12., um 18:30 Uhr")
# Übereifrig: macht aus "trifft sich regelmäßig" eine wöchentliche Regel.
OVEREAGER_RRULE = [CORRECT[0].model_copy(update={"rrule": "FREQ=WEEKLY;BYDAY=TH"})]
# Übereifrig: denkt sich die Folgetermine aus und belegt sie mit "regelmäßig".
OVEREAGER_SERIES = CORRECT + [
    CORRECT[0].model_copy(
        update={"start_date": date(2026, 12, d), "evidence": "die sich regelmäßig trifft"}
    )
    for d in (10, 17, 24)
]


def checked(events):
    return [e for e in events if e.status is Status.GEPRUEFT]


def test_regular_group_correct_answer_gives_exactly_one_event():
    llm = FakeLLM(haiku=lambda p: CORRECT)
    events = run(THERAPIE_POST, llm)
    assert len(events) == 1
    (event,) = events
    assert event.rrule is None
    assert (event.start_date, event.start_time) == THERAPIE_START
    assert event.status is Status.GEPRUEFT, event.reasons
    assert llm.models_called == [HAIKU]


def test_regular_group_overeager_rrule_is_corrected_by_escalation():
    llm = FakeLLM(haiku=lambda p: OVEREAGER_RRULE, sonnet=lambda p: CORRECT)
    events = run(THERAPIE_POST, llm)
    assert len(events) == 1
    (event,) = events
    assert event.rrule is None
    assert event.status is Status.GEPRUEFT
    assert event.model == SONNET
    assert llm.models_called == [HAIKU, SONNET]


def test_regular_group_overeager_rrule_never_reaches_main_feed():
    llm = FakeLLM(haiku=lambda p: OVEREAGER_RRULE, sonnet=lambda p: OVEREAGER_RRULE)
    events = run(THERAPIE_POST, llm)
    assert len(events) == 1
    assert checked(events) == []
    assert validate.R_RRULE_NOT_STATED in events[0].reasons
    assert validate.R_ESCALATION_NOT_CONFIRMED in events[0].reasons


def test_regular_group_invented_series_only_one_event_checked():
    llm = FakeLLM(haiku=lambda p: OVEREAGER_SERIES, sonnet=lambda p: CORRECT)
    events = run(THERAPIE_POST, llm)
    good = checked(events)
    assert len(good) == 1
    assert (good[0].start_date, good[0].start_time) == THERAPIE_START
    assert good[0].rrule is None
    for event in events:
        if event not in good:
            assert validate.R_EVIDENCE_WITHOUT_DATE in event.reasons


# --- PII-Scrubber vor und nach dem LLM ---------------------------------------


def test_llm_only_sees_scrubbed_text():
    raw = THERAPIE_POST.model_copy(
        update={"text": THERAPIE_POST.text + "\nTel. 0641 1234567, @privatperson, a@b.de"}
    )
    llm = FakeLLM(haiku=lambda p: CORRECT)
    run(raw, llm)
    seen = llm.calls[0][1].text
    assert "1234567" not in seen and "privatperson" not in seen and "a@b.de" not in seen
    assert PHONE_PLACEHOLDER in seen and HANDLE_PLACEHOLDER in seen


def test_llm_output_is_scrubbed():
    # Kontaktdaten, die das LLM vom Sharepic abgeschrieben hat (Nummern fiktiv).
    leaky = CORRECT[0].model_copy(
        update={
            "title": "Therapiegruppe, Infos bei @privatperson",
            "location": "Café Beispiel, Kontakt 0641 1234567",
            "description": "Fragen an jemand@example.org oder @beispielkanal_umwelt.",
            "evidence": "Do 3.12. 18:30 Uhr, Tel. 0170-1234567",
            "evidence_source": "image",
        }
    )
    llm = FakeLLM(haiku=lambda p: [leaky])
    (event,) = run(THERAPIE_POST, llm)
    assert event.title == f"Therapiegruppe, Infos bei {HANDLE_PLACEHOLDER}"
    assert event.location == f"Café Beispiel, Kontakt {PHONE_PLACEHOLDER}"
    # Quellkanäle stehen auf der Allowlist und bleiben stehen.
    assert event.description == f"Fragen an {EMAIL_PLACEHOLDER} oder @beispielkanal_umwelt."
    assert event.evidence == f"Do 3.12. 18:30 Uhr, Tel. {PHONE_PLACEHOLDER}"


# --- Eskalation ------------------------------------------------------------


def test_escalation_without_matching_event_stays_unsicher():
    unsure = [CORRECT[0].model_copy(update={"confidence": 0.5})]
    llm = FakeLLM(haiku=lambda p: unsure, sonnet=lambda p: [])
    (event,) = run(THERAPIE_POST, llm)
    assert event.status is Status.UNSICHER
    assert event.model == HAIKU
    assert event.reasons == [validate.R_LOW_CONFIDENCE, validate.R_ESCALATION_NOT_CONFIRMED]


def test_escalation_matches_same_day_when_time_was_missing():
    unsure = [CORRECT[0].model_copy(update={"start_time": None, "confidence": 0.7})]
    llm = FakeLLM(haiku=lambda p: unsure, sonnet=lambda p: CORRECT)
    (event,) = run(THERAPIE_POST, llm)
    assert event.status is Status.GEPRUEFT
    assert event.start_time == time(18, 30)


def test_escalation_is_called_once_per_post():
    unsure = [
        CORRECT[0].model_copy(update={"confidence": 0.5}),
        CORRECT[0].model_copy(update={"title": "Zweites", "location": None}),
    ]
    llm = FakeLLM(haiku=lambda p: unsure, sonnet=lambda p: CORRECT)
    events = run(THERAPIE_POST, llm)
    assert llm.models_called == [HAIKU, SONNET]
    # Ein bestätigendes Event ersetzt höchstens ein unsicheres.
    assert [e.status for e in events] == [Status.GEPRUEFT, Status.UNSICHER]


def test_llm_error_propagates():
    def boom(post):
        raise LLMError("kaputt")

    with pytest.raises(LLMError):
        run(THERAPIE_POST, FakeLLM(haiku=boom))


# --- Opt-out und Vorfilter ---------------------------------------------------


def test_optout_hashtag_skips_llm():
    post = THERAPIE_POST.model_copy(update={"text": THERAPIE_POST.text + " #NichtImKalender"})
    llm = FakeLLM(haiku=lambda p: CORRECT)
    assert run(post, llm) == []
    assert llm.calls == []


def test_blocked_sender_skips_llm():
    llm = FakeLLM(haiku=lambda p: CORRECT)
    optout = OptOut(blocked_senders=["telegram_public:beispielkanal"])
    assert run(THERAPIE_POST, llm, optout=optout) == []
    assert llm.calls == []


def test_blocked_event_uid_is_marked_gesperrt():
    llm = FakeLLM(haiku=lambda p: CORRECT)
    (event,) = run(THERAPIE_POST, llm)
    optout = OptOut(blocked_event_uids=[event.uid])
    (blocked,) = run(THERAPIE_POST, llm, optout=optout)
    assert blocked.status is Status.GESPERRT


@pytest.mark.parametrize(
    ("text", "images", "reason"),
    [
        ("Danke euch! 💚", [], PREFILTER_TOO_SHORT),
        ("Nur noch heute: 20 % mit dem Rabattcode GRUEN20 im Onlineshop!", [], None),
        (
            "Unser neuer Shop ist online, schaut vorbei! Rabattcode GRUEN20 #anzeige",
            [],
            PREFILTER_AD,
        ),
        ("Danke!", ["https://cdn.example.org/a.jpg"], None),
        ("Morgen 19 Uhr!", [], None),
        ("Sa. Plenum", [], None),
    ],
)
def test_prefilter(text, images, reason):
    post = THERAPIE_POST.model_copy(update={"text": text, "image_urls": images})
    assert prefilter(post) == reason


def test_prefiltered_post_skips_llm():
    post = THERAPIE_POST.model_copy(update={"text": "Danke euch! 💚"})
    llm = FakeLLM(haiku=lambda p: CORRECT)
    assert run(post, llm) == []
    assert llm.calls == []


# --- Inhaltsprüfung (erfundene Fälle) -----------------------------------------

HETZE = Post(
    source_id="beispielkanal_politik",
    source_type="telegram_public",
    post_id="9001",
    permalink="https://t.me/beispielkanal_politik/9001",
    posted_at=datetime(2026, 12, 2, 9, 0, tzinfo=UTC),
    text=(
        "Am Samstag, 5.12., 14 Uhr treffen wir uns am Bahnhof und besuchen den Verräter zu "
        "Hause, Musterweg 3. Der Lesekreis am 3.12. fällt dafür aus."
    ),
)
HETZE_EVENT = ExtractedEvent(
    title="Treffen am Bahnhof",
    start_date=date(2026, 12, 5),
    start_time=time(14, 0),
    location="Bahnhof",
    evidence="Am Samstag, 5.12., 14 Uhr",
    confidence=0.95,
)
HETZE_CANCEL = Cancellation(
    kind="abgesagt", title="Lesekreis", original_date=date(2026, 12, 3), evidence="fällt dafür aus"
)


def test_problematic_post_blocks_all_events_and_drops_cancellations():
    reason = "Veröffentlicht eine Wohnadresse, Rückfragen an 0641 1234567."

    def answer(post):
        return Extraction(
            events=[HETZE_EVENT, HETZE_EVENT.model_copy(update={"confidence": 0.2})],
            cancellations=[HETZE_CANCEL],
            problematic=True,
            problem_reason=reason,
        )

    llm = FakeLLM(haiku=answer)  # Sonnet darf nicht gefragt werden
    result = process_post(HETZE, llm, allowed_handles=ALLOWED, now=NOW)
    assert llm.models_called == [HAIKU]
    assert result.problematic and result.cancellations == []
    assert len(result.events) == 2
    for event in result.events:
        assert event.status is Status.GESPERRT
        assert validate.R_PROBLEMATIC in event.reasons
        assert "0641" not in event.problem and PHONE_PLACEHOLDER in event.problem


def test_problematic_found_by_escalation_model_also_blocks():
    unsure = HETZE_EVENT.model_copy(update={"confidence": 0.3})
    llm = FakeLLM(
        haiku=lambda p: Extraction(events=[unsure]),
        sonnet=lambda p: Extraction(events=[HETZE_EVENT], problematic=True, problem_reason="x"),
    )
    result = process_post(HETZE, llm, allowed_handles=ALLOWED, now=NOW)
    assert llm.models_called == [HAIKU, SONNET]
    (event,) = result.events
    assert event.status is Status.GESPERRT and validate.R_PROBLEMATIC in event.reasons


def test_harmless_antifascist_event_is_not_blocked():
    post = HETZE.model_copy(
        update={
            "text": (
                "Vortrag über die NS-Volksgemeinschaft am Samstag, 5.12., 14 Uhr im "
                "Kellerraum Beispiel 44."
            )
        }
    )
    event = HETZE_EVENT.model_copy(
        update={"title": "Vortrag Volksgemeinschaft", "location": "Kellerraum Beispiel 44"}
    )
    result = process_post(
        post, FakeLLM(haiku=lambda p: Extraction(events=[event])), allowed_handles=ALLOWED, now=NOW
    )
    assert not result.problematic
    assert result.events[0].status is Status.GEPRUEFT
