# SPDX-License-Identifier: AGPL-3.0-or-later
"""Erzeugt die Beispiel-Feeds in examples/ aus den Fixtures (Fake-LLM, keine API).

Aufruf: `.venv/bin/python -m tests.make_example_feeds`. Zum Ausprobieren in einem
Kalender-Programm gedacht; die Termine stammen aus den Test-Fixtures und sind teils vergangen.
`examples/` steht in .gitignore und wird nicht committet.
"""

from __future__ import annotations

from pathlib import Path

from gi_kalender import config, ics
from gi_kalender.models import OptOut
from tests.test_ics import pipeline_events

TARGET = Path(__file__).resolve().parents[1] / "examples"


def main() -> None:
    settings = config.load_sources(Path(__file__).parent / "fixtures" / "sources.yaml")
    for path in ics.write_feeds(pipeline_events(), OptOut(), settings, TARGET):
        print(path.relative_to(TARGET.parent))


if __name__ == "__main__":
    main()
