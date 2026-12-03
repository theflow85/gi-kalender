# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline-Tests für telegram_public (nachgebaute Seiten mit erfundenen Inhalten und synthetische
Seiten)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from gi_kalender import config
from gi_kalender.config import OutputConfig, SourceConfig, SourcesFile
from gi_kalender.sources import FetchError, ParseError, adapter_for
from gi_kalender.sources.telegram_public import (
    RateLimiter,
    TelegramPublicAdapter,
    parse_page,
    user_agent,
)

FIXTURES = Path(__file__).parent / "fixtures" / "html"
CONTACT = "kontakt@example.org"

GP = SourceConfig(
    id="beispielkanal_umwelt", type="telegram_public", username="beispielkanal_umwelt"
)
LLG = SourceConfig(
    id="beispielkanal_politik", type="telegram_public", username="beispielkanal_politik"
)
SETTINGS = SourcesFile(sources=[GP, LLG], output=OutputConfig(contact=CONTACT))


def load_html(username: str) -> str:
    return (FIXTURES / f"{username}.html").read_text(encoding="utf-8")


def by_id(posts):
    return {int(p.post_id): p for p in posts}


# --- Parsing nachgebauter Seiten (Gerüst wie bei Telegram, Inhalte erfunden) -----


@pytest.fixture(scope="module")
def gp_posts():
    return by_id(parse_page(load_html("beispielkanal_umwelt"), GP, SETTINGS.allowed_handles()))


@pytest.fixture(scope="module")
def llg_posts():
    return by_id(parse_page(load_html("beispielkanal_politik"), LLG, SETTINGS.allowed_handles()))


def test_parse_ids_ascending_and_complete(gp_posts, llg_posts):
    assert list(gp_posts) == [68, 69, 76, 81]
    assert list(llg_posts) == [666, 674, 680, 683]


def test_parse_metadata(gp_posts):
    post = gp_posts[76]
    assert post.source_id == "beispielkanal_umwelt"
    assert post.source_type == "telegram_public"
    assert post.post_id == "76"
    assert post.permalink == "https://t.me/beispielkanal_umwelt/76"
    assert post.posted_at == datetime(2025, 11, 8, 8, 35, 16, tzinfo=UTC)
    assert post.key == "telegram_public:beispielkanal_umwelt:76"


def test_all_dates_are_utc(gp_posts, llg_posts):
    for post in [*gp_posts.values(), *llg_posts.values()]:
        assert post.posted_at.utcoffset().total_seconds() == 0


def test_line_breaks_entities_and_emoji_are_kept(gp_posts, llg_posts):
    text = gp_posts[76].text
    assert text.startswith("Vom Strand in die Stadt!\n\nPlastikmüll hinterlässt Spuren")
    assert "<br" not in text and "&#33;" not in text
    assert gp_posts[81].text.startswith("🎉 Open Air Kino 🎉\n")
    # Harte Zeilenumbrüche mitten im Satz bleiben erhalten.
    assert "bezahlbare Räume\nfür Initiativen ein" in llg_posts[683].text


def test_nested_text_container_is_not_duplicated(gp_posts):
    assert gp_posts[76].text.count("Vom Strand in die Stadt!") == 1


def test_photo_only_post_has_empty_text_and_one_image(gp_posts):
    assert gp_posts[68].text == ""
    assert len(gp_posts[68].image_urls) == 1


def test_post_without_image(gp_posts):
    assert gp_posts[69].image_urls == []


def test_album_yields_all_images_in_order(gp_posts, llg_posts):
    assert len(gp_posts[76].image_urls) == 2
    assert len(set(gp_posts[76].image_urls)) == 2
    assert len(llg_posts[674].image_urls) == 2


def test_image_urls_come_from_background_image(gp_posts, llg_posts):
    for post in [*gp_posts.values(), *llg_posts.values()]:
        for url in post.image_urls:
            assert url.startswith("https://cdn4.telesco.pe/file/")
            assert "'" not in url and ")" not in url


def test_reply_quote_is_not_part_of_text(llg_posts):
    text = llg_posts[666].text
    assert text.startswith("❗️❗️Achtung geänderter Ort")
    assert "Heute 17 Uhr" not in text  # steht nur im zitierten Text der Antwort
    assert llg_posts[666].image_urls == []  # Reply-Thumbnail ist kein Bild des Posts


