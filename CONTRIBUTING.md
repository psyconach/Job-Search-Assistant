# Contributing

## Workflow

- One issue per branch: `feat/JOB-001-short-topic`, `fix/JOB-014-short-topic`, `chore/SETUP-001-short-topic`.
- Keep changes small and covered by tests.
- Run `pre-commit run --all-files` and `pytest` before committing.

## Commit messages

[Conventional Commits](https://www.conventionalcommits.org/), in English, imperative mood, subject up to 72 characters:

```
<type>(<scope>): <summary>

<optional body: what and why>

Refs: <ISSUE-ID>
```

Types: `feat`, `fix`, `refactor`, `test`, `docs`, `chore`, `ci`, `build`, `perf`.

Examples:

```
feat(sources): add Get on Board connector
fix(filters): keep postings without salary when configured
chore(setup): add initial project skeleton
```

Do not add `Co-Authored-By` trailers or tool signatures.
