"""Omnigent's own skills for an Omni Agent's chats: read-only, shipped with the package.

Each folder here is a skill (``<name>/SKILL.md``, front matter with its ``name`` and a
``description`` saying when to load it). They carry the procedure for each of the
agent's modes, so its always-loaded guidance only says when to load one.

They reach a session the way the agent's own skills do: the server adds them to the
init's ``agent_skills`` (:class:`~omnigent.omni_agents.skill_delivery.AgentSkillsProvider`)
and the runner writes them into the folders the Claude and Codex harnesses watch. Only
the package changes them: every write and delete of an agent skill refuses their names
(:func:`refuse_system_skill`), through the tools and the routes alike, and a stored agent
skill with one of their names is never delivered in their place.
"""

from __future__ import annotations

import functools
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from omnigent.errors import ErrorCode, OmnigentError

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from omnigent.omni_agents.skills import AgentSkill

SYSTEM_SKILLS_DIR = Path(__file__).resolve().parent

#: Every system skill, by folder name. A test keeps it in step with the folders.
SYSTEM_SKILL_NAMES = frozenset(
    {
        "omni-agent-chats",
        "omni-automations",
        "omni-board",
        "omni-budget",
        "omni-feedback-and-memory",
        "omni-files",
        "omni-hand-off",
        "omni-new-agent",
        "omni-plate",
        "omni-quick-answers",
        "omni-standing-jobs",
        "omni-tasks",
        "omni-work-habits",
    }
)

#: What a write or delete of a system skill is told.
SYSTEM_SKILL_REFUSAL = (
    "`{name}` is one of Omnigent's built-in skills, so it can't be changed or deleted. "
    "Save your own version under another name."
)


def is_system_skill(name: object) -> bool:
    """Whether *name* is a system skill's, in any case or spacing a write might send."""
    return isinstance(name, str) and name.strip().lower() in SYSTEM_SKILL_NAMES


def refuse_system_skill(name: object) -> None:
    """Raise ``FORBIDDEN`` when *name* is a system skill's.

    :raises OmnigentError: For a system skill's name.
    """
    if is_system_skill(name):
        assert isinstance(name, str)
        raise OmnigentError(
            SYSTEM_SKILL_REFUSAL.format(name=name.strip().lower()), code=ErrorCode.FORBIDDEN
        )


def _front_matter(skill_md: str) -> dict[str, object]:
    if not skill_md.startswith("---\n"):
        raise ValueError("SKILL.md must open with front matter")
    end = skill_md.find("\n---\n", 4)
    if end == -1:
        raise ValueError("SKILL.md's front matter has no closing ---")
    parsed = yaml.safe_load(skill_md[4:end])
    if not isinstance(parsed, dict):
        raise ValueError("SKILL.md's front matter must be a mapping")
    return parsed


def load_system_skill(folder: Path) -> AgentSkill:
    """Read one system skill's folder, checking its front matter as an agent skill's.

    :raises ValueError: For a folder that isn't a valid skill named after itself.
    """
    from omnigent.omni_agents.skills import (
        DESCRIPTION_MAX_CHARS,
        SKILL_FILE,
        SKILL_NAME_MAX_CHARS,
        SKILL_NAME_PATTERN,
        AgentSkill,
    )

    skill_md = (folder / SKILL_FILE).read_text(encoding="utf-8")
    meta = _front_matter(skill_md)
    name = meta.get("name")
    description = meta.get("description")
    if (
        not isinstance(name, str)
        or name != folder.name
        or len(name) > SKILL_NAME_MAX_CHARS
        or not SKILL_NAME_PATTERN.fullmatch(name)
    ):
        raise ValueError(f"{folder.name}: front matter must name the skill {folder.name!r}")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"{name}: front matter needs a description saying when to load it")
    if len(description) > DESCRIPTION_MAX_CHARS:
        raise ValueError(f"{name}: description is over {DESCRIPTION_MAX_CHARS} characters")
    files = {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }
    return AgentSkill(
        name=name,
        description=" ".join(description.split()),
        files=files,
        updated_at=0,
        updated_by=None,
    )


@functools.cache
def system_skills() -> tuple[AgentSkill, ...]:
    """Every system skill, sorted by name. Read once; the package doesn't change.

    A broken folder is logged and left out, so it can't take the person's own skills down
    with it: one failure here would otherwise drop the session's whole skill offer.
    """
    skills = []
    for name in sorted(SYSTEM_SKILL_NAMES):
        try:
            skills.append(load_system_skill(SYSTEM_SKILLS_DIR / name))
        except (OSError, ValueError, yaml.YAMLError):
            logger.exception("System skill %s failed to load; leaving it out", name)
    return tuple(skills)


def system_skill(name: object) -> AgentSkill | None:
    """The system skill named *name*, or ``None``."""
    if not is_system_skill(name):
        return None
    assert isinstance(name, str)
    wanted = name.strip().lower()
    return next((skill for skill in system_skills() if skill.name == wanted), None)
