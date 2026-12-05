"""Helpers shared by the source connectors: HTML to text, polite HTTP and storage."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

import httpx

from jobsearch import __version__
from jobsearch.core.models import JobPosting

USER_AGENT = f"jobsearch/{__version__} (personal job search assistant; low volume)"


class _TextExtractor(HTMLParser):
    _BLOCKS = frozenset({"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "tr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._BLOCKS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(html: str | None) -> str:
    """Plain text from an HTML snippet: one line per block, no empty lines."""
    if not html:
        return ""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line and line != "-")


def retry_after(response: httpx.Response, default: float) -> float:
    """Seconds to wait from a `Retry-After` header (at least 1), or `default`."""
    try:
        return max(float(response.headers.get("Retry-After", "")), 1.0)
    except ValueError:
        return default


@dataclass
class IngestSummary:
    created: int = 0
    refreshed: int = 0
    reposts: int = 0
    possible_duplicates: int = 0


def ingest(postings: Iterable[JobPosting], save: Callable[[JobPosting], Any]) -> IngestSummary:
    """Store postings with `save` (usually `PostingRepository.save`) and count the outcomes."""
    summary = IngestSummary()
    for posting in postings:
        result = save(posting)
        if not result.created:
            summary.refreshed += 1
            continue
        summary.created += 1
        summary.reposts += result.reposted_from is not None
        summary.possible_duplicates += result.possible_duplicate_of is not None
    return summary
