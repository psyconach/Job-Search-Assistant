"""Generate a tailored CV PDF for one posting.

Usage::

    python -m jobsearch.cv posting.txt --company "Acme"
    python -m jobsearch.cv posting.txt --variant A --lang en
    python -m jobsearch.cv --posting-id 29

The posting is a plain-text file with its description, or the id of a stored posting (as listed
by ``python -m jobsearch.core.matcher``), which also gives the title, tags and company and gets
the same variant as its match. The CV follows the master CV's ATS template (US Letter, one
page, no photo); the city and modality line comes from its ``## Encabezado`` section. Contact
details come from ``.env`` (``CV_FULL_NAME``, ``CV_EMAIL``...) and the PDF is written to
``CV_OUTPUT_DIR`` (by default ``~/.jobsearch/cv``, outside the repository).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from jobsearch.config import Settings, get_settings
from jobsearch.core.cv_master import CVFormatError, Language, load_cv_master
from jobsearch.core.filters import load_filter_config, posting_skills
from jobsearch.core.models import StoredPosting
from jobsearch.core.skills import SkillTaxonomy, load_synonyms
from jobsearch.cv.pdf import Contact, render_pdf
from jobsearch.cv.tailor import cv_filename, tailor_cv
from jobsearch.db import PostingRepository, connect


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m jobsearch.cv", description=__doc__)
    parser.add_argument("posting", type=Path, nargs="?", help="plain-text file with the posting")
    parser.add_argument("--posting-id", type=int, help="id of a stored posting instead of a file")
    parser.add_argument("--variant", help="master CV variant (A-E); suggested when omitted")
    parser.add_argument("--lang", choices=[lang.value for lang in Language])
    parser.add_argument("--company", help="company name, used in the file name")
    parser.add_argument("--cv", type=Path, help="master CV path (default: CV_MASTER_PATH)")
    parser.add_argument("--out", type=Path, help="output folder (default: CV_OUTPUT_DIR)")
    return parser


def _contact(settings: Settings, language: Language) -> Contact:
    location = settings.cv_location_es if language is Language.ES else settings.cv_location_en
    return Contact(
        full_name=settings.cv_full_name or "Your Name",
        location=location,
        phone=settings.cv_phone,
        email=settings.cv_email,
        linkedin=settings.cv_linkedin,
        github=settings.cv_github,
    )


def _stored_posting(settings: Settings, posting_id: int) -> StoredPosting:
    if not settings.db_path.is_file():
        raise FileNotFoundError(f"no database at {settings.db_path}; fetch postings first")
    conn = connect(settings.db_path)
    try:
        posting = PostingRepository(conn).get(posting_id)
    finally:
        conn.close()
    if posting is None:
        raise LookupError(f"no stored posting with id {posting_id}")
    return posting


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if (args.posting is None) == (args.posting_id is None):
        parser.error("give either a posting text file or --posting-id")
    settings = get_settings()
    company = args.company
    try:
        master = load_cv_master(args.cv or settings.cv_master_path)
        taxonomy = SkillTaxonomy.from_cv(master, load_synonyms(settings.config_path))
        if args.posting_id is None:
            title, skills = "", None
            offer_text = args.posting.read_text(encoding="utf-8")
        else:
            posting = _stored_posting(settings, args.posting_id)
            ignore_tags = load_filter_config(settings.config_path).stack.ignore_tags
            title = posting.title
            skills = posting_skills(posting, taxonomy, ignore_tags).matched
            offer_text = f"{posting.title}\n{posting.description}"
            company = company or posting.company
        tailored = tailor_cv(
            master,
            taxonomy,
            offer_text,
            title=title,
            skills=skills,
            variant_id=args.variant,
            language=args.lang,
        )
    except (CVFormatError, OSError, LookupError, ValueError, TypeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    contact = _contact(settings, tailored.language)
    output_dir = args.out or settings.cv_output_dir
    output = output_dir / cv_filename(settings.cv_full_name, tailored.variant_id, company)
    result = render_pdf(tailored, contact, output)

    print(f"Variant: {tailored.variant_id} {tailored.variant_name} ({tailored.variant_reason})")
    print(f"Language: {tailored.language.value} | font: {result.font.family}")
    if result.font.warning:
        print(f"Warning: {result.font.warning}", file=sys.stderr)
    print(f"Bullets: {', '.join(result.cv.bullet_ids)}")
    print(f"Posting keywords backed by the master CV: {', '.join(tailored.matched_keywords)}")
    print(f"Trimmed to fit one page: {', '.join(result.trimmed) or 'nothing'}")
    print(f"Pages: {result.pages}")
    if result.pages > 1:
        print("Warning: the CV does not fit on one page", file=sys.stderr)
    print(f"PDF: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
