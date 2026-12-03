# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adapter für öffentliche Telegram-Kanäle über die Web-Vorschau https://t.me/s/<username>.

Die Vorschau liefert die neuesten ~20 Posts aufsteigend sortiert; ältere Posts gibt es über
`?before=<post_id>`. Pro Seite wird höchstens ein Request gestellt, global höchstens einer pro
Sekunde. Einzelne Posts liest `lookup` über `https://t.me/<username>/<id>?embed=1`; meldet die
Seite „Post not found“, gilt der Post als gelöscht.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
from selectolax.lexbor import LexborHTMLParser, LexborNode

from gi_kalender import __version__, config, pii
from gi_kalender.config import SourceConfig, SourcesFile
from gi_kalender.models import Post
from gi_kalender.sources.base import FetchError, ParseError, SourceAdapter

BASE_URL = "https://t.me/s/"
PERMALINK_URL = "https://t.me/"

POST_NOT_FOUND = "post not found"

_BG_URL_RE = re.compile(r"background-image:\s*url\(\s*['\"]?([^'\")]+)['\"]?\s*\)")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


class RateLimiter:
    """Lässt höchstens einen Aufruf pro `min_interval` Sekunden durch."""

    def __init__(
        self,
        min_interval: float = config.FETCH_MIN_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._next_at: float | None = None

    def wait(self) -> None:
        now = self._clock()
        if self._next_at is not None and now < self._next_at:
            self._sleep(self._next_at - now)
            now = self._clock()
        self._next_at = now + self._interval


# Das Limit gilt für alle Quellen zusammen, nicht je Adapter-Instanz.
SHARED_LIMITER = RateLimiter()


def user_agent(contact: str) -> str:
    return f"{config.PROJECT_NAME}/{__version__} (+{contact})"


# --- Parsing ---------------------------------------------------------------


def _message_text(msg: LexborNode) -> str:
    """Text des Posts mit erhaltenen Zeilenumbrüchen, ohne zitierten Antwort-Text."""
    # Telegram verschachtelt den Textcontainer teils doppelt: nur den äußersten nehmen.
    # Der zitierte Text einer Antwort hat die Klasse js-message_reply_text und passt nicht.
    node = msg.css_first(".js-message_text")
    if node is None:
        return ""
    for br in node.css("br"):
        br.replace_with("\n")
    text = node.text(deep=True, separator="", strip=False).replace("\xa0", " ")
    lines = [line.rstrip() for line in text.split("\n")]
    return _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()


def _image_urls(msg: LexborNode) -> list[str]:
    """Fotos des Posts (Einzelbild und Album) aus dem background-image-Style."""
    urls: list[str] = []
    for wrap in msg.css("a.tgme_widget_message_photo_wrap"):
        match = _BG_URL_RE.search(wrap.attributes.get("style") or "")
        if match and match.group(1) not in urls:
            urls.append(match.group(1))
    return urls


def _posted_at(msg: LexborNode) -> datetime | None:
    time_el = msg.css_first(".tgme_widget_message_date time")
    value = time_el.attributes.get("datetime") if time_el else None
    if not value:
        return None
    return datetime.fromisoformat(value).astimezone(UTC)


def parse_page(
    html: str, source: SourceConfig, allowed_handles: frozenset[str] = frozenset()
) -> list[Post]:
    """Parst eine t.me/s/-Seite zu Posts (aufsteigend nach ID). Text ist gescrubbt.

    Wirft `ParseError`, wenn ein Post keine numerische ID oder kein Datum hat: Das deutet auf
    eine Layoutänderung hin, und stilles Überspringen würde Posts dauerhaft verlieren.
    """
    posts: list[Post] = []
    for msg in LexborHTMLParser(html).css(".tgme_widget_message[data-post]"):
        data_post = msg.attributes.get("data-post") or ""
        post_id = data_post.rpartition("/")[2]
        posted_at = _posted_at(msg)
        if not post_id.isdigit() or posted_at is None:
            raise ParseError(f"Post {data_post!r} ohne ID oder Datum ({source.id})")
        posts.append(
            Post(
                source_id=source.id,
                source_type=TelegramPublicAdapter.type_name,
                post_id=post_id,
                permalink=f"{PERMALINK_URL}{source.username}/{post_id}",
                posted_at=posted_at,
                text=pii.scrub(_message_text(msg), allowed_handles),
                image_urls=_image_urls(msg),
            )
        )
    return sorted(posts, key=lambda p: int(p.post_id))


def post_not_found(html: str) -> bool:
    """True, wenn die Embed-Seite ausdrücklich meldet, dass es den Post nicht (mehr) gibt.

    Andere Fehler (z. B. „Channel … not found“) zählen nicht: Dann ist unklar, ob der Post fehlt.
    """
    error = LexborHTMLParser(html).css_first(".tgme_widget_message_error")
    return error is not None and error.text(strip=True).casefold() == POST_NOT_FOUND


# --- Adapter ---------------------------------------------------------------


class TelegramPublicAdapter(SourceAdapter):
    type_name = "telegram_public"

    def __init__(
        self,
        source: SourceConfig,
        settings: SourcesFile,
        *,
        client: httpx.Client | None = None,
        limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_pages: int = config.FETCH_MAX_PAGES,
    ) -> None:
        super().__init__(source, settings)
        self._client = client
        self._limiter = limiter or SHARED_LIMITER
        self._sleep = sleep
        self._max_pages = max_pages

    @property
    def url(self) -> str:
        return BASE_URL + self.source.username

    def fetch(self, seen: set[str] | None = None, since_id: int | None = None) -> list[Post]:
        seen = seen or set()
        allowed = self.settings.allowed_handles()
        client = self._client or httpx.Client(timeout=config.FETCH_TIMEOUT_S)
        try:
            collected: dict[int, Post] = {}
            before: int | None = None
            for page_no in range(self._max_pages):
                params = {"before": before} if before is not None else None
                page = parse_page(self._get(client, self.url, params), self.source, allowed)
                if not page:
                    if page_no == 0:
                        raise ParseError(
                            f"Keine Posts auf {self.url} gefunden (Kanal leer, keine Web-Vorschau "
                            "oder Layout geändert)"
                        )
                    break  # Anfang der Kanalhistorie erreicht
                for post in page:
                    collected[int(post.post_id)] = post
                oldest = int(page[0].post_id)
                # Ältere Seiten sind nur nötig, wenn zwischen since_id und der ältesten Post-ID
                # dieser Seite noch ungesehene IDs liegen können.
                if since_id is None or oldest <= since_id + 1:
                    break
                before = oldest
        finally:
            if self._client is None:
                client.close()

        self.observed = {str(post_id): post for post_id, post in collected.items()}
        return [
            post
            for post_id, post in sorted(collected.items())
            if (since_id is None or post_id > since_id) and post.key not in seen
        ]

    def lookup(self, post_id: str) -> Post | None:
        url = f"{PERMALINK_URL}{self.source.username}/{post_id}"
        client = self._client or httpx.Client(timeout=config.FETCH_TIMEOUT_S)
        try:
            html = self._get(client, url, {"embed": 1})
        finally:
            if self._client is None:
                client.close()
        posts = [
            p
            for p in parse_page(html, self.source, self.settings.allowed_handles())
            if p.post_id == str(post_id)
        ]
        if posts:
            return posts[0]
        if post_not_found(html):
            return None
        raise ParseError(f"{url}: weder Post noch „Post not found“ ({self.source.id})")

    def _get(self, client: httpx.Client, url: str, params: dict | None) -> str:
        """Eine Seite laden: 1 Request/s, Timeout, Wiederholungen bei Netz- und 5xx/429-Fehlern."""
        headers = {"User-Agent": user_agent(self.settings.output.contact)}
        problem = "unbekannt"
        for attempt in range(1 + config.FETCH_RETRIES):
            if attempt:
                self._sleep(config.FETCH_RETRY_BACKOFF_S[attempt - 1])
            self._limiter.wait()
            try:
                resp = client.get(url, params=params, headers=headers)
            except httpx.TransportError as exc:  # Timeout, Verbindungsfehler, ...
                problem = type(exc).__name__
                continue
            if resp.status_code == 200:
                return resp.text
            problem = f"HTTP {resp.status_code}"
            if resp.status_code != 429 and resp.status_code < 500:
                break  # u. a. 3xx/404: Kanal existiert nicht oder hat keine Web-Vorschau
        raise FetchError(f"{url} ({params}) nicht abrufbar: {problem}")
