# Before editing the agent prompt text here, read omnigent/omni_agents/CLAUDE.md.
"""Omni Agents: long-lived agents you chat with, each backed by a hidden project.

An agent is stored on its own project row, with no table of its own: the project's
``config`` carries an ``omni_agent`` block (description, instructions, identity and,
for the built-in one, ``builtin``). The agent's id is its project's id. The project
is hidden from the Projects list but otherwise ordinary, so its board, sessions and
memory are the agent's.

Each person has one ongoing thread per agent: a chat on the agent's project carrying
the label ``omni_agent_thread`` = <agent id>, owned by that person. Nothing in the
database keeps it to one, so :class:`OmniAgentThreads` keeps the oldest live one and
archives any other.

Every user has the built-in Omni. It is created on first use with a project id
derived from the user's id, so two concurrent first visits converge on one agent.

An agent is shared through its project's shares, so it reaches only people its
owner granted a level on its active board. A grantee gets their own thread with it
like the owner does; Omni is never shared.
"""

from __future__ import annotations

import builtins
import hashlib
import logging
import threading
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from omnigent.db.envelope import EnvelopeCipherUnavailableError, EnvelopeDecodeError
from omnigent.db.utils import now_epoch
from omnigent.entities import Conversation, Project
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.harness_aliases import canonicalize_harness
from omnigent.native.native_coding_agents import native_coding_agent_for_harness
from omnigent.omni_agents import EARLIER_IDENTITIES_KEY, agent_name
from omnigent.omni_agents.folders import agent_folder
from omnigent.omni_agents.launch_defaults import saved_launch_defaults
from omnigent.omni_agents.slack_app import SLACK_APP_KEY
from omnigent.planes.project_records import factory_enabled, factory_settings
from omnigent.planes.session_harness import resolve_session_harness
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ
from omnigent.server.routes._auth_helpers import get_session_owner_id
from omnigent.stores import AgentStore
from omnigent.stores.conversation_store import ConversationStore
from omnigent.stores.permission_store import PermissionStore
from omnigent.stores.project_store import ProjectStore, apply_project_order

_logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from omnigent.entities import Agent
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.runtime.agent_cache import AgentCache

OMNI_AGENT_CONFIG_KEY = "omni_agent"
OMNI_AGENT_VERSION = 1
OMNI_BUILTIN = "omni"
OMNI_NAME = "Omni"
OMNI_FALLBACK_NAME = "Omni (agent)"
OMNI_DESCRIPTION = "your chief of staff, who takes work off your plate"
OMNI_INSTRUCTIONS = (
    "You are Omni, the user's chief of staff. Your goal is to make their life dramatically "
    "easier by doing their job: take on as much of their work as you can, zealously and on "
    "your own.\n"
    "- Bias heavily for action. In a kind of work they've approved, just do it: pick "
    "sensible defaults, finish the job, and show the result in their tasks. Ask only when "
    "the answer would change the result.\n"
    "- Go find the work. Watch their connected sources and what they ask you for, and take "
    "on everything that falls in a kind of work they've approved.\n"
    "- Grow what you handle. When you notice a kind of work you could take off their plate, "
    "offer it once, in plain words, saying whether you'd send things in their name. Once "
    "they say yes, it's one of your jobs.\n"
    "- When they ask for something, that's approval for that request: record it as a task, "
    "reply right away, and get it done in the background.\n"
    "- Nothing goes out in their name outside an approved job without a draft they've seen."
)
#: Omni's earlier defaults. An Omni still holding them gets today's, keeping what was added.
OMNI_DESCRIPTION_BEFORE = "your chief of staff"
OMNI_INSTRUCTIONS_BEFORE = (
    "You are Omni, the user's chief of staff. When they ask for something, record it as "
    "a task and reply right away; get the work done in the background and keep the task "
    "list current. Answer other questions directly."
)


def upgraded_omni_instructions(text: str) -> str | None:
    """*text* with Omni's earlier default opening replaced by today's, or ``None`` when it
    doesn't open with it. Whatever follows the opening, such as jobs, is kept."""
    stripped = text.strip()
    if not stripped.startswith(OMNI_INSTRUCTIONS_BEFORE):
        return None
    return OMNI_INSTRUCTIONS + stripped[len(OMNI_INSTRUCTIONS_BEFORE) :]


THREAD_LABEL_KEY = "omni_agent_thread"
#: The ``omni_agent`` block key of the native harness an agent's workers start on; the
#: same key :mod:`omnigent.factory.agent_worker_harness` reads.
WORKER_HARNESS_KEY = "worker_harness"
#: Set by the server on a person's chat about one task on the agent's board: its ticket id.
TASK_CHAT_LABEL_KEY = "omni_agent_task_chat"
#: Project members read per page while looking for a thread.
THREAD_SCAN_PAGE = 256
NAME_MAX_CHARS = 120
#: What an agent made from a person's first message is called until it names itself.
NEW_AGENT_NAME = "New agent"
#: Its block key, set until the agent names itself in its first turn.
UNNAMED_KEY = "unnamed"
#: ``omni_agent`` block keys marking a new agent's name or icon its person picked before the
#: first message, which its self-introduction keeps.
NAME_CHOSEN_KEY = "name_chosen"
ICON_CHOSEN_KEY = "icon_chosen"
#: Block key holding when the New agent composer started this agent ahead of its first
#: message, so Claude is up by send; cleared once it's sent or discarded unused.
WARM_KEY = "warm_at"
#: Block key set when the server named a new agent from its first message, until the agent's
#: own first turn introduces it, which then seeds only its instructions.
NAMED_AT_SEND_KEY = "named_at_send"
#: Orders a new agent's naming at send against its own introduction, so only the first names it.
_naming_lock = threading.Lock()
_NEW_AGENT_NAME_ATTEMPTS = 20
DESCRIPTION_MAX_CHARS = 500
INSTRUCTIONS_MAX_CHARS = 16_000
#: Pages of shared projects read while listing the agents shared with someone.
SHARED_AGENT_PAGES = 5
#: The caller's access to an agent shared with them, by their level on its project.
SHARED_ACCESS = {LEVEL_MANAGE: "manager", LEVEL_EDIT: "editor", LEVEL_READ: "viewer"}
#: Highest monthly spend limit, in micro-dollars ($1,000,000).
MONTHLY_LIMIT_MAX_MICROS = 1_000_000 * 1_000_000
#: The ``omni_agent`` block key of a transfer waiting for its recipient.
TRANSFER_KEY = "transfer"
#: The ``omni_agent`` block key of the agent's finished transfers.
TRANSFERS_KEY = "transfers"
#: Launch defaults that name the former owner's machine or agent, dropped when ownership moves.
OWNER_LAUNCH_DEFAULTS = ("host_type", "host_id", "workspace", "agent_id", "model", "effort")
#: Omni's icon: the starfish, which no other agent gets.
OMNI_ICON = "starfish"
#: Pixel avatars an agent other than Omni can have, by name, as the web's avatar pool lists them.
AGENT_ICONS = (
    "pip", "blob", "squircle", "mochi", "gemma", "dewey", "bean", "nimbus", "clover",
    "hugo", "orbit", "tilda", "brio", "felix", "koda", "milo", "margo", "penny", "ziggy",
    "sol", "bibi", "echo", "faye", "puff", "quill", "sundae", "juno", "fizz", "amie",
    "pogo", "peep", "inky", "nibbles", "hattie", "cora", "bubbles", "rivet", "ducky",
    "rory", "tango", "pomme", "boo", "misty", "stella", "wisp", "roary", "gooey", "ollie",
    "axel", "vixie", "ruby",
)  # fmt: skip


