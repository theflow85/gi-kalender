# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline-Tests für llm/: Tool-Schema, Request-Aufbau, Antwortauswertung, Bilder."""

from __future__ import annotations

import base64
import io
from datetime import UTC, datetime
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from PIL import Image

from gi_kalender import config
from gi_kalender.llm import LLMError, load_prompt
from gi_kalender.llm.anthropic_client import (
    CANCELLATION_SCHEMA,
    SAME_EVENT_TOOL,
    SAME_EVENT_TOOL_NAME,
    TOOL,
    TOOL_NAME,
    AnthropicClient,
    build_same_event_content,
    build_user_content,
)
from gi_kalender.llm.images import ImageError, ImageLoader, PreparedImage, prepare
from gi_kalender.models import Cancellation, Event, ExtractedEvent, Extraction, Post

EVENT = {
    "title": "Offenes Treffen",
    "start_date": "2026-12-01",
    "start_time": "19:00",
    "end_date": None,
    "end_time": None,
    "location": "Café Beispiel, Beispielstraße 1",
    "description": None,
    "rrule": None,
    "evidence": "am Dienstag, 1.12. um 19 Uhr",
    "evidence_source": "text",
    "confidence": 0.95,
}


def make_post(image_urls: list[str] | None = None) -> Post:
    return Post(
        source_id="beispielkanal",
        source_type="telegram_public",
        post_id="42",
        permalink="https://t.me/beispielkanal/42",
        posted_at=datetime(2026, 11, 27, 17, 35, tzinfo=UTC),  # Fr 18:35 in Berlin
        text="Offenes Treffen am Dienstag, 1.12. um 19 Uhr im Café Beispiel.",
        image_urls=image_urls or [],
    )


def png_bytes(size: tuple[int, int] = (40, 30), fmt: str = "PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, format=fmt)
    return buf.getvalue()


# --- Schema und Prompt -----------------------------------------------------


def test_tool_schema_matches_extracted_event():
    schema = TOOL["input_schema"]["properties"]["events"]["items"]
    assert set(schema["properties"]) == set(ExtractedEvent.model_fields)
    assert set(schema["required"]) == set(ExtractedEvent.model_fields)
    assert schema["additionalProperties"] is False
    assert TOOL["input_schema"]["additionalProperties"] is False
    assert TOOL["strict"] is True
    assert schema["properties"]["evidence_source"]["enum"] == ["text", "image"]


def test_tool_schema_matches_cancellation():
    schema = TOOL["input_schema"]["properties"]["cancellations"]["items"]
    assert schema is CANCELLATION_SCHEMA
    assert set(schema["properties"]) == set(Cancellation.model_fields)
    assert set(schema["required"]) == set(Cancellation.model_fields)
    assert schema["additionalProperties"] is False
    assert set(TOOL["input_schema"]["required"]) == {
        "events",
        "cancellations",
        "problematisch",
        "grund",
    }
    assert set(TOOL["input_schema"]["properties"]) == set(TOOL["input_schema"]["required"])
    # Tool-Feld -> Modellfeld
    assert {"problematic", "problem_reason"} <= set(Extraction.model_fields)
    assert schema["properties"]["kind"]["enum"] == ["abgesagt", "verschoben"]


def test_tool_schema_example_validates():
    ExtractedEvent.model_validate(EVENT)
    Cancellation.model_validate(CANCELLATION)


def test_cancellations_are_parsed():
    client, _, _ = make_client(tool_response([EVENT], cancellations=[CANCELLATION]))
    result = client.extract(make_post())
    assert result.events == [ExtractedEvent.model_validate(EVENT)]
    assert result.cancellations == [Cancellation.model_validate(CANCELLATION)]


def test_invalid_cancellation_raises_after_retry():
    bad = tool_response([], cancellations=[{**CANCELLATION, "kind": "vielleicht"}])
    client, _, _ = make_client(bad, bad)
    with pytest.raises(LLMError, match="Absage 0 ungültig"):
        client.extract(make_post())


def test_problematic_flag_and_reason_are_parsed():
    reason = "Veröffentlicht die Wohnadresse einer Person."
    client, _, _ = make_client(tool_response([EVENT], problematic=True, grund=reason))
    result = client.extract(make_post())
    assert result.problematic is True
    assert result.problem_reason == reason
    assert len(result.events) == 1


def test_problematic_must_be_bool():
    bad = tool_response([], problematic="ja")
    client, _, _ = make_client(bad, bad)
    with pytest.raises(LLMError, match="problematisch"):
        client.extract(make_post())


def test_prompt_has_content_rule_with_examples():
    prompt = load_prompt("extract")
    assert "problematisch" in prompt and "Inhaltsprüfung" in prompt
    assert "Kundgebung gegen Rechts" in prompt  # Gegenbeispiel: nicht problematisch
    assert '"problematisch": true' in prompt


def test_prompt_names_tool_and_reference_date():
    prompt = load_prompt("extract")
    assert not prompt.startswith("<!--")
    assert TOOL_NAME in prompt
    assert "Veröffentlichungsdatum" in prompt and "nächsten Freitag" in prompt


def test_user_content_has_post_date_weekday_and_images_first():
    img = PreparedImage("image/png", b"abc")
    content = build_user_content(make_post(), [img, img])
    assert [b["type"] for b in content] == ["image", "image", "text"]
    text = content[-1]["text"]
    assert "Veröffentlicht: 2026-11-27 (Freitag), 18:35 Uhr" in text
    assert "<post>\nOffenes Treffen am Dienstag" in text
    assert content[0]["source"]["data"] == base64.standard_b64encode(b"abc").decode()


# --- AnthropicClient mit gefälschtem SDK -----------------------------------


CANCELLATION = {
    "kind": "verschoben",
    "title": "Lesekreis",
    "original_date": "2026-12-03",
    "evidence": "verschieben wir den Lesekreis vom 3.12.",
    "evidence_source": "text",
}


def tool_response(
    events, stop_reason="tool_use", name=TOOL_NAME, cancellations=(), problematic=False, grund=None
):
    data = {
        "events": events,
        "cancellations": list(cancellations),
        "problematisch": problematic,
        "grund": grund,
    }
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="tool_use", name=name, input=data),
        ],
    )


