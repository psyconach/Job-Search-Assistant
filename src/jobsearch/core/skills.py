"""Skills taxonomy built from the master CV inventory, with configurable synonyms.

Each inventory item becomes one :class:`Skill` whose aliases are its Spanish and English
spellings, the name without the parenthetical qualifier ("Lambda (container images)" ->
"Lambda") and each side of a slash ("SuperPoint/LightGlue"). Synonyms add spellings that
postings use for the same skill ("AWS Lambda", "serverless"). Synonyms only widen how a skill
is recognized: they never add a skill that is not in the master CV. When two inventory items
share a spelling (the same tool listed in two categories), the first one listed wins.

Some inventory categories are platforms rather than groups ("AWS", "Azure", "Low-code"), and
postings often tag the platform itself. Those categories also become *umbrella* skills: a tag
that is exactly the platform ("AWS", "Microsoft Azure", "Power Platform") counts as a skill the
master CV has, because the CV lists that platform's services. Umbrellas only answer
:meth:`SkillTaxonomy.lookup` on a whole tag; they are never found inside free text or inside a
longer tag, so "AWS Glue" or a description that mentions AWS does not count.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from jobsearch.core.cv_master import CVMaster
from jobsearch.core.normalize import normalize_text

# Keys are any alias of a skill already in the inventory; values are extra spellings.
DEFAULT_SYNONYMS: Mapping[str, tuple[str, ...]] = {
    "Lambda": ("AWS Lambda", "serverless"),
    "API Gateway": ("Amazon API Gateway", "AWS API Gateway"),
    "DynamoDB": ("Amazon DynamoDB", "AWS DynamoDB"),
    "S3": ("Amazon S3", "AWS S3"),
    "SQS FIFO & DLQ": ("SQS", "Amazon SQS", "AWS SQS"),
    "ECR": ("Amazon ECR",),
    "CloudFormation": ("AWS CloudFormation", "IaC", "infrastructure as code"),
    "CloudWatch": ("Amazon CloudWatch",),
    "API Management": ("Azure API Management", "APIM"),
    "Azure OpenAI": ("Azure OpenAI Service",),
    "Azure DevOps": ("Azure Pipelines", "Azure Repos"),
    "Azure DevOps CI/CD": ("CI/CD", "continuous integration", "integracion continua"),
    "Model Context Protocol": ("MCP",),
    "REST APIs": ("REST", "RESTful", "API REST"),
    "Node.js": ("Node", "NodeJS"),
    "TypeScript": ("TS",),
    "JavaScript": ("JS",),
    "SQL Server": ("MSSQL", "Microsoft SQL Server"),
    "Docker": ("containers", "contenedores"),
    "Power Automate": ("Microsoft Power Automate",),
    "Power Apps": ("PowerApps", "Microsoft Power Apps"),
}

# Inventory categories (Spanish or English name, with or without a qualifier in parentheses)
# that are platforms, with extra spellings postings use for them. A category the master CV does
# not have is skipped.
DEFAULT_UMBRELLAS: Mapping[str, tuple[str, ...]] = {
    "AWS": ("Amazon Web Services",),
    "Azure": ("Microsoft Azure",),
    "Low-code": ("Power Platform", "Microsoft Power Platform"),
}


class Skill(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str  # English spelling from the inventory (the category name for an umbrella)
    name_es: str
    category: str  # English category name
    aliases: frozenset[str]  # normalized spellings
    umbrella: bool = False  # a whole platform category ("AWS"), matched only by exact tag


_PARENTHETICAL = re.compile(r"\s*\([^)]*\)")


def _spellings(item: str) -> set[str]:
    base = _PARENTHETICAL.sub("", item).strip()
    spellings = {item, base}
    if "/" in base:
        spellings.update(part.strip() for part in base.split("/"))
    return {normalize_text(spelling) for spelling in spellings if normalize_text(spelling)}


class SkillTaxonomy:
    """Lookup of master-CV skills by any of their spellings."""

    def __init__(self, skills: Iterable[Skill], umbrellas: Iterable[Skill] = ()) -> None:
        self.skills: tuple[Skill, ...] = tuple(skills)
        self.umbrellas: tuple[Skill, ...] = tuple(umbrellas)
        self._by_alias: dict[str, Skill] = {}
        for skill in self.skills:
            for alias in skill.aliases:
                self._by_alias.setdefault(alias, skill)
        self._umbrella_by_alias: dict[str, Skill] = {}
        for umbrella in self.umbrellas:
            for alias in umbrella.aliases:
                self._umbrella_by_alias.setdefault(alias, umbrella)
        # Longest aliases first so "Azure DevOps CI/CD" wins over "Azure DevOps".
        self._aliases_by_length = sorted(self._by_alias, key=len, reverse=True)

    @classmethod
    def from_cv(
        cls,
        cv: CVMaster,
        synonyms: Mapping[str, Iterable[str]] | None = None,
        umbrellas: Mapping[str, Iterable[str]] = DEFAULT_UMBRELLAS,
    ) -> SkillTaxonomy:
        merged: dict[str, set[str]] = {}
        for source in (DEFAULT_SYNONYMS, synonyms or {}):
            for key, values in source.items():
                merged.setdefault(normalize_text(key), set()).update(
                    normalize_text(value) for value in values
                )
        skills = []
        for category in cv.skills:
            for item_es, item_en in zip(category.items_es, category.items_en, strict=True):
                aliases = _spellings(item_es) | _spellings(item_en)
                for alias in list(aliases):
                    aliases |= merged.get(alias, set())
                skills.append(
                    Skill(
                        name=item_en,
                        name_es=item_es,
                        category=category.name.en,
                        aliases=frozenset(aliases),
                    )
                )
        wanted = {normalize_text(key): values for key, values in umbrellas.items()}
        platforms = []
        for category in cv.skills:
            # "Low-code (Power Platform)" is also compared as "Low-code".
            names = {
                normalize_text(spelling)
                for name in (category.name.es, category.name.en)
                for spelling in (name, _PARENTHETICAL.sub("", name))
            } - {""}
            extra = next((wanted[name] for name in names if name in wanted), None)
            if extra is None or not category.items_en:
                continue
            aliases = names | {normalize_text(value) for value in extra}
            platforms.append(
                Skill(
                    name=category.name.en,
                    name_es=category.name.es,
                    category=category.name.en,
                    aliases=frozenset(alias for alias in aliases if alias),
                    umbrella=True,
                )
            )
        return cls(skills, platforms)

    def lookup(self, term: str) -> Skill | None:
        """The skill a term refers to, or None when the master CV does not have it.

        An inventory item wins over an umbrella category with the same spelling.
        """
        key = normalize_text(term)
        return self._by_alias.get(key) or self._umbrella_by_alias.get(key)

    def find_in_text(self, text: str) -> list[Skill]:
        """Skills mentioned in a free text (e.g. a posting), in order of first appearance.

        Longer spellings are matched first and the words they cover are not reused, so
        "SQL Server" does not also count as "SQL" and "Node.js" does not count as "JS".
        """
        haystack = f" {normalize_text(text)} "
        taken = [False] * len(haystack)
        found: dict[Skill, int] = {}
        for alias in self._aliases_by_length:
            needle = f" {alias} "
            start = haystack.find(needle)
            while start != -1:
                span = range(start + 1, start + len(needle) - 1)
                if not any(taken[i] for i in span):
                    for i in span:
                        taken[i] = True
                    skill = self._by_alias[alias]
                    found[skill] = min(found.get(skill, start), start)
                start = haystack.find(needle, start + 1)
        return sorted(found, key=found.__getitem__)


def load_synonyms(path: Path) -> dict[str, list[str]]:
    """Read extra synonyms from the ``skills.synonyms`` mapping of a YAML config file."""
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    synonyms = (data.get("skills") or {}).get("synonyms") or {}
    if not isinstance(synonyms, dict):
        raise ValueError(f"{path}: 'skills.synonyms' must be a mapping of skill -> list")
    return {str(key): [str(value) for value in values or []] for key, values in synonyms.items()}