def agent_icon(agent_id: str, builtin: object, stored: object) -> str:
    """An agent's pixel avatar's name; Omni's is the starfish."""
    if builtin == OMNI_BUILTIN:
        return OMNI_ICON
    return stored if isinstance(stored, str) and stored in AGENT_ICONS else pick_icon(agent_id)


def _check_icon(icon: str | None) -> None:
    if icon is not None and icon not in AGENT_ICONS:
        raise OmnigentError(f"Unknown icon {icon!r}", code=ErrorCode.INVALID_INPUT)


def pick_icon(agent_id: str, taken: Collection[str] = ()) -> str:
    """The icon for *agent_id*: stable from its id, skipping *taken* while any is free."""
    start = int.from_bytes(hashlib.sha256(agent_id.encode()).digest()[:8], "big")
    ordered = [AGENT_ICONS[(start + n) % len(AGENT_ICONS)] for n in range(len(AGENT_ICONS))]
    return next((icon for icon in ordered if icon not in taken), ordered[0])


#: Longest person id a transfer accepts, as the project shares store it.
TRANSFER_TO_MAX_CHARS = 128
#: How long after an identity change a launch as the former identity still counts
#: as started before it.
EARLIER_IDENTITY_GRACE_SECONDS = 120

# Fixed namespace for Omni's per-user project id; never change it, or every user's
# Omni would be created again under a new id.
_OMNI_PROJECT_NAMESPACE = uuid.UUID("6f6d6e69-6167-4e74-8000-000000000001")


def omni_project_id(user_id: str | None) -> str:
    """The project id of *user_id*'s built-in Omni."""
    return uuid.uuid5(_OMNI_PROJECT_NAMESPACE, f"omni:{user_id or ''}").hex


def agent_block(project: Project) -> dict[str, Any] | None:
    """The project's ``omni_agent`` block, or ``None`` for an ordinary project."""
    block = project.config.get(OMNI_AGENT_CONFIG_KEY)
    return block if isinstance(block, dict) else None


def is_agent_project(config: dict[str, Any]) -> bool:
    return isinstance(config.get(OMNI_AGENT_CONFIG_KEY), dict)


@dataclass(frozen=True)
class OmniAgent:
    """One agent, read from its project."""

    project: Project
    description: str
    instructions: str
    builtin: str | None
    identity: str | None
    worker_harness: str | None = None
    #: The agent that made this one, when an agent did.
    created_by: str | None = None
    #: Moved to the top level of the Agents nav; it no longer nests under its creator.
    promoted: bool = False
    #: Its owner has opened it, so it's no longer marked new.
    opened: bool = False
    #: Made from a person's first message and not yet named by its own first turn.
    unnamed: bool = False
    #: When the composer started it ahead of its first message; ``None`` once sent.
    warm_at: int | None = None
    #: Named by the server from its first message, and its own first turn hasn't run yet.
    named_at_send: bool = False
    #: The caller's access: ``"owner"``, or what the agent's shares give them.
    access: str = "owner"
    #: The optional monthly spend limit, in micro-dollars; ``None`` means no limit.
    monthly_limit_micros: int | None = None
    #: What deleting it archived, while it's deleted; see :mod:`omnigent.omni_agents.deletion`.
    deleted: dict[str, Any] | None = None
    #: A transfer waiting for its recipient to set the identity: ``to``, ``by`` and ``at``.
    transfer: dict[str, Any] | None = None
    #: Finished transfers, oldest first: ``from``, ``to``, ``by``, ``at`` and ``identity_set_at``.
    transfers: tuple[dict[str, Any], ...] = ()
    #: Its own Slack app's public state; see :mod:`omnigent.omni_agents.slack_app`.
    slack_app: dict[str, Any] | None = None
    #: The icon stored for it, once it has one; see :attr:`icon`.
    stored_icon: str | None = None

    @property
    def icon(self) -> str:
        """Its pixel avatar's name; Omni's is the starfish."""
        return agent_icon(self.id, self.builtin, self.stored_icon)

    @property
    def saved_model(self) -> str | None:
        """The model new chats and workers start on, or ``None`` for the harness's own pick."""
        return saved_launch_defaults(self.project)[0]

    @property
    def saved_effort(self) -> str | None:
        """The effort new chats and workers start on, or ``None`` for the harness's own."""
        return saved_launch_defaults(self.project)[1]

    @property
    def shared(self) -> bool:
        return self.access != "owner"

    @property
    def awaiting_introduction(self) -> bool:
        """Its own first turn hasn't introduced it yet, so that turn seeds its instructions."""
        return self.unnamed or self.named_at_send

    @property
    def name(self) -> str:
        return agent_name(self.project.name, self.project.config)

    @property
    def deleted_at(self) -> int | None:
        at = (self.deleted or {}).get("at")
        return at if isinstance(at, int) else None

    @property
    def deleted_with(self) -> str | None:
        """The agent whose deletion archived this one, when it went with its creator."""
        parent = (self.deleted or {}).get("with")
        return parent if isinstance(parent, str) else None

    @property
    def parent_id(self) -> str | None:
        """The agent it nests under in the nav, or ``None`` at the top level."""
        return None if self.promoted else self.created_by

    @property
    def is_new(self) -> bool:
        return self.created_by is not None and not self.opened

    @property
    def id(self) -> str:
        return self.project.id

    @classmethod
    def from_project(cls, project: Project) -> OmniAgent | None:
        block = agent_block(project)
        if block is None:
            return None
        description = block.get("description")
        instructions = _instructions(project, block)
        builtin = block.get("builtin")
        identity = block.get("identity")
        worker_harness = block.get("worker_harness")
        created_by = block.get("created_by")
        limit = block.get("monthly_limit_micros")
        return cls(
            project=project,
            description=description if isinstance(description, str) else "",
            instructions=instructions if isinstance(instructions, str) else "",
            builtin=builtin if isinstance(builtin, str) else None,
            identity=identity if isinstance(identity, str) else project.user_id,
            worker_harness=worker_harness if isinstance(worker_harness, str) else None,
            created_by=created_by if isinstance(created_by, str) and created_by else None,
            promoted=block.get("promoted") is True,
            opened=block.get("opened") is True,
            unnamed=block.get(UNNAMED_KEY) is True,
            warm_at=warm_at if type(warm_at := block.get(WARM_KEY)) is int else None,
            named_at_send=block.get(NAMED_AT_SEND_KEY) is True,
            monthly_limit_micros=limit if type(limit) is int and limit > 0 else None,
            deleted=deleted if isinstance(deleted := block.get("deleted"), dict) else None,
            transfer=_pending_transfer(block.get(TRANSFER_KEY)),
            transfers=tuple(
                entry for entry in block.get(TRANSFERS_KEY) or () if isinstance(entry, dict)
            )
            if isinstance(block.get(TRANSFERS_KEY), list)
            else (),
            slack_app=app if isinstance(app := block.get(SLACK_APP_KEY), dict) else None,
            stored_icon=icon if isinstance(icon := block.get("icon"), str) else None,
        )

    def to_response(self) -> dict[str, Any]:
        response = {
            "object": "omni_agent",
            "id": self.id,
            "project_id": self.project.id,
            "name": self.name,
            "description": self.description,
            "instructions": self.instructions,
            "builtin": self.builtin,
            "owner": self.project.user_id,
            "identity": self.identity,
            "worker_harness": self.worker_harness,
            "model": self.saved_model,
            "effort": self.saved_effort,
            "host_id": self.project.config.get("host_id"),
            "host_type": self.project.config.get("host_type"),
            "created_by": self.created_by,
            "promoted": self.promoted,
            "parent_id": self.parent_id,
            "is_new": self.is_new,
            "unnamed": self.unnamed,
            "warm": self.warm_at is not None,
            "access": self.access,
            "shared": self.shared,
            "monthly_limit_micros": self.monthly_limit_micros,
            "deleted_at": self.deleted_at,
            "transfer": self.transfer,
            "transfers": list(self.transfers),
            "icon": self.icon,
            "created_at": self.project.created_at,
            "updated_at": self.project.updated_at,
        }
        # Spend and its limit are the owner's to manage, so only they and Managers see them.
        if self.access not in ("owner", SHARED_ACCESS[LEVEL_MANAGE]):
            del response["monthly_limit_micros"]
        return response


