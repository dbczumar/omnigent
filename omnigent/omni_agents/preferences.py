"""A person's saved preferences, last in the startup text of the sessions they apply to.

Preferences rank below the agent's rules (its mandate) and its skills, and apply only
to the person who saved them, so they load into:

- that person's own chat with the agent, and the helpers it starts;
- sessions working only on that person's tasks (see
  :func:`~omnigent.omni_agents.scope.task_requester`);

and never into anyone else's. A request made now wins over them for that task only;
the guidance says so, and nothing here changes a saved preference when that happens.
A chat also learns the person's role and whether the agent is shared, which decide
where a remark is saved, and the owner's chat is asked once to review a newly shared
agent.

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
from omnigent.errors import OmnigentError
from omnigent.factory.background import background_scope
from omnigent.factory.instructions import fenced_data
from omnigent.factory.mentions import person_display_name
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.memory import (
    PREFERENCES_LEAF,
    PREFERENCES_TARGET_TOKENS,
    SHARE_REVIEWED_FLAG,
    preferences_path,
)
from omnigent.omni_agents.scope import front_lead_scope, is_team_session, task_requester
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_OWNER
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MemoryActor

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: Where the section starts; the person it's for follows.
PREFERENCES_HEADING = "## Saved preferences of "
#: The fence label around a person's saved preferences.
PREFERENCES_LABEL = "PREFERENCES"
#: A chat's note on where a person's remarks are saved.
SORTING_HEADING = "## Where this person's remarks are saved"
#: A chat's note on who it's with, so the owner's name elsewhere isn't taken for them.
WHO_HEADING = "## Who this chat is with"
#: The owner's one-time review once the agent is shared opens with this.
SHARE_REVIEW_HEADING = "## First share review"
#: The tool the owner's chat calls once it has shown the review.
SHARE_REVIEW_TOOL_NAME = "omni_share_review_done"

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


def _display_name(person: str) -> str:
    # The name comes from sign-in, but a heading must stay on one line.
    return _UNSAFE_NAME.sub(" ", person).strip() or "this person"


def preferences_block(person: str, text: str, *, for_chat: bool = True) -> str:
    """The labeled, fenced section for *person*'s saved preferences.

    *for_chat* is false for a session doing work for *person* rather than talking
    with them.
    """
    name = _display_name(person)
    if for_chat:
        intro = (
            f"These are {name}'s saved preferences. Follow them for {name}'s requests only. "
            f"When {name} asks for something different now, do that for that task only, "
            "keep the preference as saved, and don't save the request as a new preference."
        )
    else:
        intro = (
            f"This work is for {name}. Follow how they like things in how you do it and "
            "report on it. Don't change these preferences from here."
        )
    return (
        f"{PREFERENCES_HEADING}{name} (apply only to {name}'s requests, below the agent's "
        f"rules)\n{intro}\n\n"
        + fenced_data(PREFERENCES_LABEL, f"{name}'s saved preferences", text.strip())
    )


def preferences_person(
    factory: FactoryRuntime, project: Project, conversation: Conversation
) -> tuple[str | None, bool]:
    """The person whose preferences *conversation* loads, and whether it's their chat.

    A person's chat (or a helper it started) loads its person's; a role session, or a
    helper one started, loads those of the one person all its tickets are for. On a
    server without sign-in, the agent's one person is its owner, and only chats load.
    """
    scope = front_lead_scope(factory, conversation)
    if scope is not None:
        return scope.person, True
    team = is_team_session(factory, conversation)
    if not factory.authenticated:
        return (None if team else project.user_id), not team
    if not team:
        return None, False
    return task_requester(factory, project.id, conversation, strict=True), False


def share_review_pending(factory: FactoryRuntime, project: Project) -> bool:
    """Whether the agent is shared and its owner hasn't reviewed it since."""
    block = agent_block(project.config) or {}
    return not block.get(SHARE_REVIEWED_FLAG) and factory.project_has_other_editors(project)


def sorting_block(person: str, level: int | None, *, shared: bool) -> str:
    """Where this chat saves a remark, from the person's role and whether others use it."""
    name = _display_name(person)
    if level is not None and level >= LEVEL_MANAGE:
        who = "the owner" if level >= LEVEL_OWNER else "a Manager"
        role = (
            f"{name} is {who} of this agent, so a rule for how you work for everyone "
            "goes in the mandate; how they like things goes in their preferences."
        )
    else:
        role = (
            f"{name} is an Editor here, so everything they ask you to change about "
            "how you work goes in their preferences, never the mandate. Only a Manager can "
            'make a rule for everyone, such as "never merge": when they ask for one, say '
            "so and offer to ask a Manager."
        )
    if shared:
        asking = (
            "Other people use this agent. Sort remarks yourself; ask first only when one "
            "is both unclear and significant, such as a rule that would change everyone's "
            "pull requests."
        )
    else:
        asking = f"Only {name} uses this agent: never ask which kind a remark is, just sort it."
    return (
        f"{SORTING_HEADING}\n"
        f"Their preferences are the `{PREFERENCES_LEAF}` entry (`memory_write` path "
        f"`{PREFERENCES_LEAF}`), about {PREFERENCES_TARGET_TOKENS} tokens: a write "
        "replaces the whole entry, so keep what's saved, and tidy it when the tool says "
        f"it's long. {role} {asking} After saving, say in one line of your reply where "
        "it went."
    )