def test_text_is_scrubbed(gp_posts, llg_posts):
    assert "[E-Mail]" in gp_posts[81].text
    assert "[E-Mail]" in llg_posts[680].text
    assert "whatsapp.com" not in llg_posts[680].text


@pytest.mark.parametrize(
    "html",
    [
        '<div class="tgme_widget_message" data-post="beispielkanal_umwelt/abc"></div>',
        '<div class="tgme_widget_message" data-post="beispielkanal_umwelt/5"></div>',  # ohne Datum
    ],
)
def test_unparseable_message_raises(html):
    with pytest.raises(ParseError, match="ohne ID oder Datum"):
        parse_page(html, GP)


def test_parse_error_is_a_fetch_error():
    assert issubclass(ParseError, FetchError)


# --- Hilfen für synthetische Seiten und Transport --------------------------


def make_page(ids, username="beispielkanal_umwelt", text=None):
    items = "".join(
        f'<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" '
        f'data-post="{username}/{i}"><div class="tgme_widget_message_text js-message_text">'
        f'{text or f"Text {i}"}</div><a class="tgme_widget_message_date" '
        f'href="https://t.me/{username}/{i}"><time datetime="2026-01-01T10:00:00+00:00">'
        f"</time></a></div></div>"
        for i in ids
    )
    return f"<html><body>{items}</body></html>"


