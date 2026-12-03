# SPDX-License-Identifier: AGPL-3.0-or-later
"""Projektweite Checks: SPDX-Header, Konfiguration, Prompt."""

from pathlib import Path

from gi_kalender import config
from gi_kalender.llm import load_prompt

ROOT = Path(__file__).resolve().parents[1]
SPDX = "# SPDX-License-Identifier: AGPL-3.0-or-later"


def test_every_python_file_has_spdx_header():
    files = sorted((ROOT / "src").rglob("*.py")) + sorted((ROOT / "tests").rglob("*.py"))
    missing = [str(f.relative_to(ROOT)) for f in files if not f.read_text().startswith(SPDX)]
    assert not missing, missing


def test_web_assets_have_spdx_header():
    web = ROOT / "src" / "gi_kalender" / "web"
    headers = {
        ".css": "/* SPDX-License-Identifier: AGPL-3.0-or-later */",
        ".js": "// SPDX-License-Identifier: AGPL-3.0-or-later",
    }
    files = sorted(web.iterdir())
    assert files
    for f in files:
        assert f.read_text().startswith(headers[f.suffix]), f


def test_other_project_files_have_spdx_header():
    """Markdown, YAML, TOML, HTML und .gitignore tragen den Header in den ersten Zeilen."""
    skip = {"build", "dist", "state", "feed", "feed-out", "fixtures"}
    suffixes = {".md", ".yaml", ".yml", ".toml", ".html"}

    def own(f: Path) -> bool:
        dirs = f.relative_to(ROOT).parts[:-1]
        return not any(
            d in skip or d.endswith(".egg-info") or (d.startswith(".") and d != ".github")
            for d in dirs
        )

    files = [
        f
        for f in ROOT.rglob("*")
        if f.is_file() and (f.suffix in suffixes or f.name == ".gitignore") and own(f)
    ]
    files.append(ROOT / "tests" / "fixtures" / "README.md")
    assert len(files) > 10
    missing = [
        str(f.relative_to(ROOT))
        for f in files
        if "SPDX-License-Identifier: AGPL-3.0-or-later"
        not in "".join(f.read_text().splitlines()[:3])
    ]
    assert not missing, missing


def test_fixtures_without_header_are_covered_by_reuse_toml():
    import tomllib

    reuse = tomllib.loads((ROOT / "REUSE.toml").read_text())
    patterns = [
        p
        for a in reuse["annotations"]
        for p in ([a["path"]] if isinstance(a["path"], str) else a["path"])
    ]
    fixtures = ROOT / "tests" / "fixtures"
    for f in fixtures.rglob("*"):
        if f.is_file() and f.suffix in {".json", ".html"}:
            rel = f.relative_to(ROOT).as_posix()
            assert any(rel.startswith(p.removesuffix("**")) for p in patterns), rel


def test_sources_yaml_loads():
    sources = config.load_sources(ROOT / "sources.yaml")
    ids = [s.id for s in sources.sources]
    assert ids and len(ids) == len(set(ids))
    assert "linkeslebengi" in ids
    assert all(s.type == "telegram_public" for s in sources.sources)
    # Jede Quelle hat Anzeigename und Kategorie (für Kanal- und Kategorie-Feeds).
    assert all(s.name and s.kategorie_slug for s in sources.sources)
    assert {s.username.lower() for s in sources.sources} <= sources.allowed_handles()
    assert sources.output.feed_url and sources.output.feed_url.startswith("https://")


def test_state_and_feed_dirs_are_gitignored():
    lines = (ROOT / ".gitignore").read_text().splitlines()
    assert {"state/", "feed/", "feed-out/"} <= set(lines)


def test_extract_prompt_is_packaged():
    prompt = load_prompt("extract")
    assert "RRULE" in prompt and "#nichtimkalender" in prompt


def test_duplicate_source_ids_are_rejected():
    import pytest
    from pydantic import ValidationError

    source = {"id": "beispielkanal", "type": "telegram_public", "username": "beispielkanal"}
    with pytest.raises(ValidationError):
        config.SourcesFile.model_validate({"sources": [source, source], "output": {"contact": "x"}})
    with pytest.raises(ValidationError):
        config.SourcesFile.model_validate(
            {"sources": [{**source, "id": "a/b"}], "output": {"contact": "x"}}
        )
