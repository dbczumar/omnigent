"""A person's saved preferences, last in their chat's startup text.

Preferences rank below the agent's rules (its mandate) and its skills, and apply only
to the person who saved them, so only that person's own chat with the agent gets
them. A request made now wins over them for that task only; the guidance says so,
and nothing here changes a saved preference when that happens.

They're read from the person's own long-term memory, the one entry at
:func:`omnigent.omni_agents.memory.preferences_path` for the agent, in full (an entry
holds at most 16 KB, which the startup text's budget leaves room for).
:func:`set_preference_source` swaps the reader, for tests.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.background import background_scope
from omnigent.factory.instructions import fenced_data
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.memory import preferences_path
from omnigent.omni_agents.scope import front_lead_scope
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MemoryActor

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: Where the section starts; the person it's for follows.
PREFERENCES_HEADING = "## Saved preferences of "

#: Reads one person's saved preferences on an agent: ``(factory, project, person)`` to
#: their text, or ``None`` when they have none.
PreferenceSource = Callable[["FactoryRuntime", "Project", str], "str | None"]


def read_preferences(factory: FactoryRuntime, project: Project, person: str) -> str | None:
    """*person*'s saved preferences for agent *project*, or ``None``.

    ``None`` too when memory is off on the server or the person turned it off.
    """
    store = factory.personal_memory(person)
    if store is None:
        return None
    entry = store.get(MemoryActor(ACTOR_TYPE_USER, person), preferences_path(project.id))
    return entry.content if entry is not None else None


_source: PreferenceSource = read_preferences
_source_lock = threading.Lock()

_UNSAFE_NAME = re.compile(r"[^\w@.+-]+")


def set_preference_source(source: PreferenceSource) -> Callable[[], None]:
    """Read preferences from *source*; returns the call that puts the previous one back."""
    global _source
    with _source_lock:
        previous, _source = _source, source

    def restore() -> None:
        global _source
        with _source_lock:
            _source = previous

    return restore


def preferences_block(person: str, text: str) -> str:
    """The labeled, fenced section for *person*'s saved preferences."""
    # The name comes from sign-in, but a heading must stay on one line.
    name = _UNSAFE_NAME.sub(" ", person).strip() or "this person"
    return (
        f"{PREFERENCES_HEADING}{name} (apply only to {name}'s requests, below the agent's "
        "rules)\n"
        f"These are {name}'s saved preferences. Follow them for {name}'s requests only. "
        f"When {name} asks for something different now, do that for that task only, keep "
        "the preference as saved, and don't save the request as a new preference.\n\n"
        + fenced_data("PREFERENCES", f"{name}'s saved preferences", text.strip())
    )


class OmniPreferencesInstructionsProvider:
    """A person's saved preferences, for their own chat with an active agent.

    Registered after the skills provider, so the preferences close the startup text.

    :param runtime: The server's Factory runtime, for its project and scope reads.
    """

    for_sdk_harnesses = True

    def __init__(self, runtime: FactoryRuntime) -> None:
        self._runtime = runtime

    def applies(self, conversation: Conversation) -> bool:
        """Only sessions in a project, outside a role, while Factory may be on. Reads nothing."""
        return (
            bool(conversation.project_id)
            and not (conversation.labels or {}).get(PROJECT_IDENTITY_LABEL_KEY)
            and self._runtime.may_be_enabled()
        )

    def current_instructions(self, conversation: Conversation) -> str | None:
        source = _source
        if not self.applies(conversation):
            return None
        assert conversation.project_id is not None
        with background_scope(current_workspace_id()):
            project = self._runtime.project(conversation.project_id, refresh_gate=False)
            if project is None or agent_block(project.config) is None:
                return None
            if not self._runtime.project_active(project):
                return None
            scope = front_lead_scope(self._runtime, conversation)
            if scope is not None:
                person = scope.person
            elif not self._runtime.authenticated:
                # A single-user server has no person scope; its one person owns the agent.
                person = project.user_id
            else:
                # A role session's helper works for the board, not for one person.
                return None
            if not person:
                return None
            try:
                text = source(self._runtime, project, person)
            except Exception:  # noqa: BLE001 - a broken source must not block a launch
                _logger.warning("Couldn't read saved preferences", exc_info=True)
                return None
        if not text or not text.strip():
            return None
        return preferences_block(person, text)
