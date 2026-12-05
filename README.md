# jobsearch

**English** · [Español](README.es.md)

Local job search assistant written in Python. It fetches postings from sources with a public API or feed, filters them by stack, salary and work modality, scores each one against a master CV, and shows the results in a local dashboard.

> Status: early development. Posting storage (SQLite), master CV parsing, tailored CV PDFs and the Get on Board, Remote OK and We Work Remotely connectors and the salary, modality and stack filters are in place; the email alerts connector, matching and the dashboard come next.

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

## Fetching postings

Postings come from public APIs (no keys needed). Search terms and limits live under `sources` in `config.yaml`:

```powershell
python -m jobsearch.sources getonboard
python -m jobsearch.sources getonboard --query python --query django --max-pages 1
python -m jobsearch.sources remoteok
python -m jobsearch.sources remoteok --query python --query django
python -m jobsearch.sources weworkremotely
python -m jobsearch.sources weworkremotely --category remote-back-end-programming-jobs --query python
```

Postings are stored in the local database with deduplication (same posting, identical reposts and possible duplicates across sources). Each connector waits between requests, backs off when the API asks it to, sends an honest User-Agent and keeps the link to the original posting, so applications always happen on the source's site:

- **Get on Board:** one search per term, paged; the source is shown as "Get on Board" as its [terms](https://www.getonbrd.com/about/tos#public-api-use) require.
- **Remote OK:** a single feed with the newest ~100 jobs (no search or paging), fetched with one request per run and filtered locally by `sources.remoteok.keywords`. Following the API terms, every posting links back to its page on [Remote OK](https://remoteok.com) and Remote OK is named as the source; its logo is not used.
- **We Work Remotely:** one public RSS feed per category (no search or paging), one request per category in `sources.weworkremotely.categories`, filtered locally by `sources.weworkremotely.keywords` (`--category` and `--query` override them). The feeds refresh hourly, so running it more often gains nothing. As the [feed terms](https://weworkremotely.com/remote-job-rss-feed) ask, every posting links back to its page on We Work Remotely, where applying happens; the name and logo are not used to brand this tool. Since their API terms forbid storing their data, only the title, company, link and date of each job are saved (no description, location or skills).

## Filtering postings

Filters discard stored postings that clearly do not fit, using `salary`, `modality` and `stack` in `config.yaml`. Missing data never discards a posting: it is kept with a flag (no salary, unknown modality, no city named, no skills). Years of experience are never checked, and asking for advanced English only adds a flag.

- **Salary:** the top of the published range, per month, converted to CLP with the fixed `usd_to_clp` rate and reduced to an estimated net pay with `net_ratio` (published salaries are gross), must reach `min_clp_net`.
- **Modality:** remote postings pass; hybrid and on-site postings must name one of the accepted cities, and are discarded when their location is known and is elsewhere.
- **Stack:** at least `min_match` percent of the posting's skills (its tags plus master CV skills found in its text) must be in the master CV. Missing skills above that share do not discard it.

To see how the stored postings fare (nothing is written to the database):

```powershell
python -m jobsearch.core.filters
python -m jobsearch.core.filters --show discarded --source remoteok --limit 50
```

The summary lists discard reasons, flags and the most common missing tags; tags that are not skills can be added to `stack.ignore_tags`.

## Master CV

The master CV is a Markdown file kept outside the repository; set its absolute path in `CV_MASTER_PATH` (`.env`). To check that it parses (variants, bullets by ID, skills), run:

```powershell
python -m jobsearch.core.cv_master
```

The command prints only IDs and counts. Extra skill synonyms go under `skills.synonyms` in `config.yaml`; they only widen how existing skills are recognized and never add new ones.

## Tailored CV (PDF)

Builds a one-page, ATS-friendly PDF (single column, selectable text, standard headings) for one posting, using only pieces of the master CV: the variant's headline, summary and bullets as written, and skills ordered so the ones the posting asks for come first. Nothing is rewritten or invented, and projects whose link is still pending are left out. Save the posting description as a text file and run:

```powershell
python -m jobsearch.cv posting.txt --company "Acme" --country CL
python -m jobsearch.cv posting.txt --variant A --lang en --country US
```

Without `--variant`, the tool suggests the variant whose bullets mention most of the posting's skills (a provisional rule until matching exists); without `--lang`, it uses the posting's language. `--country` decides the photo (never for the US, Canada, the UK, Ireland, Australia or New Zealand) and the page size (Letter for the US and Canada, A4 elsewhere). Contact details come from the `CV_*` variables in `.env`, and the PDF is written to `CV_OUTPUT_DIR` (`~/.jobsearch/cv` by default).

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
