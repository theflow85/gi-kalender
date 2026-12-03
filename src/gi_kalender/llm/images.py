# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sharepics laden und für die API aufbereiten (höchstens N Bilder, große Bilder verkleinern)."""

from __future__ import annotations

import base64
import io
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from PIL import Image, UnidentifiedImageError

from gi_kalender import __version__, config

log = logging.getLogger(__name__)

# Formate, die die API direkt annimmt (Pillow-Formatname -> MIME-Typ).
_MEDIA_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif", "WEBP": "image/webp"}


class ImageError(Exception):
    """Ein einzelnes Bild ließ sich nicht laden oder nicht lesen."""


@dataclass(frozen=True)
class PreparedImage:
    media_type: str
    data: bytes

    def to_block(self) -> dict:
        """Image-Block für die Messages-API (base64)."""
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": self.media_type,
                "data": base64.standard_b64encode(self.data).decode("ascii"),
            },
        }


def prepare(raw: bytes) -> PreparedImage:
    """Verkleinert auf `LLM_IMAGE_MAX_EDGE_PX` und konvertiert bei Bedarf nach JPEG."""
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            fmt = img.format or ""
            too_big = max(img.size) > config.LLM_IMAGE_MAX_EDGE_PX
            if fmt in _MEDIA_TYPES and not too_big and len(raw) <= config.LLM_IMAGE_MAX_BYTES:
                return PreparedImage(_MEDIA_TYPES[fmt], raw)
            if getattr(img, "is_animated", False):
                img.seek(0)
            out = img.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageError(f"Bild nicht lesbar: {type(exc).__name__}") from exc

    out.thumbnail((config.LLM_IMAGE_MAX_EDGE_PX, config.LLM_IMAGE_MAX_EDGE_PX))
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=config.LLM_IMAGE_JPEG_QUALITY, optimize=True)
    return PreparedImage("image/jpeg", buf.getvalue())


class ImageLoader:
    """Lädt Bild-URLs mit Wiederholungen."""

    def __init__(
        self,
        http: httpx.Client | None = None,
        contact: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if http is None:
            agent = f"{config.PROJECT_NAME}/{__version__}"
            if contact:
                agent += f" (+{contact})"
            http = httpx.Client(
                timeout=config.FETCH_TIMEOUT_S,
                follow_redirects=True,
                headers={"User-Agent": agent},
            )
        self._http = http
        self._sleep = sleep

    def _download(self, url: str) -> bytes:
        last: Exception | None = None
        for attempt in range(config.FETCH_RETRIES + 1):
            if attempt:
                self._sleep(config.FETCH_RETRY_BACKOFF_S[attempt - 1])
            try:
                with self._http.stream("GET", url) as resp:
                    resp.raise_for_status()
                    chunks, size = [], 0
                    for chunk in resp.iter_bytes():
                        size += len(chunk)
                        if size > config.LLM_IMAGE_MAX_DOWNLOAD_BYTES:
                            raise ImageError("Bild zu groß")
                        chunks.append(chunk)
                    return b"".join(chunks)
            except httpx.HTTPStatusError as exc:
                last = exc
                if exc.response.status_code < 500 and exc.response.status_code != 429:
                    break  # 4xx: Wiederholen bringt nichts
            except httpx.HTTPError as exc:
                last = exc
        raise ImageError(f"Download fehlgeschlagen: {type(last).__name__}") from last

    def load(self, urls: list[str]) -> list[PreparedImage]:
        """Lädt die ersten `LLM_MAX_IMAGES` URLs. Nicht ladbare Bilder werden übersprungen.

        Ein fehlendes Bild führt im schlimmsten Fall zu einem Event ohne Uhrzeit oder Ort, das
        `validate` dann als unsicher einstuft. Ein Abbruch würde den Post dagegen bei dauerhaft
        defekten Bild-URLs in jedem Lauf erneut scheitern lassen.
        """
        images: list[PreparedImage] = []
        for url in urls[: config.LLM_MAX_IMAGES]:
            try:
                images.append(prepare(self._download(url)))
            except ImageError as exc:
                log.warning("Bild übersprungen: %s", exc)  # keine URL, kein Inhalt im Log
        return images
