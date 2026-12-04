# jobsearch

**English** · [Español](README.es.md)

Local job search assistant written in Python. It fetches postings from sources with a public API or feed, filters them by stack, salary and work modality, scores each one against a master CV, and shows the results in a local dashboard.

> Status: early development. Only the project skeleton exists so far.

## Principles

- **Human in the loop:** the tool never submits an application. It can prepare documents and pre-fill forms, but the final click is always the user's.
- **Respect the sources:** only official APIs, public feeds and email alerts the user subscribed to. No scraping of sites that forbid it, no CAPTCHA or bot-detection bypassing, and per-source rate limits.
- **No secrets in code:** credentials live in a local `.env` file that is never committed.
- **Personal data stays local:** the master CV and the database live outside the repository or in git-ignored folders.

## Planned sources

| Source | Access |
| --- | --- |
| Get on Board | Public API |
| Remote OK | Public JSON API (with attribution) |
| We Work Remotely | Public RSS feeds (with attribution) |
| LinkedIn, Laborum | Job alert emails read via IMAP (no site automation) |

## Getting started (Windows, PowerShell)

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
pre-commit install
copy .env.example .env
copy config.example.yaml config.yaml
pytest
```

## Development

```powershell
ruff check .          # lint (includes security rules)
ruff format .         # format
pytest                # tests
pip-audit --skip-editable  # check dependencies for known vulnerabilities
pre-commit run --all-files
```

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/). See [CONTRIBUTING.md](CONTRIBUTING.md).

## Security

See [SECURITY.md](SECURITY.md).
