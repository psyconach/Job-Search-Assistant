"""Fetch postings from a source and store them in the local database.

Usage::

    python -m jobsearch.sources getonboard
    python -m jobsearch.sources getonboard --query python --query django --max-pages 1

Search terms and limits come from ``sources.getonboard`` in ``config.yaml``; command-line
options override them. The database is ``DB_PATH`` (``~/.jobsearch/jobsearch.db`` by default).
"""

from __future__ import annotations

import argparse
import dataclasses
import logging
import sys

import httpx

from jobsearch.config import get_settings
from jobsearch.db import PostingRepository, connect
from jobsearch.sources import getonboard


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m jobsearch.sources", description=__doc__)
    parser.add_argument("source", choices=["getonboard"])
    parser.add_argument("--query", action="append", help="search term (repeatable)")
    parser.add_argument("--max-pages", type=int, help="pages per search term")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    settings = get_settings()
    try:
        config = getonboard.load_search_config(settings.config_path)
        overrides = {}
        if args.query:
            overrides["queries"] = tuple(args.query)
        if args.max_pages is not None:
            overrides["max_pages"] = args.max_pages
        config = dataclasses.replace(config, **overrides)
    except (OSError, ValueError, TypeError) as error:
        print(f"Error in configuration: {error}", file=sys.stderr)
        return 1

    report = getonboard.FetchReport()
    conn = connect(settings.db_path)
    try:
        with getonboard.GetOnBoardClient() as client:
            repo = PostingRepository(conn)
            summary = getonboard.ingest(client.fetch(config, report), repo.save)
    except httpx.HTTPError as error:
        print(f"Error talking to Get on Board: {error}", file=sys.stderr)
        return 1
    finally:
        conn.close()

    print("Source: Get on Board (https://www.getonbrd.com)")
    print(f"Requests: {report.requests} | jobs seen: {report.jobs_seen}")
    print(
        f"New: {summary.created} | already stored: {summary.refreshed} | "
        f"identical reposts: {summary.reposts} | "
        f"possible duplicates from other sources: {summary.possible_duplicates}"
    )
    if report.skipped:
        print(f"Skipped (invalid data): {len(report.skipped)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
