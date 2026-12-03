# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline-Test der Probe-Tabelle (ohne Netz, ohne API)."""

from __future__ import annotations

from datetime import timedelta
from typing import ClassVar

from gi_kalender import probe
from gi_kalender.config import OutputConfig, SourceConfig, SourcesFile
from gi_kalender.llm import LLMError
from gi_kalender.models import Extraction, OptOut
from gi_kalender.sources import FetchError
from tests.test_extract import CORRECT, THERAPIE_POST, FakeLLM

# Kurz nach dem Post der erfundenen Therapiegruppe (Karenzzeit 60 Minuten noch nicht um).
NOW = THERAPIE_POST.posted_at + timedelta(minutes=10)

SRC_OK = SourceConfig(id="beispielkanal", type="telegram_public", username="beispielkanal")
SRC_BAD = SourceConfig(id="kaputt", type="telegram_public", username="kaputt")
SETTINGS = SourcesFile(sources=[SRC_OK, SRC_BAD], output=OutputConfig(contact="x"))


class FakeAdapter:
    def __init__(self, source, settings):
        self.source = source

    def fetch(self):
        if self.source.id == "kaputt":
            raise FetchError("weg")
        other = THERAPIE_POST.model_copy(
            update={
                "post_id": "102",
                "permalink": "https://t.me/beispielkanal/102",
                "text": "Infos 3.12.",
            }
        )
        return [THERAPIE_POST.model_copy(update={"post_id": str(i)}) for i in range(90, 96)] + [
            other
        ]


def test_probe_writes_table_and_reports_errors(monkeypatch, capsys):
    monkeypatch.setattr(probe, "adapter_for", FakeAdapter)
    seen = []

    def answer(post):
        seen.append(post.post_id)
        if post.post_id == "102":
            raise LLMError("kaputt")
        return [CORRECT[0].model_copy(update={"title": "A | B"})]

    summary, ok = probe.probe(
        SETTINGS, FakeLLM(haiku=answer), per_source=5, optout=OptOut(), now=NOW
    )
    assert not ok
    assert seen == ["92", "93", "94", "95", "102"]  # nur die 5 neuesten
    assert "### beispielkanal: 5 Posts, 4 Events" in summary
    assert (
        "| A \\| B | 2026-12-03 18:30 | Café Beispiel, Beispielstraße 1, Gießen | geprueft |"
        in (summary)
    )
    assert "Extraktion fehlgeschlagen: https://t.me/beispielkanal/102" in summary
    assert "Abruf fehlgeschlagen: `FetchError`" in summary
    # Ins Log kommen nur Zahlen und IDs, keine Posttexte.
    log = capsys.readouterr().out
    assert "Therapiegruppe" not in log and "Café" not in log


SRC_DELAY = SourceConfig(
    id="beispielkanal_warten", type="telegram_public", username="bk_warten", delay_min=60
)
SRC_PAUSED = SourceConfig(
    id="beispielkanal_pause", type="telegram_public", username="bk_pause", paused=True
)
SRC_BAD_CONTENT = SourceConfig(
    id="beispielkanal_problem", type="telegram_public", username="bk_problem"
)
SETTINGS_HIDDEN = SourcesFile(
    sources=[SRC_OK, SRC_DELAY, SRC_PAUSED, SRC_BAD_CONTENT], output=OutputConfig(contact="x")
)


class HiddenAdapter:
    """Je Quelle ein Post der erfundenen Therapiegruppe; bei SRC_OK zusätzlich einer mit
    Opt-out-Hashtag."""

    fetched: ClassVar[list[str]] = []

    def __init__(self, source, settings):
        self.source = source

    def fetch(self):
        HiddenAdapter.fetched.append(self.source.id)
        post = THERAPIE_POST.model_copy(
            update={
                "source_id": self.source.id,
                "permalink": f"https://t.me/{self.source.username}/{THERAPIE_POST.post_id}",
            }
        )
        if self.source.id != SRC_OK.id:
            return [post]
        hashtag = post.model_copy(update={"post_id": "50", "text": post.text + " #nichtimkalender"})
        return [hashtag, post]  # älterer Post zuerst, wie der Adapter


