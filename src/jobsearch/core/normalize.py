"""Text and URL normalization used for deduplication."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Query parameters that only track the visitor and never identify the posting.
_TRACKING_PARAMS = frozenset(
    {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "referrer", "trk", "trkinfo"}
)
_TRACKING_PREFIXES = ("utm_",)

# Legal-entity suffixes dropped when comparing company names.
_COMPANY_SUFFIXES = frozenset(
    {"spa", "sa", "ltda", "limitada", "inc", "llc", "ltd", "corp", "gmbh", "sas", "srl", "eirl"}
)

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalize_text(value: str) -> str:
    """Lowercase, strip accents and punctuation, and collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    return _NON_ALNUM.sub(" ", ascii_only.lower()).strip()


def normalize_title(title: str) -> str:
    return normalize_text(title)


def normalize_company(company: str) -> str:
    # Remove dots first so "S.A." and "S.p.A." collapse into "sa" and "spa".
    words = normalize_text(company.replace(".", "")).split()
    while len(words) > 1 and words[-1] in _COMPANY_SUFFIXES:
        words.pop()
    return " ".join(words)


def canonical_url(url: str) -> str:
    """Return a stable form of a posting URL, without tracking parameters or fragment."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    path = parts.path.rstrip("/") or "/"
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in _TRACKING_PARAMS and not key.lower().startswith(_TRACKING_PREFIXES)
    )
    return urlunsplit((parts.scheme.lower(), host, path, urlencode(query), ""))


def content_key(company: str, title: str, description: str) -> str:
    """Fingerprint of what a posting says, ignoring case, accents, punctuation and spacing."""
    parts = (normalize_company(company), normalize_title(title), normalize_text(description))
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
