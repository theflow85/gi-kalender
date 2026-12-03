# SPDX-License-Identifier: AGPL-3.0-or-later
"""Quellen-Adapter. Jeder Adapter implementiert `SourceAdapter`."""

from __future__ import annotations

from gi_kalender.config import SourceConfig, SourcesFile
from gi_kalender.sources.base import FetchError, ParseError, SourceAdapter
from gi_kalender.sources.telegram_public import TelegramPublicAdapter

ADAPTERS: dict[str, type[SourceAdapter]] = {
    TelegramPublicAdapter.type_name: TelegramPublicAdapter,
}


def adapter_for(source: SourceConfig, settings: SourcesFile) -> SourceAdapter:
    return ADAPTERS[source.type](source, settings)


__all__ = ["ADAPTERS", "FetchError", "ParseError", "SourceAdapter", "adapter_for"]