def text_response(stop_reason="end_turn"):
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text")])


class FakeSDK:
    """Ersetzt anthropic.Anthropic: beta.messages.create liefert vorbereitete Antworten."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeLoader:
    def __init__(self):
        self.calls = 0

    def load(self, urls):
        self.calls += 1
        return [PreparedImage("image/png", b"x") for _ in urls[: config.LLM_MAX_IMAGES]]


def make_client(*responses):
    sdk = FakeSDK(*responses)
    loader = FakeLoader()
    return AnthropicClient(client=sdk, image_loader=loader), sdk, loader


def test_request_uses_tool_cached_system_prompt_and_default_model():
    client, sdk, _ = make_client(tool_response([EVENT]))
    result = client.extract(make_post())
    assert result == Extraction(events=[ExtractedEvent.model_validate(EVENT)])
    call = sdk.calls[0]
    assert call["model"] == config.LLM_MODEL_DEFAULT
    assert call["tools"] == [TOOL]
    assert call["tool_choice"] == {"type": "auto"}
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert call["system"][0]["text"] == load_prompt("extract")
    assert call["output_config"] == {"effort": config.LLM_EFFORT}
    assert "fallbacks" not in call  # Haiku hat keinen serverseitigen Ersatz


def test_escalation_model_gets_refusal_fallback():
    client, sdk, _ = make_client(tool_response([]))
    assert client.extract(make_post(), model=config.LLM_MODEL_ESCALATION) == Extraction()
    call = sdk.calls[0]
    assert call["model"] == config.LLM_MODEL_ESCALATION
    assert call["fallbacks"] == "default"
    assert call["betas"] == [config.LLM_FALLBACK_BETA]


def test_images_are_sent_and_loaded_once_per_post():
    urls = [f"https://cdn.example.org/{i}.jpg" for i in range(6)]
    client, sdk, loader = make_client(tool_response([]), tool_response([]))
    post = make_post(urls)
    client.extract(post)
    client.extract(post, model=config.LLM_MODEL_ESCALATION)
    assert loader.calls == 1
    blocks = sdk.calls[0]["messages"][0]["content"]
    assert [b["type"] for b in blocks] == ["image"] * config.LLM_MAX_IMAGES + ["text"]


def test_retries_once_without_tool_call_then_succeeds():
    client, sdk, _ = make_client(text_response(), tool_response([EVENT]))
    assert len(client.extract(make_post()).events) == 1
    assert len(sdk.calls) == 2


@pytest.mark.parametrize(
    "bad",
    [
        text_response(),
        tool_response([EVENT], stop_reason="max_tokens"),
        tool_response([{**EVENT, "start_time": "25:99"}]),
        tool_response([{**EVENT, "confidence": 1.7}]),
        tool_response([EVENT], name="anderes_tool"),
    ],
)
def test_unusable_answers_raise_after_retry(bad):
    client, sdk, _ = make_client(bad, bad)
    with pytest.raises(LLMError):
        client.extract(make_post())
    assert len(sdk.calls) == config.LLM_RETRIES + 1


def test_validation_errors_log_only_path_and_type(caplog):
    secret = "GEHEIMER-POSTINHALT-0151"
    bad = tool_response([{**EVENT, "start_time": secret, "confidence": 1.7, "title": secret}])
    client, _, _ = make_client(bad, bad)
    with caplog.at_level("DEBUG"), pytest.raises(LLMError) as info:
        client.extract(make_post())
    message = str(info.value)
    assert "start_time: time_parsing" in message
    assert "confidence: less_than_equal" in message
    assert secret not in message
    assert secret not in caplog.text
    assert info.value.__cause__ is None or secret not in str(info.value.__cause__)


def test_refusal_raises_without_retry():
    client, sdk, _ = make_client(text_response(stop_reason="refusal"))
    with pytest.raises(LLMError, match="abgelehnt"):
        client.extract(make_post())
    assert len(sdk.calls) == 1


def test_api_error_becomes_llm_error():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    client, _, _ = make_client(anthropic.APIConnectionError(request=request))
    with pytest.raises(LLMError, match="APIConnectionError"):
        client.extract(make_post())


# --- Bilder ----------------------------------------------------------------


def test_small_supported_image_is_passed_through():
    raw = png_bytes()
    img = prepare(raw)
    assert img == PreparedImage("image/png", raw)


def test_large_image_is_downscaled_to_jpeg():
    img = prepare(png_bytes((3000, 1000)))
    assert img.media_type == "image/jpeg"
    with Image.open(io.BytesIO(img.data)) as out:
        assert max(out.size) == config.LLM_IMAGE_MAX_EDGE_PX
        assert out.size[0] / out.size[1] == pytest.approx(3, rel=0.01)


def test_unsupported_format_is_converted():
    assert prepare(png_bytes(fmt="BMP")).media_type == "image/jpeg"


def test_garbage_is_rejected():
    with pytest.raises(ImageError):
        prepare(b"kein bild")


def make_loader(handler):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    sleeps: list[float] = []
    return ImageLoader(http=http, sleep=sleeps.append), sleeps


def test_loader_limits_count_and_skips_broken_images():
    requested = []

    def handler(request):
        requested.append(request.url.path)
        if request.url.path == "/kaputt.jpg":
            return httpx.Response(404)
        return httpx.Response(200, content=png_bytes())

    loader, sleeps = make_loader(handler)
    urls = [f"https://cdn.example.org/{n}.jpg" for n in ("a", "kaputt", "b", "c", "d", "e")]
    images = loader.load(urls)
    assert len(images) == 3  # vier geladen, eines davon kaputt
    assert requested == ["/a.jpg", "/kaputt.jpg", "/b.jpg", "/c.jpg"]
    assert sleeps == []  # 404 wird nicht wiederholt


def test_loader_retries_server_errors():
    answers = [httpx.Response(503), httpx.Response(200, content=png_bytes())]
    loader, sleeps = make_loader(lambda request: answers.pop(0))
    assert len(loader.load(["https://cdn.example.org/a.jpg"])) == 1
    assert sleeps == [config.FETCH_RETRY_BACKOFF_S[0]]


def test_loader_rejects_oversized_download(monkeypatch):
    monkeypatch.setattr(config, "LLM_IMAGE_MAX_DOWNLOAD_BYTES", 10)
    loader, _ = make_loader(lambda request: httpx.Response(200, content=png_bytes()))
    assert loader.load(["https://cdn.example.org/a.jpg"]) == []


# --- Grenzfall: gleiche Veranstaltung? ----------------------------------------


def make_event(title: str, description: str | None = None) -> Event:
    return Event(
        title=title,
        start_date="2026-12-04",
        start_time="18:00",
        location="Küche, Beispielweg 2",
        description=description,
        evidence="4.12. 18 Uhr",
        confidence=0.9,
        uid=f"{title}@gi-kalender",
        source_id="beispielkanal",
        post_key="telegram_public:beispielkanal:1",
        permalink="https://t.me/beispielkanal/1",
    )


def same_response(answer, stop_reason="tool_use"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="tool_use", name=SAME_EVENT_TOOL_NAME, input={"gleich": answer})
        ],
    )


def test_same_event_asks_small_model_with_titles_and_descriptions():
    client, sdk, _ = make_client(same_response(True))
    a = make_event("Forró Abend", "Tanzen mit Live-Musik")
    b = make_event("Forró-Tanzabend mit Workshop")
    assert client.same_event(a, b) is True
    call = sdk.calls[0]
    assert call["model"] == config.LLM_MODEL_SAME_EVENT
    assert call["tools"] == [SAME_EVENT_TOOL]
    assert SAME_EVENT_TOOL["strict"] is True
    assert call["output_config"] == {"effort": config.LLM_SAME_EVENT_EFFORT}
    assert call["system"] == load_prompt("same_event")
    content = call["messages"][0]["content"]
    assert content == build_same_event_content(a, b)
    assert "Forró Abend" in content and "Tanzen mit Live-Musik" in content
    assert "Forró-Tanzabend mit Workshop" in content


def test_same_event_no_and_errors():
    client, _, _ = make_client(same_response(False))
    assert client.same_event(make_event("A"), make_event("B")) is False
    client, _, _ = make_client(text_response(), same_response("ja"))
    with pytest.raises(LLMError):
        client.same_event(make_event("A"), make_event("B"))
    client, _, _ = make_client(SimpleNamespace(stop_reason="refusal", content=[]))
    with pytest.raises(LLMError, match="abgelehnt"):
        client.same_event(make_event("A"), make_event("B"))
