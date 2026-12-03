# SPDX-License-Identifier: AGPL-3.0-or-later
"""PII-Scrubber. Läuft VOR jedem LLM-Aufruf; gespeichert wird nur gescrubbter Text.

Entfernt Telefonnummern, E-Mail-Adressen und @-Handles bzw. t.me-Links von
Privatpersonen. Handles aus der Allowlist (Quellkanäle, Organisationen aus
sources.yaml) bleiben stehen.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

EMAIL_PLACEHOLDER = "[E-Mail]"
PHONE_PLACEHOLDER = "[Telefon]"
HANDLE_PLACEHOLDER = "[Handle]"

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}")

# Telegram/Instagram-artige Handles. Davor kein Wortzeichen (sonst E-Mail o. Ä.).
_HANDLE_RE = re.compile(r"(?<![\w@.])@([A-Za-z0-9_](?:[A-Za-z0-9_.]{0,30}[A-Za-z0-9_])?)")

# t.me/<name> und telegram.me/<name>; /s/<name> ebenfalls.
_TME_RE = re.compile(
    r"(?<![\w.])((?:https?://)?(?:t|telegram)\.me/(?:s/)?)([A-Za-z0-9_]{3,32})\b",
    re.IGNORECASE,
)
# Pfade wie t.me/joinchat/... oder t.me/+... sind Einladungslinks, keine Personen.
_TME_RESERVED = frozenset({"joinchat", "addstickers", "share", "proxy", "socks", "iv"})

# Kandidaten für Telefonnummern: beginnen mit +, 00, ( oder 0 und bestehen aus
# Ziffern und Trennzeichen. Punkte und Doppelpunkte sind KEINE Trennzeichen,
# damit Datumsangaben (05.12.2026) und Uhrzeiten (09:00) nicht getroffen werden.
_PHONE_RE = re.compile(r"(?<![\w:.,/+])(?:\+|\(0|0)[\d \-/()]*\d")
_PHONE_MIN_DIGITS = 7
_PHONE_MAX_DIGITS = 15


def _replace_phone(match: re.Match[str]) -> str:
    candidate = match.group(0)
    digits = sum(c.isdigit() for c in candidate)
    if _PHONE_MIN_DIGITS <= digits <= _PHONE_MAX_DIGITS:
        return PHONE_PLACEHOLDER
    return candidate


def scrub(text: str, allowed_handles: Iterable[str] = ()) -> str:
    """Gibt `text` ohne Telefonnummern, Mailadressen und private Handles zurück."""
    allowed = {h.lstrip("@").lower() for h in allowed_handles}

    def _replace_handle(match: re.Match[str]) -> str:
        if match.group(1).lower() in allowed:
            return match.group(0)
        return HANDLE_PLACEHOLDER

    def _replace_tme(match: re.Match[str]) -> str:
        name = match.group(2).lower()
        if name in allowed or name in _TME_RESERVED:
            return match.group(0)
        return match.group(1) + HANDLE_PLACEHOLDER

    # Reihenfolge wichtig: Mailadressen zuerst, weil sie ein @ enthalten.
    text = _EMAIL_RE.sub(EMAIL_PLACEHOLDER, text)
    text = _TME_RE.sub(_replace_tme, text)
    text = _HANDLE_RE.sub(_replace_handle, text)
    text = _PHONE_RE.sub(_replace_phone, text)
    return text
