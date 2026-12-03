<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Mitmachen

Danke fürs Mitmachen! Kurz das Wichtigste:

## Termine, Fehler, Opt-out

- **Falscher oder fehlender Termin, Opt-out, Sperrwunsch:** bitte als Issue im Feed-Repo
  <https://github.com/theflow85/gi-kalender-feed/issues> (siehe [README](README.md#opt-out)).
  Keinen Posttext und keine Daten von Privatpersonen ins Issue kopieren; Link auf den Post oder
  die UID aus dem Kalendereintrag genügt.
- **Neuer Kanal:** Nur öffentliche Telegram-Kanäle von Gruppen oder Initiativen. Bitte als
  Issue vorschlagen, mit Kanal-Link, Name und Kategorie.
- **Fehler im Code:** Issue oder Pull Request in diesem Repo.

## Pull Requests

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

- Tests grün und ruff sauber; `test.yml` prüft beides (plus actionlint) bei jedem PR.
- Jede neue Datei beginnt mit `SPDX-License-Identifier: AGPL-3.0-or-later` im Kommentar der
  jeweiligen Sprache (Python/YAML/TOML `#`, Markdown/HTML `<!-- -->`, CSS `/* */`, JS `//`).
  JSON-Dateien deckt [`REUSE.toml`](REUSE.toml) ab.
- Architektur und verbindliche Regeln stehen in [CLAUDE.md](CLAUDE.md). Modell-IDs nur in
  `config.py`; fremde Actions auf Commit-SHAs pinnen.
- Mit einem Beitrag stimmst du zu, dass er unter der [AGPL-3.0-or-later](LICENSE) steht.

## Daten und Datenschutz

Dieses Repo ist öffentlich und enthält nur Code. Bitte niemals committen:

- State-Dateien (`seen.json`, `events.json`, `optout.yaml`), erzeugte Feeds oder Rohseiten,
- Posts aus privaten Gruppen, ungescrubbte Texte, Telefonnummern, Mailadressen, Handles oder
  Namen von Privatpersonen,
- Schlüssel oder Tokens (die gehören in die Repository-Secrets).

Test-Fixtures sind erfunden und als erfunden markiert (siehe
[`tests/fixtures/README.md`](tests/fixtures/README.md)); bitte keine echten Posts einchecken.
Code darf Posttexte, Titel und Absender nicht in Log oder Job-Summary schreiben: Die Logs der
Action sind öffentlich.
