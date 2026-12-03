# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live-Test des Prompts gegen die echte API (kostet Geld, läuft nur auf Wunsch).

Aktivieren mit `GI_KALENDER_LIVE=1` und gesetztem `ANTHROPIC_API_KEY`; in CI über
.github/workflows/probe.yml. Der Post ist erfunden.
"""

from __future__ import annotations

import os
from datetime import date, time

import pytest

from gi_kalender import config
from gi_kalender.extract import extract_post
from gi_kalender.llm.anthropic_client import AnthropicClient
from tests.test_extract import ALLOWED, THERAPIE_POST

pytestmark = pytest.mark.skipif(
    os.environ.get("GI_KALENDER_LIVE") != "1" or not os.environ.get(config.LLM_API_KEY_ENV),
    reason="Live-Test: GI_KALENDER_LIVE=1 und ANTHROPIC_API_KEY setzen",
)


@pytest.mark.parametrize("model", [config.LLM_MODEL_DEFAULT, config.LLM_MODEL_ESCALATION])
def test_regular_group_gives_one_event_without_rrule(model):
    events = AnthropicClient().extract(THERAPIE_POST, model=model).events
    assert len(events) == 1, events
    (event,) = events
    assert event.rrule is None
    assert (event.start_date, event.start_time) == (date(2026, 12, 3), time(18, 30))


def test_regular_group_pipeline_gives_one_checked_event():
    events = extract_post(THERAPIE_POST, AnthropicClient(), allowed_handles=ALLOWED)
    assert len(events) == 1, events
    assert events[0].rrule is None
    assert events[0].status.value == "geprueft", events[0].reasons