def answer_hidden(post):
    if post.source_id == SRC_BAD_CONTENT.id:
        return Extraction(events=CORRECT, problematic=True, problem_reason="erfundener Grund")
    return CORRECT


def test_probe_shows_only_publishable_events(monkeypatch, capsys):
    monkeypatch.setattr(probe, "adapter_for", HiddenAdapter)
    HiddenAdapter.fetched = []
    summary, ok = probe.probe(
        SETTINGS_HIDDEN, FakeLLM(haiku=answer_hidden), per_source=5, optout=OptOut(), now=NOW
    )
    assert ok
    # Pausierte Quelle wird gar nicht abgerufen.
    assert SRC_PAUSED.id not in HiddenAdapter.fetched
    assert "### beispielkanal_pause: pausiert, nicht abgerufen" in summary
    # Sichtbar: nur das Event der offenen Quelle; Opt-out-Post nur als Zahl.
    assert summary.count("https://t.me/") == 1
    assert "https://t.me/beispielkanal/" in summary
    assert "Posts mit Opt-out (nicht ausgewertet): 1" in summary
    # Karenzzeit und gesperrt: keine Titel, keine Permalinks, nur Anzahl mit Grund.
    assert "https://t.me/bk_warten/" not in summary and "https://t.me/bk_problem/" not in summary
    assert "Nicht veröffentlicht (nur Anzahl): karenzzeit 1" in summary
    assert "Nicht veröffentlicht (nur Anzahl): gesperrt: inhalt_problematisch 1" in summary
    assert "erfundener Grund" not in summary
    assert "Therapiegruppe" not in capsys.readouterr().out


def test_probe_hides_event_on_blocklist(monkeypatch):
    monkeypatch.setattr(probe, "adapter_for", HiddenAdapter)
    settings = SourcesFile(sources=[SRC_OK], output=OutputConfig(contact="x"))
    first, _ = probe.probe(settings, FakeLLM(haiku=answer_hidden), 1, optout=OptOut(), now=NOW)
    assert "https://t.me/beispielkanal/" in first
    events = probe.extract_post(
        THERAPIE_POST.model_copy(update={"source_id": SRC_OK.id}), FakeLLM(haiku=answer_hidden)
    )
    optout = OptOut(blocked_event_uids=[e.uid for e in events])
    blocked, _ = probe.probe(settings, FakeLLM(haiku=answer_hidden), 1, optout=optout, now=NOW)
    assert "https://t.me/beispielkanal/" not in blocked
    assert "gesperrt: opt_out 1" in blocked


def test_probe_without_optout_list_shows_no_titles(monkeypatch):
    monkeypatch.setattr(probe, "adapter_for", HiddenAdapter)
    settings = SourcesFile(sources=[SRC_OK], output=OutputConfig(contact="x"))
    summary, ok = probe.probe(settings, FakeLLM(haiku=answer_hidden), 1, optout=None, now=NOW)
    assert ok
    assert "Opt-out-Liste nicht verfügbar" in summary
    assert "https://t.me/" not in summary and "| Titel |" not in summary
    assert "opt_out_liste_fehlt 1" in summary


def test_load_optout_if_present(tmp_path, monkeypatch):
    monkeypatch.setattr(probe.config, "STATE_DIR", tmp_path)
    assert probe.load_optout_if_present() is None
    (tmp_path / "optout.yaml").write_text("blocked_event_uids: [abc@gi-kalender]\n")
    assert probe.load_optout_if_present() == OptOut(blocked_event_uids=["abc@gi-kalender"])


def test_hidden_reason_matches_publishable():
    events = probe.extract_post(THERAPIE_POST, FakeLLM(haiku=answer_hidden))
    later = NOW + timedelta(days=1)
    assert probe.hidden_reason(events[0], OptOut(), SETTINGS, later) is None
    assert probe.hidden_reason(events[0], None, SETTINGS, later) == "opt_out_liste_fehlt"
