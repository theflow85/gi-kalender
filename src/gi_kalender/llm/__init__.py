# SPDX-License-Identifier: AGPL-3.0-or-later
"""LLM-Zugriff hinter einem austauschbaren Interface."""

from gi_kalender.llm.base import LLMClient, LLMError, load_prompt

__all__ = ["LLMClient", "LLMError", "load_prompt"]