class FakeTime:
    """Deterministische Uhr: sleep() lässt sie vorrücken."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Server:
    """MockTransport-Handler, der Anfragen mit Zeitstempel protokolliert."""

    def __init__(self, fake: FakeTime, responder):
        self.fake = fake
        self.responder = responder
        self.requests: list[tuple[float, httpx.Request]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((self.fake.clock(), request))
        return self.responder(request, len(self.requests))

    @property
    def times(self) -> list[float]:
        return [t for t, _ in self.requests]

    @property
    def befores(self) -> list[str | None]:
        return [r.url.params.get("before") for _, r in self.requests]


def make_adapter(responder, source=GP, **kwargs):
    fake = FakeTime()
    server = Server(fake, responder)
    adapter = TelegramPublicAdapter(
        source,
        SETTINGS,
        client=httpx.Client(transport=httpx.MockTransport(server)),
        limiter=RateLimiter(config.FETCH_MIN_INTERVAL_S, fake.clock, fake.sleep),
        sleep=fake.sleep,
        **kwargs,
    )
    return adapter, server, fake


def serve_html(html):
    return lambda request, n: httpx.Response(200, text=html)


# --- fetch mit echter Seite ------------------------------------------------


def test_fetch_returns_all_posts_ascending_with_one_request():
    adapter, server, _ = make_adapter(serve_html(load_html("beispielkanal_umwelt")))
    posts = adapter.fetch()
    assert [p.post_id for p in posts] == ["68", "69", "76", "81"]
    assert len(server.requests) == 1
    request = server.requests[0][1]
    assert request.url.path == "/s/beispielkanal_umwelt"
    assert server.befores == [None]


def test_fetch_since_id_returns_only_newer_and_stops_paging():
    adapter, server, _ = make_adapter(serve_html(load_html("beispielkanal_umwelt")))
    posts = adapter.fetch(since_id=69)
    assert [p.post_id for p in posts] == ["76", "81"]
    assert len(server.requests) == 1  # älteste ID der Seite (68) <= since_id + 1


def test_fetch_since_id_newer_than_everything_returns_nothing():
    adapter, _, _ = make_adapter(serve_html(load_html("beispielkanal_politik")), source=LLG)
    assert adapter.fetch(since_id=683) == []


def test_fetch_skips_seen_posts():
    adapter, _, _ = make_adapter(serve_html(load_html("beispielkanal_politik")), source=LLG)
    posts = adapter.fetch(seen={"telegram_public:beispielkanal_politik:683"}, since_id=674)
    assert [p.post_id for p in posts] == ["680"]


def test_fetch_scrubs_text_and_keeps_allowed_handles():
    html = make_page([1], text="Tel. 0641 1234567, @max_muster, Kanal @beispielkanal_politik")
    adapter, _, _ = make_adapter(serve_html(html))
    (post,) = adapter.fetch()
    assert post.text == "Tel. [Telefon], [Handle], Kanal @beispielkanal_politik"


# --- Paging ----------------------------------------------------------------


def paged(request, n):
    before = request.url.params.get("before")
    pages = {None: range(21, 31), "21": range(11, 21), "11": range(1, 11)}
    return httpx.Response(200, text=make_page(pages[before]))


def test_paging_follows_before_until_since_id_reached():
    adapter, server, _ = make_adapter(paged)
    posts = adapter.fetch(since_id=5)
    assert [int(p.post_id) for p in posts] == list(range(6, 31))
    assert server.befores == [None, "21", "11"]


def test_paging_stops_when_next_page_cannot_contain_new_posts():
    adapter, server, _ = make_adapter(paged)
    posts = adapter.fetch(since_id=19)
    assert [int(p.post_id) for p in posts] == list(range(20, 31))
    assert server.befores == [None, "21"]  # Seite 2 reicht bis 11 <= 19 + 1


def test_since_id_directly_below_page_needs_no_second_request():
    adapter, server, _ = make_adapter(paged)
    posts = adapter.fetch(since_id=20)
    assert [int(p.post_id) for p in posts] == list(range(21, 31))
    assert server.befores == [None]


def test_without_since_id_only_first_page_is_fetched():
    adapter, server, _ = make_adapter(paged)
    assert len(adapter.fetch()) == 10
    assert server.befores == [None]


def test_max_pages_limits_paging():
    adapter, server, _ = make_adapter(paged, max_pages=2)
    posts = adapter.fetch(since_id=0)
    assert [int(p.post_id) for p in posts] == list(range(11, 31))
    assert len(server.requests) == 2


@pytest.mark.parametrize(
    "html",
    [
        "<html><body></body></html>",  # Kanal ohne Web-Vorschau / Layout geändert
        "<html><body><h1>Bitte bestätigen Sie ...</h1></body></html>",  # fremde Seite
    ],
)
def test_no_posts_on_first_page_raises(html):
    adapter, _, _ = make_adapter(serve_html(html))
    with pytest.raises(ParseError, match="Keine Posts"):
        adapter.fetch()


def test_unparseable_post_raises_instead_of_skipping():
    html = make_page([1, 2]).replace('datetime="2026-01-01T10:00:00+00:00"', "", 1)
    adapter, _, _ = make_adapter(serve_html(html))
    with pytest.raises(ParseError, match="ohne ID oder Datum"):
        adapter.fetch()


def test_empty_older_page_means_start_of_history():
    def responder(request, n):
        ids = range(21, 31) if request.url.params.get("before") is None else []
        return httpx.Response(200, text=make_page(ids))

    adapter, server, _ = make_adapter(responder)
    posts = adapter.fetch(since_id=0)
    assert [int(p.post_id) for p in posts] == list(range(21, 31))
    assert server.befores == [None, "21"]


# --- Rate-Limit, User-Agent, Timeout/Wiederholungen ------------------------


def test_at_most_one_request_per_second():
    adapter, server, _ = make_adapter(paged)
    adapter.fetch(since_id=0)
    assert len(server.times) == 3
    gaps = [b - a for a, b in zip(server.times, server.times[1:], strict=False)]
    assert all(gap >= config.FETCH_MIN_INTERVAL_S for gap in gaps)


def test_rate_limiter_is_shared_across_adapters():
    fake = FakeTime()
    limiter = RateLimiter(1.0, fake.clock, fake.sleep)
    seen_times: list[float] = []

    def handler(request):
        seen_times.append(fake.clock())
        return httpx.Response(200, text=make_page([1], username=request.url.path.split("/")[-1]))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    for source in (GP, LLG):
        TelegramPublicAdapter(source, SETTINGS, client=client, limiter=limiter).fetch()
    assert seen_times[1] - seen_times[0] >= 1.0


def test_user_agent_names_project_and_contact():
    adapter, server, _ = make_adapter(serve_html(make_page([1])))
    adapter.fetch()
    agent = server.requests[0][1].headers["user-agent"]
    assert agent == user_agent(CONTACT)
    assert agent.startswith("gi-kalender/") and CONTACT in agent


def test_retries_after_timeouts_with_backoff():
    def responder(request, n):
        if n <= 2:
            raise httpx.ConnectTimeout("zu langsam", request=request)
        return httpx.Response(200, text=make_page([7]))

    adapter, server, _ = make_adapter(responder)
    assert [p.post_id for p in adapter.fetch()] == ["7"]
    assert len(server.requests) == 3
    gaps = [b - a for a, b in zip(server.times, server.times[1:], strict=False)]
    assert gaps == list(config.FETCH_RETRY_BACKOFF_S)


def test_retries_after_server_error_and_rate_limit_answer():
    answers = {1: 503, 2: 429}

    def responder(request, n):
        if n in answers:
            return httpx.Response(answers[n])
        return httpx.Response(200, text=make_page([7]))

    adapter, server, _ = make_adapter(responder)
    assert len(adapter.fetch()) == 1
    assert len(server.requests) == 3


def test_gives_up_after_two_retries():
    def responder(request, n):
        raise httpx.ReadTimeout("zu langsam", request=request)

    adapter, server, _ = make_adapter(responder)
    with pytest.raises(FetchError, match="ReadTimeout"):
        adapter.fetch()
    assert len(server.requests) == 1 + config.FETCH_RETRIES == 3


@pytest.mark.parametrize("status", [404, 302, 403])
def test_client_errors_and_redirects_are_not_retried(status):
    adapter, server, _ = make_adapter(lambda request, n: httpx.Response(status))
    with pytest.raises(FetchError, match=str(status)):
        adapter.fetch()
    assert len(server.requests) == 1


def test_failure_on_later_page_returns_no_partial_result():
    def responder(request, n):
        if request.url.params.get("before"):
            return httpx.Response(500)
        return httpx.Response(200, text=make_page(range(21, 31)))

    adapter, _, _ = make_adapter(responder)
    with pytest.raises(FetchError):
        adapter.fetch(since_id=0)


# --- Registry --------------------------------------------------------------


def test_adapter_for_returns_telegram_public_adapter():
    adapter = adapter_for(GP, SETTINGS)
    assert isinstance(adapter, TelegramPublicAdapter)
    assert adapter.url == "https://t.me/s/beispielkanal_umwelt"


# --- observed und Einzelabruf (?embed=1) -------------------------------------


def test_fetch_records_all_posts_of_read_pages_as_observed():
    adapter, _, _ = make_adapter(serve_html(make_page([5, 6, 7])))
    posts = adapter.fetch(since_id=6)
    assert [p.post_id for p in posts] == ["7"]
    assert sorted(adapter.observed) == ["5", "6", "7"]  # auch bereits gesehene


def test_lookup_returns_post_from_embed_page():
    adapter, server, _ = make_adapter(serve_html(make_page([42], text="Neu am 3.12.")))
    post = adapter.lookup("42")
    assert post is not None and post.post_id == "42" and post.text == "Neu am 3.12."
    request = server.requests[0][1]
    assert request.url.path == "/beispielkanal_umwelt/42"
    assert request.url.params.get("embed") == "1"


EMBED_ERROR = '<html><body><div class="tgme_widget_message_error" dir="auto">{}</div></body></html>'


def test_lookup_post_not_found_means_deleted():
    adapter, _, _ = make_adapter(serve_html(EMBED_ERROR.format("Post not found")))
    assert adapter.lookup("42") is None


@pytest.mark.parametrize(
    "html",
    [
        EMBED_ERROR.format("Channel with username <b>@x</b> not found"),
        "<html><body>Wartungsarbeiten</body></html>",
        make_page([43]),  # anderer Post
    ],
)
def test_lookup_without_clear_answer_raises(html):
    adapter, _, _ = make_adapter(serve_html(html))
    with pytest.raises(FetchError):
        adapter.lookup("42")


def test_lookup_http_error_raises_fetch_error():
    adapter, _, _ = make_adapter(lambda request, n: httpx.Response(503))
    with pytest.raises(FetchError):
        adapter.lookup("42")
