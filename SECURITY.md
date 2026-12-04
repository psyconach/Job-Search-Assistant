# Security

## Secrets

- Credentials (IMAP, API keys) are read from environment variables or a local `.env` file. `.env` is git-ignored and blocked by a pre-commit hook.
- Use an email **app password** with the minimum scope needed, never the main account password.
- If a secret is ever committed, rotate it immediately; rewriting history is not enough.

## Personal data

- The master CV, generated documents and the SQLite database are personal data. They live outside the repository or in git-ignored folders (`data/`, `output/`).
- Tests use fictitious data only.

## Automation boundaries

- No application is ever submitted automatically.
- No CAPTCHA solving or bot-detection evasion. If a site presents a challenge, automation stops and hands control to the user.
- Each source has its own rate limit and an honest User-Agent; terms of use are respected.

## Checks

- `ruff` with security rules (`S`, bandit-based) on every commit.
- `pip-audit` for known vulnerabilities in dependencies.
- `pre-commit` hooks: private key detection, large files, forbidden files.

## Reporting

This is a personal project. To report a problem, open a private issue or contact the maintainer directly.
