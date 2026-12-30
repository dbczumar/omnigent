"""Where an Omni Agent's rules live: the always-loaded guidance, a system skill or a tool.

The always-loaded guidance keeps identity, voice, the hard rules and when to load each
skill. A rule's procedure lives in the system skill for its kind of work, and a tool's
description carries that tool's per-call mechanics. Tests that pin a rule read it from
its home through these helpers.
"""

from __future__ import annotations

import json
import re
from typing import Any

from omnigent.omni_agents.guidance import DEFAULT_AGENT_PURPOSE, OMNI_GUIDANCE
from omnigent.omni_agents.system_skills import SYSTEM_SKILLS_DIR, load_system_skill
from omnigent.omni_agents.tools import OmniTaskTools
from omnigent.tools.builtins.scheduled_tasks import SysScheduledTaskCreateTool
from omnigent.tools.builtins.session_message import SysSessionMessageTool


def flat(text: str) -> str:
    """*text* with every run of whitespace, line breaks included, as one space."""
    return " ".join(text.split())


def always_loaded(name: str = "Omni", purpose: str = DEFAULT_AGENT_PURPOSE) -> str:
    """Omni's always-loaded text, as a person's chat gets it, before the built-in list."""
    return OMNI_GUIDANCE.format(name=name, purpose=purpose)


def skill_text(name: str) -> str:
    """A system skill's instructions, flattened so a phrase can span its line breaks."""
    return flat(load_system_skill(SYSTEM_SKILLS_DIR / name).instructions)


def home_text(home: str) -> str:
    """Flattened text of a rule's home: ``skill:<name>`` or ``tool:<name>``."""
    kind, _, name = home.partition(":")
    if kind == "skill":
        return skill_text(name)
    if kind == "tool":
        # Schemas are JSON, so a quotation in a description arrives escaped.
        return tool_description(name).replace('\\"', '"')
    raise ValueError(f"Not a rule home: {home!r}")


def assert_lives_in(home: str, *phrases: str) -> None:
    """Each phrase is in the skill or tool that owns the rule, not only in some other text."""
    text = home_text(home)
    missing = [phrase for phrase in phrases if flat(phrase) not in text]
    assert not missing, f"Not in {home}: {missing}"


def assert_skill_copies(skill: str, constant: str) -> None:
    """A shared guidance block is the skill's own text too, with its headings one level down."""
    body = re.sub(r"(?m)^### ", "## ", constant)
    assert flat(body) in skill_text(skill), f"{skill} doesn't carry the shared block"


def tool_description(tool: str) -> str:
    """A tool's full schema or description as JSON, flattened."""
    if tool == "sys_scheduled_task_create":
        described: Any = json.dumps(SysScheduledTaskCreateTool().get_schema(), ensure_ascii=False)
    elif tool == "sys_session_message":
        described = SysSessionMessageTool.description()
    else:
        tools = OmniTaskTools(None, board_tools=object())  # type: ignore[arg-type]
        [schema] = [schema for schema in tools.tools() if schema["name"] == tool]
        described = json.dumps(schema, ensure_ascii=False)
    return flat(described)
