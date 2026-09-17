"""Review skills: ``<name>/SKILL.md`` files with YAML frontmatter, in the Claude Code layout."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from .errors import ReviewerError

SKILL_FILE = "SKILL.md"

_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(?P<metadata>.*?)^---[ \t]*\r?$\n?", re.DOTALL | re.MULTILINE)


class SkillError(ReviewerError):
    """The skills directory or a skill file is missing or invalid."""


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    path: Path


def load_skills(directory: Path, names: Sequence[str] = ()) -> list[Skill]:
    """Load the skills named ``names`` from ``directory``, in that order; all skills when empty."""
    if not directory.is_dir():
        raise SkillError(f"Skills directory not found: {directory}")
    available: dict[str, Skill] = {}
    for path in sorted(directory.glob(f"*/{SKILL_FILE}")):
        skill = _read_skill(path)
        if skill.name in available:
            raise SkillError(f"Skill '{skill.name}' is defined twice: {available[skill.name].path} and {path}")
        available[skill.name] = skill
    if not names:
        return list(available.values())
    missing = [name for name in names if name not in available]
    if missing:
        raise SkillError(
            f"Skills not found in {directory}: {', '.join(missing)}; available: {', '.join(available) or 'none'}"
        )
    return [available[name] for name in dict.fromkeys(names)]


def _read_skill(path: Path) -> Skill:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise SkillError(f"Cannot read {path}: {error}") from None
    match = _FRONTMATTER.match(text)
    if match is None:
        return Skill(path.parent.name, "", text, path)
    try:
        metadata = yaml.safe_load(match["metadata"]) or {}
    except yaml.YAMLError:
        raise SkillError(f"Invalid YAML frontmatter in {path}") from None
    if not isinstance(metadata, dict):
        raise SkillError(f"Frontmatter in {path} is not a mapping")
    return Skill(
        name=str(metadata.get("name") or path.parent.name),
        description=" ".join(str(metadata.get("description") or "").split()),
        body=text[match.end() :].lstrip("\n"),
        path=path,
    )