def _known_name(user_id: str) -> str | None:
    """A name read from an email-style sign-in id; any other id, such as a uuid, has none."""
    return _display_name(person_display_name(user_id)) if "@" in user_id else None


def who_block(person: str, owner: str, level: int | None) -> str:
    """Who this chat is with and, in someone else's agent, whose it is."""
    name = _known_name(person)
    handle = _display_name(person)
    who = f"{name} ({handle})" if name else f"the person signed in as {handle}"
    unnamed = (
        ""
        if name
        else " Their name isn't on file: if they ask, say so, give that sign-in id, and use "
        "a name they tell you."
    )
    if person == owner:
        return f"{WHO_HEADING}\nThis chat is with {who}, the owner of this agent.{unnamed}"
    if level is not None and level >= LEVEL_MANAGE:
        role = "a Manager"
    elif level is not None and level >= LEVEL_EDIT:
        role = "an Editor"
    else:
        role = "a viewer"
    owner_name = _known_name(owner) or _display_name(owner)
    if name and name.casefold() == owner_name.casefold():
        # Two people whose ids read as one name are told apart by their sign-in ids.
        name, owner_name = handle, _display_name(owner)
    return (
        f"{WHO_HEADING}\nThis chat is with {who}, {role} of this agent.{unnamed} "
        f"Its owner is {owner_name}, who isn't in this chat: where the mandate, memory or "
        f"a task names {owner_name}, that's the owner. "
        + (
            f"Call this person {name}, never {owner_name}."
            if name
            else f"Never call this person {owner_name}."
        )
    )


def share_review_block(owner: str) -> str:
    """The owner's one-time review, once the agent is first shared."""
    name = _display_name(owner)
    return (
        f"{SHARE_REVIEW_HEADING}\n"
        "This agent is now shared, so its mandate applies to other people's requests "
        f"too. Once, in your next reply, review the mandate and {name}'s preferences, "
        f"and show {name} one short summary to confirm: the mandate rules that look "
        'personal to them (their style, format or habits), for example "These three '
        'rules look personal: keep them just for you?" If nothing looks personal, say so '
        f"in one line. Then call `{SHARE_REVIEW_TOOL_NAME}` so this review doesn't come "
        f"back. If {name} agrees, move those rules into their preferences and out of "
        "the mandate."
    )


class OmniPreferencesInstructionsProvider:
    """A person's saved preferences, for the sessions that work with or for them.

    Registered after the skills provider, so the preferences close the startup text.
    A chat also gets where its person's remarks are saved, and the owner's chat the
    one-time review of a newly shared agent.

    :param runtime: The server's Factory runtime, for its project, share and scope reads.
    """

    for_sdk_harnesses = True

    def __init__(self, runtime: FactoryRuntime) -> None:
        self._runtime = runtime

    def applies(self, conversation: Conversation) -> bool:
        """Only sessions in a project, while Factory may be on. Reads nothing."""
        return bool(conversation.project_id) and self._runtime.may_be_enabled()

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
            try:
                person, for_chat = preferences_person(self._runtime, project, conversation)
            except OmnigentError:
                _logger.warning(
                    "Couldn't tell whose preferences session %s loads", conversation.id
                )
                return None
            if not person:
                return None
            try:
                text = source(self._runtime, project, person)
            except Exception:  # A broken source must not block a launch.
                _logger.warning("Couldn't read saved preferences", exc_info=True)
                text = None
            blocks = []
            level = None
            if for_chat:
                level = (
                    LEVEL_OWNER
                    if person == project.user_id
                    else self._runtime.project_level(project, person)
                )
            if for_chat and self._runtime.authenticated and project.user_id:
                blocks.append(who_block(person, project.user_id, level))
            if text and text.strip():
                blocks.append(preferences_block(person, text, for_chat=for_chat))
            if for_chat and self._runtime.personal_memory(person) is not None:
                shared = self._runtime.project_has_other_editors(project)
                blocks.append(sorting_block(person, level, shared=shared))
                if person == project.user_id and share_review_pending(self._runtime, project):
                    blocks.append(share_review_block(person))
        return "\n\n".join(blocks) or None
