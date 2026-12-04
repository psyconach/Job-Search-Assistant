import pytest

from jobsearch.core.normalize import (
    canonical_url,
    content_key,
    normalize_company,
    normalize_title,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Desarrollador/a Backend Python (Sr.)", "desarrollador a backend python sr"),
        ("  Ingeniero   de Datos ", "ingeniero de datos"),
        ("DESARROLLADOR BACKEND – PYTHON", "desarrollador backend python"),
    ],
)
def test_normalize_title(raw, expected):
    assert normalize_title(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["Acme SpA", "ACME S.p.A.", "Acme", "acme ltda.", "Acme Inc"],
)
def test_normalize_company_drops_legal_suffixes(raw):
    assert normalize_company(raw) == "acme"


def test_normalize_company_keeps_single_word_suffix_like_names():
    assert normalize_company("SA") == "sa"


def test_canonical_url_drops_tracking_fragment_and_trailing_slash():
    url = "HTTPS://Example.com/jobs/123/?utm_source=x&b=2&a=1&gclid=abc#apply"
    assert canonical_url(url) == "https://example.com/jobs/123?a=1&b=2"


def test_canonical_url_keeps_identifying_params():
    assert canonical_url("https://example.com/view?id=42") == "https://example.com/view?id=42"


def test_content_key_ignores_formatting_but_not_content():
    base = content_key("Acme SpA", "Desarrollador Backend", "Build APIs.")
    assert content_key("ACME S.A.", "desarrollador  backend", "build apis") == base
    assert content_key("Acme SpA", "Desarrollador Backend Sr", "Build APIs.") != base
    assert content_key("Acme SpA", "Desarrollador Backend", "Build APIs and UIs.") != base
