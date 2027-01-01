"""Omnigent's own skills for Omni Agents: read-only, shipped with the package.

Each folder here is a skill: ``<name>/SKILL.md`` with front matter giving its ``name``
(the folder's) and a ``description`` saying when to load it. They carry the procedures,
so the always-loaded guidance only says when to load each one. Only the package changes
them; writes and deletes of an agent's skills refuse their names
(:func:`refuse_system_skill`).
"""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from omnigent.errors import ErrorCode, OmnigentError

logger = logging.getLogger(__name__)

SYSTEM_SKILLS_DIR = Path(__file__).resolve().parent
SKILL_FILE = "SKILL.md"
SKILL_NAME_MAX_CHARS = 64
#: Lowercase words joined by single hyphens, as skill folders are named.
SKILL_NAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
DESCRIPTION_MAX_CHARS = 1_024

#: Every system skill, by folder name. A test keeps it in step with the folders.
SYSTEM_SKILL_NAMES = frozenset(
    {"omni-automations", "omni-learning", "omni-tasks", "omni-work-habits"}
)

SYSTEM_SKILL_REFUSAL = (
    "`{name}` is one of Omnigent's built-in skills, so it can't be changed or deleted. "
    "Save your own version under another name."
)


class SystemSkillError(ValueError):
    """A system skill's folder isn't a valid skill named after itself."""


@dataclass(frozen=True)
class SystemSkill:
    """One system skill: its name, when to load it, and its files by relative path."""

    name: str
    description: str
    files: Mapping[str, str]

    @property
    def body(self) -> str:
        """``SKILL.md`` without its front matter."""
        text = self.files[SKILL_FILE]
        return text[text.find("\n---\n", 4) + 5 :].lstrip("\n")


def is_system_skill(name: object) -> bool:
    """Whether *name* is a system skill's, in any case or spacing a write might send."""
    return isinstance(name, str) and name.strip().lower() in SYSTEM_SKILL_NAMES


def refuse_system_skill(name: object) -> None:
    """:raises OmnigentError: ``FORBIDDEN`` when *name* is a system skill's."""
    if is_system_skill(name):
        assert isinstance(name, str)
        raise OmnigentError(
            SYSTEM_SKILL_REFUSAL.format(name=name.strip().lower()), code=ErrorCode.FORBIDDEN
        )


def parse_front_matter(skill_md: str) -> dict[str, object]:
    """The YAML mapping a ``SKILL.md`` opens with.

    :raises SystemSkillError: Without front matter, or when it isn't a mapping.
    """
    if not skill_md.startswith("---\n"):
        raise SystemSkillError("SKILL.md must open with front matter")
    end = skill_md.find("\n---\n", 4)
    if end == -1:
        raise SystemSkillError("SKILL.md's front matter has no closing ---")
    try:
        parsed = yaml.safe_load(skill_md[4:end])
    except yaml.YAMLError as exc:
        raise SystemSkillError(f"SKILL.md's front matter isn't valid YAML: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SystemSkillError("SKILL.md's front matter must be a mapping")
    return parsed


def validate_front_matter(meta: Mapping[str, object], folder_name: str) -> tuple[str, str]:
    """*meta*'s name and description, checked against the folder it came from.

    :raises SystemSkillError: When the name isn't the folder's or isn't a valid skill
        name, or the description is missing, blank or over :data:`DESCRIPTION_MAX_CHARS`.
    """
    name = meta.get("name")
    description = meta.get("description")
    if (
        not isinstance(name, str)
        or name != folder_name
        or len(name) > SKILL_NAME_MAX_CHARS
        or not SKILL_NAME_PATTERN.fullmatch(name)
    ):
        raise SystemSkillError(f"{folder_name}: front matter must name the skill {folder_name!r}")
    if not isinstance(description, str) or not description.strip():
        raise SystemSkillError(f"{name}: front matter needs a description saying when to load it")
    if len(description) > DESCRIPTION_MAX_CHARS:
        raise SystemSkillError(f"{name}: description is over {DESCRIPTION_MAX_CHARS} characters")
    return name, " ".join(description.split())


def load_system_skill(folder: Path) -> SystemSkill:
    """Read and check one system skill's folder.

    :raises SystemSkillError: For a folder that isn't a valid skill named after itself.
    :raises OSError: When its files can't be read.
    """
    skill_md = (folder / SKILL_FILE).read_text(encoding="utf-8")
    name, description = validate_front_matter(parse_front_matter(skill_md), folder.name)
    files = {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }
    return SystemSkill(name=name, description=description, files=files)


@functools.cache
def system_skills() -> tuple[SystemSkill, ...]:
    """Every system skill, sorted by name, read once.

    A broken folder is logged and left out, so it can't take the agent's own skills
    down with it; the CI test loads each one strictly.
    """
    skills = []
    for name in sorted(SYSTEM_SKILL_NAMES):
        try:
            skills.append(load_system_skill(SYSTEM_SKILLS_DIR / name))
        except (OSError, SystemSkillError):
            logger.exception("System skill %s failed to load; leaving it out", name)
    return tuple(skills)


def system_skill(name: object) -> SystemSkill | None:
    """The system skill named *name*, or ``None``."""
    if not is_system_skill(name):
        return None
    assert isinstance(name, str)
    wanted = name.strip().lower()
    return next((skill for skill in system_skills() if skill.name == wanted), None)
