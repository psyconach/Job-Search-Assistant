"""Generate a tailored CV PDF for one posting.

Usage::

    python -m jobsearch.cv posting.txt --company "Acme" --country CL
    python -m jobsearch.cv posting.txt --variant A --lang en --country US

The posting is a plain-text file with its description. Contact details come from ``.env``
(``CV_FULL_NAME``, ``CV_EMAIL``...) and the PDF is written to ``CV_OUTPUT_DIR`` (by default
``~/.jobsearch/cv``, outside the repository).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from jobsearch.config import Settings, get_settings
from jobsearch.core.cv_master import CVFormatError, Language, load_cv_master
from jobsearch.core.skills import SkillTaxonomy, load_synonyms
from jobsearch.cv.pdf import Contact, render_pdf
from jobsearch.cv.tailor import cv_filename, tailor_cv


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m jobsearch.cv", description=__doc__)
    parser.add_argument("posting", type=Path, help="plain-text file with the posting")
    parser.add_argument("--variant", help="master CV variant (A-E); suggested when omitted")
    parser.add_argument("--lang", choices=[lang.value for lang in Language])
    parser.add_argument("--country", help="posting country, e.g. CL or US (photo and page size)")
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


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = get_settings()
    try:
        master = load_cv_master(args.cv or settings.cv_master_path)
        offer_text = args.posting.read_text(encoding="utf-8")
        taxonomy = SkillTaxonomy.from_cv(master, load_synonyms(settings.config_path))
        tailored = tailor_cv(
            master,
            taxonomy,
            offer_text,
            variant_id=args.variant,
            language=args.lang,
            country=args.country,
        )
    except (CVFormatError, OSError, KeyError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    contact = _contact(settings, tailored.language)
    output_dir = args.out or settings.cv_output_dir
    output = output_dir / cv_filename(settings.cv_full_name, tailored.variant_id, args.company)
    pages = render_pdf(tailored, contact, output, photo_path=settings.cv_photo_path)

    print(f"Variant: {tailored.variant_id} {tailored.variant_name} ({tailored.variant_reason})")
    print(f"Language: {tailored.language.value} | photo: {'yes' if tailored.photo else 'no'}")
    print(f"Bullets: {', '.join(tailored.bullet_ids)}")
    print(f"Posting keywords backed by the master CV: {', '.join(tailored.matched_keywords)}")
    print(f"Pages: {pages}")
    print(f"PDF: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
