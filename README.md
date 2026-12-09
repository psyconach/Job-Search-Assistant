# jobsearch

**English** · [Español](README.es.md)

Local job search assistant written in Python. It fetches postings from sources with a public API or feed, filters them by stack, salary and work modality, scores each one against a master CV, and shows the results in a local dashboard.

> Status: early development. Posting storage (SQLite), master CV parsing, tailored CV PDFs, the Get on Board, Remote OK and We Work Remotely connectors, the salary, modality and stack filters and the match score are in place; the email alerts connector and the dashboard come next.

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
python -m jobsearch.sources remotive
python -m jobsearch.sources himalayas --query python --max-pages 2
python -m jobsearch.sources jobicy
```

Postings are stored in the local database with deduplication (same posting, identical reposts and possible duplicates across sources). Each connector waits between requests, backs off when the API asks it to, sends an honest User-Agent and keeps the link to the original posting, so applications always happen on the source's site:

- **Get on Board:** one search per term, paged; the source is shown as "Get on Board" as its [terms](https://www.getonbrd.com/about/tos#public-api-use) require.
- **Remote OK:** a single feed with the newest ~100 jobs (no search or paging), fetched with one request per run and filtered locally by `sources.remoteok.keywords`. Following the API terms, every posting links back to its page on [Remote OK](https://remoteok.com) and Remote OK is named as the source; its logo is not used.
- **We Work Remotely:** one public RSS feed per category (no search or paging), one request per category in `sources.weworkremotely.categories`, filtered locally by `sources.weworkremotely.keywords` (`--category` and `--query` override them). The feeds refresh hourly, so running it more often gains nothing. As the [feed terms](https://weworkremotely.com/remote-job-rss-feed) ask, every posting links back to its page on We Work Remotely, where applying happens; the name and logo are not used to brand this tool. Since their API terms forbid storing their data, only the title, company, link and date of each job are saved (no description, location or skills).
- **Remotive, Himalayas and Jobicy:** public APIs without a key. Each posting keeps its source and the link to the job on that site, nothing is passed on to other sites, and every answer is cached in `cache/` next to the database for as long as each source asks (Remotive 6 h, as it allows 4 requests a day and publishes jobs 24 h late; Himalayas and Jobicy 1 h). Jobs past their closing date are not stored, and the panel hides stored ones once they close. These APIs give no skill tags, so their jobs have no stack match yet.

## Filtering postings

Filters discard stored postings that clearly do not fit, using `salary`, `modality` and `stack` in `config.yaml`. Missing data never discards a posting: it is kept with a flag (no salary, unknown modality, no city named, no skills). Years of experience are never checked, and asking for advanced English only adds a flag.

- **Salary:** the top of the published range, per month, converted to CLP with the fixed `usd_to_clp` rate and reduced to an estimated net pay with `net_ratio` (published salaries are gross), must reach `min_clp_net`.
- **Modality:** remote postings pass; hybrid and on-site postings must name one of the accepted cities, and are discarded when their location is known and is elsewhere.
- **Stack:** at least `min_match` percent of the posting's skills (its tags plus master CV skills found in its text) must be in the master CV. Missing skills above that share do not discard it. A tag that names a whole platform of the master CV (`AWS`, `Azure`, `Power Platform`) counts, because the CV lists its services; a longer tag such as `AWS Glue` does not. A posting without skill tags has an unknown share: its text shows which CV skills it mentions, never which ones are missing.

To see how the stored postings fare (nothing is written to the database):

```powershell
python -m jobsearch.core.filters
python -m jobsearch.core.filters --show discarded --source remoteok --limit 50
```

The summary lists discard reasons, flags and the most common missing tags; tags that are not skills can be added to `stack.ignore_tags`.

## Matching postings

Each posting gets a match score from 0 to 100 and a suggested master CV variant (A-E):

- **Score:** `skills_weight` (0.7) times the stack share above, plus the rest times a role fit: 100 when the title names a term of a variant's "use for" column in the master CV (for example "Backend", "AI Engineer", "Full Stack"), 50 otherwise. A posting is suggested when it passes the filters and reaches `match.threshold` (65). Postings with an unknown stack share (no skill tags, as in We Work Remotely) get no score.
- **Variant:** the one whose "use for" terms the title names most; ties go to the variant that shows more of the posting's skills (its skill categories, headline, summary and bullets), then to the first one listed.

```powershell
python -m jobsearch.core.matcher --dry-run
python -m jobsearch.core.matcher --show kept --source getonboard --limit 50
```

Without `--dry-run`, the results are saved in the `matches` table (one row per posting, replaced on every run) for the dashboard. Each row keeps the breakdown: stack share, role fit, variant and why, matched and missing skills, and the CV skills the variant does not show.

## Panel

A local page with the stored postings ranked by match, opened in your browser. It runs only on this computer (`127.0.0.1`) and sends no usage statistics.

```powershell
python -m jobsearch.panel
python -m jobsearch.panel --port 8502 --no-browser
```

The match % is the one from the last `python -m jobsearch.core.matcher` run; the filters are applied with your current `config.yaml`, and the postings that fail them are hidden unless you ask to see them. Postings you applied to or discarded (and identical reposts of them) are hidden. Pick a row to see the match breakdown (CV variant, skills that match and that are missing) and mark it as **Descartar** (discarded) or **Postulé** (applied): that status is the only thing the panel writes. Stop it with Ctrl+C.

## Master CV

The master CV is a Markdown file kept outside the repository; set its absolute path in `CV_MASTER_PATH` (`.env`). To check that it parses (variants, bullets by ID, skills), run:

```powershell
python -m jobsearch.core.cv_master
```

The command prints only IDs and counts. Extra skill synonyms go under `skills.synonyms` in `config.yaml`; they only widen how existing skills are recognized and never add new ones.

## Tailored CV (PDF)

Builds a one-page, ATS-friendly PDF for one posting with the master CV's ATS template: single column, selectable text, no photo, US Letter, 2 cm margins, Calibri 11 pt (Carlito where Calibri is missing; Helvetica with a warning if neither is installed), and the sections SUMMARY, EXPERIENCE, PROJECTS, EDUCATION, SKILLS and LANGUAGES (CERTIFICATIONS only when there is one). It uses only pieces of the master CV: the variant's headline, summary and bullets as written, the city and modality line of its header, the fixed projects plus up to two published own projects that fit the posting best, and at most five skill lines in the variant's order (short names, the posting's skills first; the optional Consulting line only when the posting asks for client work). Nothing is rewritten or invented, and projects whose link is still pending are left out. When the CV does not fit on one page, it trims in the template's order (Consulting line, internship down to one line, skill categories the posting does not ask for, the technical bullet that fits least) and prints what it trimmed; letter size, margins and spacing never shrink. Save the posting description as a text file and run:

```powershell
python -m jobsearch.cv posting.txt --company "Acme"
python -m jobsearch.cv posting.txt --variant A --lang en
python -m jobsearch.cv --posting-id 29
```

`--posting-id` builds the CV for a stored posting (ids are listed by the matcher), using its title, tags and company. Without `--variant`, the tool suggests a variant with the matcher's rule, so a stored posting gets the same variant as its match; without `--lang`, it uses the posting's language. Contact details come from the `CV_*` variables in `.env` (`CV_LOCATION_ES`/`CV_LOCATION_EN` only when the master CV has no header section), and the PDF is written to `CV_OUTPUT_DIR` (`~/.jobsearch/cv` by default).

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