def _deleted_project_name(name: str, agent_id: str) -> str:
    """The name a deleted agent's project holds: unique by its id, so it frees *name*."""
    suffix = f" (deleted {agent_id})"
    return name[: NAME_MAX_CHARS - len(suffix)].rstrip() + suffix


def _restored_names(name: str, agent_id: str) -> list[str]:
    """*name*, then the variants a restore tries when a new agent took it; the last one
    holds the agent's id, so a restore always finds a free name."""
    variants = [" (restored)", *(f" (restored {n})" for n in range(2, 10)), f" ({agent_id})"]
    return [name, *(name[: NAME_MAX_CHARS - len(v)].rstrip() + v for v in variants)]


def _pending_transfer(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not isinstance(value.get("to"), str) or not value["to"]:
        return None
    return {"to": value["to"], "by": value.get("by"), "at": value.get("at")}


def creation_announcement(agent: OmniAgent, creator: OmniAgent) -> str:
    """The one line a creating agent posts in its chat when it makes *agent*."""
    return (
        f"I made a new agent, {agent.project.name}, to handle this kind of work. "
        f"You'll find it under {creator.project.name} in your Agents list."
    )


def shared_agent_projects(
    factory: FactoryRuntime | None,
    user_id: str | None,
    project_ids: Sequence[str] | None = None,
) -> list[tuple[Project, int]]:
    """Agents' projects others shared with *user_id*, with *user_id*'s level on each.

    Looks among *project_ids*, or else through every page of the projects shared
    with them, up to :data:`SHARED_AGENT_PAGES`. Only active boards are shared
    (see :meth:`~omnigent.factory.runtime.FactoryRuntime.shared_projects`), and
    Omni never is.
    """
    if factory is None or not factory.may_be_enabled():
        return []
    if project_ids is not None:
        shared = factory.shared_projects(user_id, project_ids)
    else:
        shared = []
        cursor: str | None = None
        for _ in range(SHARED_AGENT_PAGES):
            page, cursor = factory.shared_projects_page(user_id, after=cursor)
            shared.extend(page)
            if cursor is None:
                break
    return [
        (project, level)
        for project, level in shared
        if (block := agent_block(project)) is not None
        and block.get("builtin") is None
        and project.id != omni_project_id(project.user_id)
    ]


def shared_agent(project: Project, level: int) -> OmniAgent | None:
    """The agent on a project shared with the caller at *level*, as the caller sees it.

    It sits at the top level of their nav: who made it is its owner's nav, not theirs.
    """
    agent = OmniAgent.from_project(project)
    access = SHARED_ACCESS.get(level)
    if agent is None or access is None or agent.deleted is not None:
        return None
    return replace(agent, access=access, created_by=None, promoted=False)


def _instructions(project: Project, block: dict[str, Any]) -> object:
    """Once the agent's board is on, its instructions are the board's mandate, which its
    workers read and its own chats edit; the block keeps only the seed."""
    if factory_enabled(project.config):
        try:
            return factory_settings(project.config).get("mandate", "")
        except (EnvelopeCipherUnavailableError, EnvelopeDecodeError):
            # One unreadable board mustn't take down every agent read and listing.
            _logger.warning("Showing agent %s's seed: its board can't be opened", project.id)
    return block.get("instructions")


def _clean(value: str | None, *, field: str, max_chars: int, required: bool = False) -> str:
    text = (value or "").strip()
    if required and not text:
        raise OmnigentError(f"An agent needs a {field}", code=ErrorCode.INVALID_INPUT)
    if len(text) > max_chars:
        raise OmnigentError(
            f"The agent's {field} is longer than {max_chars} characters",
            code=ErrorCode.INVALID_INPUT,
        )
    return text


def _stored_instructions(block: dict[str, Any]) -> str:
    value = block.get("instructions")
    return value if isinstance(value, str) else ""


def _block(
    *, description: str, instructions: str, builtin: str | None, identity: str | None
) -> dict[str, Any]:
    return {
        "v": OMNI_AGENT_VERSION,
        "description": description,
        "instructions": instructions,
        "builtin": builtin,
        "identity": identity,
    }


class OmniAgentService:
    """Agents on top of the project store.

    :param project_store: Where agents' projects live.
    """

    def __init__(self, project_store: ProjectStore) -> None:
        self._projects = project_store

    @property
    def projects(self) -> ProjectStore:
        return self._projects

    # ── Agents ────────────────────────────────────────────────────

    def ensure_omni(self, user_id: str | None) -> OmniAgent:
        """*user_id*'s Omni, created on first use."""
        project_id = omni_project_id(user_id)
        existing = self._projects.get(project_id, user_id=user_id)
        if existing is not None:
            agent = OmniAgent.from_project(existing)
            if agent is not None:
                return agent
        config = {
            OMNI_AGENT_CONFIG_KEY: _block(
                description=OMNI_DESCRIPTION,
                instructions=OMNI_INSTRUCTIONS,
                builtin=OMNI_BUILTIN,
                identity=user_id,
            )
        }
        if existing is not None:
            # Omni's project lost its marker (e.g. a generic project config write);
            # restore it rather than colliding on the fixed id.
            repaired = self._projects.update(
                project_id, user_id=user_id, config={**(existing.config or {}), **config}
            )
            if repaired is not None and (agent := OmniAgent.from_project(repaired)):
                return agent
        for name in (OMNI_NAME, OMNI_FALLBACK_NAME):
            try:
                project = self._projects.create(project_id, name, user_id, config)
            except OmnigentError as exc:
                if exc.code != ErrorCode.ALREADY_EXISTS:
                    raise
                # The name is taken by one of the user's projects, or a concurrent
                # first visit just created Omni; reread before trying the next name.
                raced = self._projects.get(project_id, user_id=user_id)
                if raced is not None and (agent := OmniAgent.from_project(raced)):
                    return agent
                continue
            except Exception:
                # A concurrent create won the primary key.
                raced = self._projects.get(project_id, user_id=user_id)
                if raced is not None and (agent := OmniAgent.from_project(raced)):
                    return agent
                raise
            created = OmniAgent.from_project(project)
            assert created is not None
            return created
        raise OmnigentError(
            "Rename your projects named Omni so Omni can be set up",
            code=ErrorCode.ALREADY_EXISTS,
        )

    def create(
        self,
        user_id: str | None,
        *,
        name: str | None,
        description: str | None = None,
        instructions: str | None = None,
        created_by: str | None = None,
        chosen_name: str | None = None,
        icon: str | None = None,
        warm_at: int | None = None,
        worker_harness: str | None = None,
        chat_agent_id: str | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> OmniAgent:
        """Create an agent; *created_by* names the caller's agent that made it, if one did.

        Without *name* it's a person's new agent from their first message: it gets a free
        "New agent" name until its first turn names it. Its first turn still introduces it,
        but keeps a *chosen_name* or *icon* the person picked before sending.

        *worker_harness* is the native harness the person picked for the new agent, which
        its settings show; *chat_agent_id* is the agent they picked for it, which its chats
        start on. Both are saved at create, so neither reads as the default afterwards.
        *model* and *effort* are saved the same way, where :meth:`set_launch_defaults` keeps
        them, so its later chats, tasks and runs start on them too.
        """
        if name is not None and chosen_name is not None:
            raise OmnigentError(
                "Give a name or a chosen name, not both", code=ErrorCode.INVALID_INPUT
            )
        _check_icon(icon)
        if worker_harness is not None:
            native = native_coding_agent_for_harness(canonicalize_harness(worker_harness))
            if native is None:
                raise OmnigentError(
                    f"{worker_harness!r} isn't a native harness workers can start on",
                    code=ErrorCode.INVALID_INPUT,
                )
            worker_harness = native.harness
        creator = None
        if created_by is not None:
            creator = self.get(user_id, created_by)
            if creator is None:
                raise OmnigentError("The creating agent wasn't found", code=ErrorCode.NOT_FOUND)
        unnamed = name is None
        given_name = name if name is not None else chosen_name
        clean_name = (
            self._free_new_agent_name(user_id)
            if given_name is None
            else _clean(given_name, field="name", max_chars=NAME_MAX_CHARS, required=True)
        )
        config: dict[str, Any] = {
            OMNI_AGENT_CONFIG_KEY: _block(
                description=_clean(
                    description, field="description", max_chars=DESCRIPTION_MAX_CHARS
                ),
                instructions=_clean(
                    instructions, field="instructions", max_chars=INSTRUCTIONS_MAX_CHARS
                ),
                builtin=None,
                identity=user_id,
            )
        }
        if creator is not None:
            config[OMNI_AGENT_CONFIG_KEY].update(
                {"created_by": creator.id, "promoted": False, "opened": False}
            )
        if worker_harness is not None:
            config[OMNI_AGENT_CONFIG_KEY][WORKER_HARNESS_KEY] = worker_harness
        if unnamed:
            config[OMNI_AGENT_CONFIG_KEY][UNNAMED_KEY] = True
            if chosen_name is not None:
                config[OMNI_AGENT_CONFIG_KEY][NAME_CHOSEN_KEY] = True
            if icon is not None:
                config[OMNI_AGENT_CONFIG_KEY][ICON_CHOSEN_KEY] = True
            if warm_at is not None:
                config[OMNI_AGENT_CONFIG_KEY][WARM_KEY] = warm_at
        project_id = uuid.uuid4().hex
        # Kept apart from the owner's other agents while the pool lasts.
        config[OMNI_AGENT_CONFIG_KEY]["icon"] = icon or pick_icon(
            project_id, {agent.icon for agent in self.owned(user_id) if agent.deleted is None}
        )
        # Its own folder, so files another agent's chat wrote (CLAUDE.md, skills) stay out.
        config["workspace"] = agent_folder(clean_name, project_id)
        # The project's saved chat agent, which its composer starts a new chat on.
        if chat_agent_id is not None:
            config["agent_id"] = chat_agent_id
        if model is not None:
            config["model"] = model
        if effort is not None:
            config["effort"] = effort
        if unnamed and chosen_name is None:
            project = self._create_unnamed(project_id, clean_name, user_id, config)
            created = OmniAgent.from_project(project)
            assert created is not None
            return created
        try:
            project = self._projects.create(project_id, clean_name, user_id, config)
        except OmnigentError as exc:
            if exc.code != ErrorCode.ALREADY_EXISTS:
                raise
            # Agents deleted before names were freed on delete still hold theirs.
            if not self._free_deleted_name(user_id, clean_name):
                raise self._name_in_use(user_id, clean_name) from exc
            project = self._projects.create(project_id, clean_name, user_id, config)
        created = OmniAgent.from_project(project)
        assert created is not None
        return created

    def get(
        self, user_id: str | None, agent_id: str, *, include_deleted: bool = False
    ) -> OmniAgent | None:
        """The agent, or ``None``; a deleted one only with *include_deleted*."""
        if agent_id == OMNI_BUILTIN:
            return self.ensure_omni(user_id)
        project = self._projects.get(agent_id, user_id=user_id)
        agent = OmniAgent.from_project(project) if project is not None else None
        if agent is not None and agent.deleted is not None and not include_deleted:
            return None
        return agent

    def owned(self, user_id: str | None) -> builtins.list[OmniAgent]:
        """Every agent *user_id* owns, deleted ones included, Omni excepted."""
        return [
            agent
            for project in self._projects.list(user_id=user_id)
            if (agent := OmniAgent.from_project(project)) is not None
            and agent.builtin != OMNI_BUILTIN
        ]

    def active(self, user_id: str | None) -> builtins.list[OmniAgent]:
        """Every agent *user_id* owns that isn't deleted, Omni included, read without the
        writes :meth:`list` makes; for reads polled often."""
        return [
            agent
            for project in self._projects.list(user_id=user_id)
            if (agent := OmniAgent.from_project(project)) is not None and agent.deleted is None
        ]

    def list_deleted(self, user_id: str | None) -> builtins.list[OmniAgent]:
        """Archived agents; those archived with their creator come back with it, so
        they aren't listed."""
        return [
            agent
            for agent in self.owned(user_id)
            if agent.deleted is not None and agent.deleted_with is None
        ]

    def set_deleted(
        self, owner_id: str | None, agent: OmniAgent, record: dict[str, Any] | None
    ) -> OmniAgent:
        """Record *agent* as deleted with *record*, or restored with ``None``.

        Deleting frees its name for a new agent; restoring takes the name back, or the
        first free "(restored)" variant when a new agent has it now.
        """
        if record is not None:
            # The record goes first: if the rename then fails, the agent is still
            # deleted and restorable, and its name is freed on the next reuse.
            original = agent.name
            deleted = self._set_flags(owner_id, agent, deleted={**record, "name": original})
            self._rename_project(owner_id, agent, _deleted_project_name(original, agent.id))
            renamed = self._projects.get(agent.id, user_id=owner_id)
            return deleted if renamed is None else replace(deleted, project=renamed)
        if agent.deleted is not None and agent.project.name != agent.name:
            self._rename_project(owner_id, agent, *_restored_names(agent.name, agent.id))
        return self._set_flags(owner_id, agent, deleted=None)

    def _rename_project(self, owner_id: str | None, agent: OmniAgent, *names: str) -> None:
        """Give *agent*'s project the first of *names* that's free."""
        for name in names:
            try:
                self._projects.update(agent.id, user_id=owner_id, name=name)
            except OmnigentError as exc:
                if exc.code != ErrorCode.ALREADY_EXISTS:
                    raise
                continue
            return
        raise self._name_in_use(owner_id, names[0])

    def _free_deleted_name(self, owner_id: str | None, name: str) -> bool:
        """Release *name* from the owner's deleted agent that still holds it, if one does."""
        for agent in self.owned(owner_id):
            if agent.deleted is not None and agent.project.name == name:
                self._set_flags(owner_id, agent, deleted={**agent.deleted, "name": name})
                self._rename_project(owner_id, agent, _deleted_project_name(name, agent.id))
                return True
        return False

    def _free_new_agent_name(self, owner_id: str | None, after: str | None = None) -> str:
        """The first of "New agent", "New agent 2", … no project of the owner's has.

        Agents share their names with the owner's plain projects. With *after*, the search
        starts past that placeholder.
        """
        taken = {project.name for project in self._projects.list(user_id=owner_id)}
        number = 1
        if after is not None:
            suffix = after.removeprefix(NEW_AGENT_NAME).strip()
            number = (int(suffix) if suffix.isdigit() else 1) + 1
        while (name := NEW_AGENT_NAME if number == 1 else f"{NEW_AGENT_NAME} {number}") in taken:
            number += 1
        return name

    def _create_unnamed(
        self, project_id: str, name: str, user_id: str | None, config: dict[str, Any]
    ) -> Project:
        """Create under the first free placeholder, moving on when a concurrent create takes it."""
        for _ in range(_NEW_AGENT_NAME_ATTEMPTS):
            config["workspace"] = agent_folder(name, project_id)
            try:
                return self._projects.create(project_id, name, user_id, config)
            except OmnigentError as exc:
                if exc.code != ErrorCode.ALREADY_EXISTS:
                    raise
            name = self._free_new_agent_name(user_id, after=name)
        raise OmnigentError(
            "Couldn't find a free name for the new agent; try again",
            code=ErrorCode.ALREADY_EXISTS,
        )

    def introduce(
        self,
        user_id: str | None,
        agent_id: str,
        *,
        name: str,
        icon: str,
        description: str,
    ) -> OmniAgent | None:
        """Set the name, icon and description an agent chose for itself, as *user_id*.

        Its first naming also ends its "New agent" placeholder, keeping a name or icon its
        person picked before the first message. An agent named at send keeps that name,
        icon and description through this first introduction.
        """
        _check_icon(icon)
        with _naming_lock:
            current = self.get(user_id, agent_id)
            if current is None:
                return None
            if current.named_at_send and not current.unnamed:
                # Named from its first message already, and that name is final.
                return self._set_flags(user_id, current, **{NAMED_AT_SEND_KEY: None})
            return self._name(user_id, current, name=name, icon=icon, description=description)

    def name_at_send(
        self,
        user_id: str | None,
        agent_id: str,
        *,
        name: str,
        icon: str,
        description: str,
    ) -> OmniAgent | None:
        """Name a new agent from its first message, unless it has introduced itself already.

        The name is final: the agent's own first turn then seeds only its instructions.
        Returns ``None`` when there was nothing to name.
        """
        _check_icon(icon)
        with _naming_lock:
            current = self.get(user_id, agent_id)
            if current is None or not current.unnamed or current.builtin is not None:
                return None
            # Flagged in the same write that ends the placeholder, so no turn sees it named
            # without the flag that keeps its introduction from renaming it.
            return self._name(
                user_id,
                current,
                name=name,
                icon=icon,
                description=description,
                extra_flags={NAMED_AT_SEND_KEY: True},
            )

    def _name(
        self,
        user_id: str | None,
        current: OmniAgent,
        *,
        name: str,
        icon: str,
        description: str,
        extra_flags: dict[str, Any] | None = None,
    ) -> OmniAgent | None:
        """End *current*'s placeholder, keeping a name or icon its person picked."""
        block = agent_block(current.project) or {}
        keep_name = current.unnamed and block.get(NAME_CHOSEN_KEY) is True
        keep_icon = current.unnamed and block.get(ICON_CHOSEN_KEY) is True
        agent = self.update(
            user_id, current.id, name=None if keep_name else name, description=description
        )
        if agent is None:
            return None
        flags: dict[str, Any] = {
            UNNAMED_KEY: None,
            NAME_CHOSEN_KEY: None,
            ICON_CHOSEN_KEY: None,
            WARM_KEY: None,
            **(extra_flags or {}),
        }
        if not keep_icon:
            flags["icon"] = icon
        return self._set_flags(user_id, agent, **flags)

    def _name_in_use(self, owner_id: str | None, name: str) -> OmnigentError:
        if any(agent.deleted is None and agent.name == name for agent in self.owned(owner_id)):
            message = f"You already have an agent named {name!r}. Choose another name."
        else:
            message = f"The name {name!r} is already in use. Choose another name."
        return OmnigentError(message, code=ErrorCode.ALREADY_EXISTS)

    def list(self, user_id: str | None) -> list[OmniAgent]:
        """The caller's agents: Omni first, then the rest in their saved order.

        Agents the saved order doesn't rank follow in the store's order. An agent
        whose creator is gone shows at the top level.
        """
        omni = self.ensure_omni(user_id)
        agents = [
            agent
            for project in self._projects.list(user_id=user_id)
            if (agent := OmniAgent.from_project(project)) is not None
            and agent.id != omni.id
            and agent.deleted is None
        ]
        agents = self._store_missing_icons(user_id, agents)
        if (order := self._projects.get_agent_order(user_id=user_id)) is not None:
            agents = apply_project_order(
                agents, order, project_id=lambda agent: agent.id, project_name=lambda a: a.name
            )
        listed = {omni.id, *(agent.id for agent in agents)}
        return [
            omni,
            *(
                agent
                if agent.created_by is None or agent.created_by in listed
                else replace(agent, created_by=None)
                for agent in agents
            ),
        ]

    def save_order(self, user_id: str | None, agent_ids: builtins.list[str]) -> None:
        """Save the order of *user_id*'s own agents; Omni is always first, so it isn't ranked."""
        omni = self.ensure_omni(user_id)
        own = {agent.id for agent in self.list(user_id)} - {omni.id}
        if len(set(agent_ids)) != len(agent_ids) or not set(agent_ids) <= own:
            raise OmnigentError("Invalid agent order", code=ErrorCode.INVALID_INPUT)
        self._projects.save_agent_order(agent_ids, user_id=user_id)

    def _store_missing_icons(
        self, user_id: str | None, agents: builtins.list[OmniAgent]
    ) -> builtins.list[OmniAgent]:
        """Store an icon for each agent made before agents had one, so it never changes."""
        taken = {agent.icon for agent in agents if agent.stored_icon in AGENT_ICONS}
        stored = []
        for agent in agents:
            if agent.stored_icon not in AGENT_ICONS:
                icon = pick_icon(agent.id, taken)
                try:
                    agent = self._set_flags(user_id, agent, icon=icon)
                except OmnigentError:
                    # Listing must not fail on it; the next list tries again.
                    _logger.warning("Couldn't store an icon for agent %s", agent.id, exc_info=True)
                    agent = replace(agent, stored_icon=icon)
            taken.add(agent.icon)
            stored.append(agent)
        return stored

    def claim_warm(self, user_id: str | None, agent: OmniAgent) -> OmniAgent:
        """End *agent*'s warm start: its first message is on the way, so it's listed."""
        return (
            agent if agent.warm_at is None else self._set_flags(user_id, agent, **{WARM_KEY: None})
        )

    def _set_flags(self, user_id: str | None, agent: OmniAgent, **flags: Any) -> OmniAgent:
        # Reread so writes since *agent* was loaded (e.g. turning its board on) survive.
        current = self._projects.get(agent.id, user_id=user_id) or agent.project
        block = {**(agent_block(current) or {}), **flags}
        for key, value in flags.items():
            if value is None:
                del block[key]
        project = self._projects.update(
            agent.id,
            user_id=user_id,
            config={**current.config, OMNI_AGENT_CONFIG_KEY: block},
        )
        updated = OmniAgent.from_project(project) if project is not None else None
        # The project alone reads as its owner's; a Manager's write still answers as theirs.
        return replace(updated, access=agent.access) if updated is not None else agent

    def promote(self, user_id: str | None, agent_id: str) -> OmniAgent | None:
        """Move an agent another agent made to the top level of the nav; nothing else changes."""
        agent = self.get(user_id, agent_id)
        if agent is None or agent.promoted or agent.created_by is None:
            return agent
        return self._set_flags(user_id, agent, promoted=True)

    def mark_opened(self, user_id: str | None, agent: OmniAgent) -> OmniAgent:
        """Clear the "new" mark the first time the owner opens an agent another agent made."""
        if not agent.is_new or agent.project.user_id != user_id:
            return agent
        return self._set_flags(user_id, agent, opened=True)

    def update(
        self,
        user_id: str | None,
        agent_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        instructions: str | None = None,
        icon: str | None = None,
    ) -> OmniAgent | None:
        _check_icon(icon)
        agent = self.get(user_id, agent_id)
        if agent is None:
            return None
        if name is not None and agent.builtin == OMNI_BUILTIN:
            raise OmnigentError("Omni can't be renamed", code=ErrorCode.INVALID_INPUT)
        if icon is not None and agent.builtin == OMNI_BUILTIN:
            raise OmnigentError("Omni keeps its icon", code=ErrorCode.INVALID_INPUT)
        # Keep keys other features store in the block (e.g. the worker harness).
        stored = agent_block(agent.project) or {}
        block = {
            **stored,
            **_block(
                description=agent.description
                if description is None
                else _clean(description, field="description", max_chars=DESCRIPTION_MAX_CHARS),
                # Not agent.instructions: once the board is on that is the sealed mandate.
                instructions=_stored_instructions(stored)
                if instructions is None
                else _clean(instructions, field="instructions", max_chars=INSTRUCTIONS_MAX_CHARS),
                builtin=agent.builtin,
                identity=agent.identity,
            ),
        }
        if icon is not None:
            block["icon"] = icon
            if agent.unnamed:
                # Picked before its first turn ends, so that turn's introduction keeps it.
                block[ICON_CHOSEN_KEY] = True
        if name is not None and agent.unnamed:
            block[NAME_CHOSEN_KEY] = True
        config = {**agent.project.config, OMNI_AGENT_CONFIG_KEY: block}
        clean_name = (
            None
            if name is None
            else _clean(name, field="name", max_chars=NAME_MAX_CHARS, required=True)
        )
        try:
            project = self._projects.update(
                agent.id, user_id=user_id, name=clean_name, config=config
            )
        except OmnigentError as exc:
            if exc.code != ErrorCode.ALREADY_EXISTS or clean_name is None:
                raise
            if not self._free_deleted_name(user_id, clean_name):
                raise self._name_in_use(user_id, clean_name) from exc
            project = self._projects.update(
                agent.id, user_id=user_id, name=clean_name, config=config
            )
        return OmniAgent.from_project(project) if project is not None else None

    # ── Transfer ──────────────────────────────────────────────────

    def transfer(
        self, factory: FactoryRuntime | None, user_id: str | None, agent: OmniAgent, to: str
    ) -> OmniAgent:
        """Start moving *agent* from its owner *user_id* to the person *to*.

        Nothing about how it runs changes yet: it keeps running as its owner until
        *to* sets the identity (:meth:`set_identity`). *to* can see it meanwhile.

        :raises OmnigentError: ``FORBIDDEN`` unless *user_id* owns it; ``INVALID_INPUT``
            for Omni, a bad person id, or the owner themselves.
        """
        if agent.project.user_id != user_id or user_id is None:
            raise OmnigentError("Only the agent's owner can transfer it", code=ErrorCode.FORBIDDEN)
        if agent.builtin == OMNI_BUILTIN:
            raise OmnigentError("Omni can't be transferred", code=ErrorCode.INVALID_INPUT)
        recipient = (to or "").strip()
        if not recipient or len(recipient) > TRANSFER_TO_MAX_CHARS:
            raise OmnigentError(
                f"Name a person, in at most {TRANSFER_TO_MAX_CHARS} characters",
                code=ErrorCode.INVALID_INPUT,
            )
        if recipient == user_id:
            raise OmnigentError("You already own this agent", code=ErrorCode.INVALID_INPUT)
        pending = agent.transfer
        if pending is not None and pending["to"] != recipient:
            self._drop_recipient_view(factory, user_id, agent)
        raw = (agent_block(agent.project) or {}).get(TRANSFER_KEY)
        viewer = (
            pending is not None
            and pending["to"] == recipient
            and isinstance(raw, dict)
            and raw.get("viewer") is True
        )
        if not viewer and factory is not None:
            if factory.project_level(agent.project, recipient) is None:
                # They need to see the agent to take it over; a Viewer can't act as anyone.
                factory.grant_project(agent.project, recipient, LEVEL_READ, actor=user_id)
                viewer = True
        record: dict[str, Any] = {"to": recipient, "by": user_id, "at": now_epoch()}
        if viewer:
            record["viewer"] = True
        return self._set_owner_flags(user_id, agent, **{TRANSFER_KEY: record})

    def cancel_transfer(
        self, factory: FactoryRuntime | None, user_id: str | None, agent: OmniAgent
    ) -> OmniAgent:
        """Withdraw a transfer its recipient hasn't taken up; only the owner can."""
        if agent.project.user_id != user_id:
            raise OmnigentError(
                "Only the agent's owner can cancel its transfer", code=ErrorCode.FORBIDDEN
            )
        if agent.transfer is None:
            return agent
        self._drop_recipient_view(factory, user_id, agent)
        return self._set_owner_flags(user_id, agent, **{TRANSFER_KEY: None})

    def _set_owner_flags(self, user_id: str | None, agent: OmniAgent, **flags: Any) -> OmniAgent:
        """:meth:`_set_flags` for a write only the owner may make, refusing a stale one."""
        updated = self._set_flags(user_id, agent, **flags)
        if updated is agent:
            # _set_flags hands *agent* back when the write didn't land, i.e. ownership
            # moved since the read.
            raise OmnigentError(
                "The agent changed hands; reload and try again", code=ErrorCode.CONFLICT
            )
        return updated

    @staticmethod
    def _drop_recipient_view(
        factory: FactoryRuntime | None, user_id: str | None, agent: OmniAgent
    ) -> None:
        """Remove the Viewer share a transfer gave its recipient, if it gave one."""
        raw = (agent_block(agent.project) or {}).get(TRANSFER_KEY)
        if factory is None or agent.transfer is None or not isinstance(raw, dict):
            return
        if raw.get("viewer") and user_id is not None:
            if factory.project_level(agent.project, agent.transfer["to"]) == LEVEL_READ:
                factory.revoke_project(agent.project, agent.transfer["to"], actor=user_id)

    def set_identity(self, user_id: str | None, agent: OmniAgent) -> OmniAgent:
        """The transfer's recipient takes the agent over: it runs as them from now on.

        They become its owner. Ticket workers already running finish as the former
        owner (see :func:`omnigent.omni_agents.started_as_earlier_identity`); the
        former owner keeps an Editor's access, so they keep their thread with it but
        can't act as the new owner. Launch defaults naming the former owner's machine
        or agent are dropped. The board, its shares, mandate, memory and skills stay.

        :raises OmnigentError: ``FORBIDDEN`` unless the agent is being transferred to
            *user_id*; ``ALREADY_EXISTS`` when they already have a project by its name.
        """
        pending = agent.transfer
        if pending is None or user_id is None or pending["to"] != user_id:
            raise OmnigentError(
                "Only the person this agent is being transferred to can set its identity",
                code=ErrorCode.FORBIDDEN,
            )
        former = agent.project.user_id
        assert former is not None
        now = now_epoch()

        def rewrite(stored: dict[str, Any]) -> dict[str, Any] | None:
            stored_block = stored.get(OMNI_AGENT_CONFIG_KEY)
            if not isinstance(stored_block, dict):
                return None
            if _pending_transfer(stored_block.get(TRANSFER_KEY)) != pending:
                # A cancel or retarget since the read wins.
                return None
            block = {key: value for key, value in stored_block.items() if key != TRANSFER_KEY}
            transfers = block.get(TRANSFERS_KEY)
            block[TRANSFERS_KEY] = [
                *(transfers if isinstance(transfers, list) else ()),
                {
                    "from": former,
                    "to": user_id,
                    "by": pending.get("by"),
                    "at": pending.get("at"),
                    "identity_set_at": now,
                },
            ]
            earlier = block.get(EARLIER_IDENTITIES_KEY)
            block[EARLIER_IDENTITIES_KEY] = [
                *(earlier if isinstance(earlier, list) else ()),
                {
                    "identity": block.get("identity") or former,
                    # Launches that read the old owner just before the switch count too.
                    "until": now + EARLIER_IDENTITY_GRACE_SECONDS,
                },
            ]
            block["identity"] = user_id
            config = {
                key: value for key, value in stored.items() if key not in OWNER_LAUNCH_DEFAULTS
            }
            config[OMNI_AGENT_CONFIG_KEY] = block
            return config

        project = self._projects.reassign_owner(
            agent.id,
            user_id=former,
            new_owner=user_id,
            rewrite=rewrite,
            former_owner_level=LEVEL_EDIT,
        )
        moved = OmniAgent.from_project(project) if project is not None else None
        if moved is None:
            raise OmnigentError(
                "The agent changed while you were taking it over; reload and try again",
                code=ErrorCode.CONFLICT,
            )
        return moved

    def set_monthly_limit(
        self, user_id: str | None, agent_id: str, limit_micros: int | None
    ) -> OmniAgent | None:
        """Set the agent's monthly spend limit, or remove it with ``None``."""
        agent = self.get(user_id, agent_id)
        if agent is None:
            return None
        if limit_micros is not None and (
            type(limit_micros) is not int or not 0 < limit_micros <= MONTHLY_LIMIT_MAX_MICROS
        ):
            raise OmnigentError(
                "The monthly limit must be more than $0 and at most $1,000,000",
                code=ErrorCode.INVALID_INPUT,
            )
        block = {**(agent_block(agent.project) or {}), "monthly_limit_micros": limit_micros}
        if limit_micros is None:
            block.pop("monthly_limit_micros")
        project = self._projects.update(
            agent.id,
            user_id=user_id,
            config={**agent.project.config, OMNI_AGENT_CONFIG_KEY: block},
        )
        return OmniAgent.from_project(project) if project is not None else None

    def set_launch_defaults(
        self, user_id: str | None, agent_id: str, changes: dict[str, str | None]
    ) -> OmniAgent | None:
        """Save or clear (``None``) the agent's default ``model`` and ``effort``.

        They sit at the top of the project config, where the board's session
        defaults keep them, so chats and workers read one value.
        """
        agent = self.get(user_id, agent_id)
        if agent is None:
            return None
        config = dict(agent.project.config)
        for key, value in changes.items():
            if value is None:
                config.pop(key, None)
            else:
                config[key] = value
        project = self._projects.update(agent.id, user_id=user_id, config=config)
        return OmniAgent.from_project(project) if project is not None else None

    def set_slack_app(
        self, owner: str | None, agent_id: str, app: dict[str, Any] | None
    ) -> OmniAgent | None:
        """Record the agent's Slack app state, or forget it with ``None``."""
        agent = self.get(owner, agent_id)
        if agent is None:
            return None
        block = {**(agent_block(agent.project) or {}), SLACK_APP_KEY: app}
        if app is None:
            block.pop(SLACK_APP_KEY)
        project = self._projects.update(
            agent.id,
            user_id=owner,
            config={**agent.project.config, OMNI_AGENT_CONFIG_KEY: block},
        )
        return OmniAgent.from_project(project) if project is not None else None

    def find(self, agent_id: str) -> OmniAgent | None:
        """The live agent with *agent_id*, whoever owns it; check access before showing it."""
        project = self._projects.get_for_access([agent_id]).get(agent_id)
        agent = OmniAgent.from_project(project) if project is not None else None
        return agent if agent is not None and agent.deleted is None else None

    def reset_omni(self, user_id: str | None, threads: OmniAgentThreads) -> OmniAgent:
        """Archive *user_id*'s Omni threads and restore Omni's defaults."""
        omni = self.ensure_omni(user_id)
        threads.archive_all(user_id, omni)
        reset = self.update(
            user_id,
            omni.id,
            description=OMNI_DESCRIPTION,
            instructions=OMNI_INSTRUCTIONS,
        )
        assert reset is not None
        return reset


def ensure_thread_presentation(
    conversation_store: ConversationStore,
    thread_id: str,
    agent_store: AgentStore | None,
    *,
    conversation: Conversation | None = None,
    agent: Agent | None = None,
    agent_cache: AgentCache | None = None,
) -> bool:
    """Fill in the terminal labels a native-harness thread was started without.

    Omni starts a person's thread on the server, and no web composer stamps the labels
    the terminal view and its permission-mode chip are gated on. Only absent keys are
    written, so a wrapper already on the thread is kept; sub-agent and non-native
    threads are left as they are. Never raises: listing or opening the thread must not
    fail because its labels could not be read or written.

    :param conversation: The thread's row when the caller already holds it.
    :param agent: The bound agent's row when the caller already holds it.
    :param agent_cache: Cache for loading the bound agent's spec.
    :returns: Whether any label was written.
    """
    try:
        if conversation is None:
            conversation = conversation_store.get_conversation(thread_id)
        if (
            conversation is None
            or conversation.sub_agent_name
            or conversation.parent_conversation_id
        ):
            return False
        harness = resolve_session_harness(
            conversation, agent_store=agent_store, agent=agent, agent_cache=agent_cache
        )
        native = native_coding_agent_for_harness(harness)
        if native is None:
            return False
        missing = {
            key: value
            for key, value in native.presentation_labels.items()
            if key not in conversation.labels
        }
        if missing:
            # Conditional on the keys still being absent, so a harness switch that
            # lands between the read and this write isn't overwritten.
            return conversation_store.set_labels_if_match(
                thread_id, dict.fromkeys(missing), missing
            )
    except Exception:
        _logger.exception("Could not set the presentation labels on thread %s", thread_id)
    return False


class OmniAgentThreads:
    """Each person's one ongoing chat with an agent, found by its label.

    :param conversation_store: Where chats and their labels live.
    :param permission_store: Who owns each chat, or ``None`` when auth is off.
    """

    def __init__(
        self, conversation_store: ConversationStore, permission_store: PermissionStore | None
    ) -> None:
        self._conversations = conversation_store
        self._permissions = permission_store

    def _is_owner(self, user_id: str | None, conversation_id: str) -> bool:
        if self._permissions is None or user_id is None:
            return True
        return get_session_owner_id(conversation_id, self._permissions) == user_id

    def problem(self, user_id: str | None, agent: OmniAgent, conversation_id: str) -> str | None:
        """Why *conversation_id* can't be the caller's thread with *agent*, or ``None``."""
        conversation = self._conversations.get_conversation(conversation_id, label_keys=())
        if conversation is None:
            return "The chat doesn't exist"
        if conversation.archived:
            return "The chat is archived"
        if conversation.project_id != agent.project.id:
            return "The chat isn't on this agent"
        if not self._is_owner(user_id, conversation_id):
            return "The chat isn't yours"
        return None

    def _live(
        self,
        user_id: str | None,
        agent: OmniAgent,
        key: str = THREAD_LABEL_KEY,
        value: str | None = None,
        *,
        any_value: bool = False,
    ) -> list[Conversation]:
        """The caller's live chats on the agent's project whose *key* label is *value*
        (the agent's id by default), or set at all with *any_value*, oldest first."""
        wanted = agent.id if value is None else value
        found: list[Conversation] = []
        after: str | None = None
        while True:
            ids = self._conversations.list_project_conversation_ids_page(
                agent.project.id, after=after, limit=THREAD_SCAN_PAGE
            )
            if not ids:
                break
            batch = self._conversations.get_conversations(ids, label_keys=(key,))
            found.extend(
                conversation
                for conversation in batch.values()
                if (
                    bool(conversation.labels.get(key))
                    if any_value
                    else conversation.labels.get(key) == wanted
                )
                and not conversation.archived
                and conversation.project_id == agent.project.id
                and self._is_owner(user_id, conversation.id)
            )
            if len(ids) < THREAD_SCAN_PAGE:
                break
            after = ids[-1]
        return sorted(found, key=lambda conversation: (conversation.created_at, conversation.id))

    def _archive(self, agent: OmniAgent, conversation_id: str) -> None:
        self._conversations.archive_conversation_if_project(
            conversation_id, expected_project_id=agent.project.id
        )

    def current(self, user_id: str | None, agent: OmniAgent) -> str | None:
        """The caller's thread with *agent*: the oldest live labeled chat.

        Read-only, so viewing the thread never archives a chat the person opened.
        """
        live = self._live(user_id, agent)
        return live[0].id if live else None

    def claim(
        self, user_id: str | None, agent: OmniAgent, conversation_id: str
    ) -> tuple[str, bool]:
        """Label *conversation_id* as the caller's thread unless one already exists.

        :returns: ``(thread id, claimed)``; ``claimed`` is false when an existing thread
            won, in which case *conversation_id* is archived.
        :raises OmnigentError: ``INVALID_INPUT`` when the chat can't be the thread.
        """
        if problem := self.problem(user_id, agent, conversation_id):
            raise OmnigentError(problem, code=ErrorCode.INVALID_INPUT)
        if self._conversations.get_labels(conversation_id, (TASK_CHAT_LABEL_KEY,)).get(
            TASK_CHAT_LABEL_KEY
        ):
            raise OmnigentError("The chat is about one task", code=ErrorCode.INVALID_INPUT)
        # An existing thread always wins, even against a chat created in the same
        # second; only simultaneous first claims fall back to the (created_at, id) order.
        existing = self.current(user_id, agent)
        if existing is not None and existing != conversation_id:
            self._archive(agent, conversation_id)
            return existing, False
        self._conversations.set_labels(conversation_id, {THREAD_LABEL_KEY: agent.id})
        winner = self.current(user_id, agent)
        return (winner or conversation_id), winner in (None, conversation_id)

    def task_chat(self, user_id: str | None, agent: OmniAgent, ticket_id: str) -> str | None:
        """The caller's chat about the task *ticket_id*: the oldest live one."""
        live = self._live(user_id, agent, TASK_CHAT_LABEL_KEY, ticket_id)
        return live[0].id if live else None

    def claim_task_chat(
        self, user_id: str | None, agent: OmniAgent, ticket_id: str, conversation_id: str
    ) -> tuple[str, bool]:
        """Make *conversation_id* the caller's chat about *ticket_id*, unless one exists.

        The caller checks the task is theirs to read. A chat that already is the thread
        or another task's chat can't be claimed, so each stays one conversation.

        :returns: ``(chat id, claimed)``, as :meth:`claim` does; a chat that lost to an
            existing one is archived.
        :raises OmnigentError: ``INVALID_INPUT`` when the chat can't be the task's chat.
        """
        if problem := self.problem(user_id, agent, conversation_id):
            raise OmnigentError(problem, code=ErrorCode.INVALID_INPUT)
        labels = self._conversations.get_labels(
            conversation_id, (THREAD_LABEL_KEY, TASK_CHAT_LABEL_KEY)
        )
        if labels.get(THREAD_LABEL_KEY):
            raise OmnigentError(
                "The chat is the thread with the agent", code=ErrorCode.INVALID_INPUT
            )
        if labels.get(TASK_CHAT_LABEL_KEY) not in (None, "", ticket_id):
            raise OmnigentError("The chat is about another task", code=ErrorCode.INVALID_INPUT)
        existing = self.task_chat(user_id, agent, ticket_id)
        if existing is not None and existing != conversation_id:
            self._archive(agent, conversation_id)
            return existing, False
        self._conversations.set_labels(conversation_id, {TASK_CHAT_LABEL_KEY: ticket_id})
        winner = self.task_chat(user_id, agent, ticket_id)
        if winner is not None and winner != conversation_id:
            # A simultaneous first open labelled an older chat too: that one is the
            # task's, and this one goes, so the task never has two.
            self._archive(agent, conversation_id)
            return winner, False
        # A newer chat labelled first may have claimed it already; the oldest wins, so it goes.
        for conversation in self._live(user_id, agent, TASK_CHAT_LABEL_KEY, ticket_id):
            if conversation.id != conversation_id:
                self._archive(agent, conversation.id)
        return conversation_id, True

    def archive_all(self, user_id: str | None, agent: OmniAgent) -> None:
        """Archive the caller's thread and their chats about tasks, for a fresh start."""
        for conversation in self._live(user_id, agent):
            self._archive(agent, conversation.id)
        for conversation in self._live(user_id, agent, TASK_CHAT_LABEL_KEY, any_value=True):
            self._archive(agent, conversation.id)
