"""Fetch postings from a source and store them in the local database.

Usage::

    python -m jobsearch.sources getonboard
    python -m jobsearch.sources getonboard --query python --query django --max-pages 1
    python -m jobsearch.sources remoteok
    python -m jobsearch.sources remoteok --query python --query django
    python -m jobsearch.sources weworkremotely
    python -m jobsearch.sources weworkremotely --category remote-back-end-programming-jobs

Search terms and limits come from ``sources.<name>`` in ``config.yaml``; command-line options
override them (for Remote OK and We Work Remotely, ``--query`` replaces the keywords used to
filter their feeds). The database is ``DB_PATH`` (``~/.jobsearch/jobsearch.db`` by default).
"""

from __future__ import annotations

import argparse
import dataclasses
import logging
import sys
from pathlib import Path
from typing import Any

import httpx

from jobsearch.config import get_settings
from jobsearch.db import PostingRepository, connect
from jobsearch.sources import getonboard, remoteok, weworkremotely
from jobsearch.sources.common import ingest

_NAMES = {
    "getonboard": "Get on Board",
    "remoteok": "Remote OK",
    "weworkremotely": "We Work Remotely",
}
_SITES = {
    "getonboard": "https://www.getonbrd.com",
    "remoteok": remoteok.SITE_URL,
    "weworkremotely": weworkremotely.SITE_URL,
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m jobsearch.sources", description=__doc__)
    parser.add_argument("source", choices=sorted(_NAMES))
    parser.add_argument("--query", action="append", help="search term or keyword (repeatable)")
    parser.add_argument("--max-pages", type=int, help="pages per search term (Get on Board)")
    parser.add_argument(
        "--category", action="append", help="feed category (We Work Remotely, repeatable)"
    )
    return parser


def _build(args: argparse.Namespace, config_path: Path) -> tuple[Any, Any, Any]:
    """Client, config and report for the chosen source."""
    overrides: dict[str, Any] = {}
    if args.category and args.source != "weworkremotely":
        raise ValueError("--category only applies to We Work Remotely")
    if args.source == "weworkremotely":
        if args.max_pages is not None:
            raise ValueError(
                "--max-pages does not apply to We Work Remotely (feeds have no paging)"
            )
        config = weworkremotely.load_feed_config(config_path)
        if args.query:
            overrides["keywords"] = tuple(args.query)
        if args.category:
            overrides["categories"] = tuple(args.category)
        config = dataclasses.replace(config, **overrides)
        return weworkremotely.WeWorkRemotelyClient(), config, weworkremotely.FetchReport()

    if args.source == "remoteok":
        if args.max_pages is not None:
            raise ValueError("--max-pages does not apply to Remote OK (single feed, no paging)")
        config = remoteok.load_feed_config(config_path)
        if args.query:
            config = dataclasses.replace(config, keywords=tuple(args.query))
        return remoteok.RemoteOKClient(), config, remoteok.FetchReport()

    config = getonboard.load_search_config(config_path)
    if args.query:
        overrides["queries"] = tuple(args.query)
    if args.max_pages is not None:
        overrides["max_pages"] = args.max_pages
    config = dataclasses.replace(config, **overrides)
    return getonboard.GetOnBoardClient(), config, getonboard.FetchReport()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    settings = get_settings()
    name = _NAMES[args.source]
    try:
        client, config, report = _build(args, settings.config_path)
    except (OSError, ValueError, TypeError) as error:
        print(f"Error in configuration: {error}", file=sys.stderr)
        return 1

    conn = connect(settings.db_path)
    try:
        with client:
            repo = PostingRepository(conn)
            summary = ingest(client.fetch(config, report), repo.save)
    except (httpx.HTTPError, ValueError) as error:
        print(f"Error talking to {name}: {error}", file=sys.stderr)
        return 1
    finally:
        conn.close()

    print(f"Source: {name} ({_SITES[args.source]})")
    seen = f"Requests: {report.requests} | jobs seen: {report.jobs_seen}"
    if hasattr(report, "filtered_out"):
        seen += f" | not matching keywords: {report.filtered_out}"
    print(seen)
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
