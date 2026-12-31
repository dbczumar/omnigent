# Before editing, read CLAUDE.md in this directory.
"""An Omni Agent's skills, kept in its project: whole folders, latest version only.

A skill is a folder: ``SKILL.md`` (front matter with the skill's name and description,
then its instructions) plus any scripts and reference files, all UTF-8 text. Each
skill is one beta document on the agent's project, so the project is the source of
truth, a write replaces the folder in one transaction, and a deleted skill is gone.
There is no history.

Who writes:

- The agent's own sessions, through :mod:`.skill_tools`, with no approval. A person's
  chat with the agent is private, though, and skills are shared with everyone who uses
  the agent, so a write from one waits for that person's OK (:func:`ask_person`). A
  worker on a task acts for the task's requester: its write is shared at once only when
  it cites a source everyone can see, and otherwise waits for the requester's OK.
- The agent's Managers, through :mod:`.skill_routes`. Editors and Viewers only read.

Delivery into running sessions reads :func:`read_skills` and listens with
:func:`add_skills_listener`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import unicodedata
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.skill_docs import (
    is_revision_conflict,
    is_store_error,
    page_max,
    skill_max_bytes,
)
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.system_skills import refuse_system_skill

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

SKILL_KIND = "agent_skill"
SAVE_KIND = "agent_skill_save"
SKILL_FILE = "SKILL.md"
#: Claude Code's rule for a skill's name, so a folder can be delivered as-is.
SKILL_NAME_MAX_CHARS = 64
SKILL_NAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
DESCRIPTION_MAX_CHARS = 1024
SKILL_FILES_MAX = 64
SKILL_PATH_MAX_CHARS = 255
SKILLS_MAX = 100
_PAGE = 50
_VERSION = 1


def _invalid(message: str) -> OmnigentError:
    return OmnigentError(message, code=ErrorCode.INVALID_INPUT)


@dataclass(frozen=True)
class AgentSkill:
    """One skill's latest folder.

    :param files: Relative POSIX path to UTF-8 text, ``SKILL.md`` included.
    :param updated_by: Who wrote it last: a person's id, or ``session:<id>`` for the agent.
    """

    name: str
    description: str
    files: dict[str, str]
    updated_at: int
    updated_by: str | None

    @property
    def instructions(self) -> str:
        """``SKILL.md`` after its front matter."""
        return _body(self.files.get(SKILL_FILE, ""))


def skill_name(raw: object) -> str:
    """*raw* as a skill name: lowercase letters, digits and single hyphens."""
    if not isinstance(raw, str):
        raise _invalid("A skill name must be text")
    name = raw.strip()
    if len(name) > SKILL_NAME_MAX_CHARS or not SKILL_NAME_PATTERN.fullmatch(name):
        raise _invalid(
            f"A skill name uses lowercase letters, digits and hyphens, at most "
            f"{SKILL_NAME_MAX_CHARS} characters, e.g. 'review-migrations'"
        )
    return name


def _description(raw: object) -> str:
    if not isinstance(raw, str):
        raise _invalid("A skill description must be text")
    text = " ".join(raw.split())
    if not text:
        raise _invalid("A skill needs a description: what it's for and when to use it")
    if len(text) > DESCRIPTION_MAX_CHARS:
        raise _invalid(f"A skill description is at most {DESCRIPTION_MAX_CHARS} characters")
    return text


def _path(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise _invalid("A skill file needs a path, e.g. 'scripts/check.sh'")
    text = unicodedata.normalize("NFC", raw.strip())
    if "\\" in text or "\x00" in text or text.startswith("/") or len(text) > SKILL_PATH_MAX_CHARS:
        raise _invalid(f"{raw!r} isn't a relative path inside the skill's folder")
    parts = PurePosixPath(text).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise _invalid(f"{raw!r} isn't a relative path inside the skill's folder")
    path = "/".join(parts)
    # Case variants too: on a case-insensitive disk they'd replace the generated SKILL.md.
    if path.casefold() == SKILL_FILE.casefold():
        raise _invalid(f"Give {SKILL_FILE} as the skill's instructions, not as a file")
    return path


def _text(raw: object, what: str) -> str:
    if not isinstance(raw, str):
        raise _invalid(f"{what} must be text")
    return raw


def _front_matter(name: str, description: str) -> str:
    # A JSON string is a YAML double-quoted scalar, so any description parses.
    return f"---\nname: {name}\ndescription: {json.dumps(description, ensure_ascii=False)}\n---\n"


def _body(skill_md: str) -> str:
    if skill_md.startswith("---\n"):
        end = skill_md.find("\n---\n", 4)
        if end != -1:
            return skill_md[end + 5 :].lstrip("\n")
    return skill_md


def _key(name: str) -> str:
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class SkillChange:
    """A requested write: a new skill needs *description* and *instructions*.

    :param files: Paths to write, and ``None`` for each path to remove.
    """

    name: str
    description: str | None = None
    instructions: str | None = None
    files: Mapping[str, str | None] | None = None

    @classmethod
    def parse(cls, arguments: Mapping[str, Any]) -> SkillChange:
        """Check a write's arguments: ``name``, ``description``, ``instructions``, ``files``."""
        name = skill_name(arguments.get("name"))
        description = arguments.get("description")
        instructions = arguments.get("instructions")
        raw_files = arguments.get("files")
        files: dict[str, str | None] | None = None
        if raw_files is not None:
            if not isinstance(raw_files, Mapping):
                raise _invalid("files maps each path to its text, or to null to remove it")
            files = {}
            for path, text in raw_files.items():
                files[_path(path)] = None if text is None else _text(text, f"File {path!r}")
        return cls(
            name=name,
            description=None if description is None else _description(description),
            instructions=None if instructions is None else _text(instructions, "instructions"),
            files=files,
        )

    def as_arguments(self) -> dict[str, Any]:
        stored: dict[str, Any] = {"name": self.name}
        for field in ("description", "instructions", "files"):
            value = getattr(self, field)
            if value is not None:
                stored[field] = dict(value) if field == "files" else value
        return stored

    def applied(self, current: Mapping[str, Any] | None, *, by: str | None) -> dict[str, Any]:
        """The stored payload after this change, from *current* or from nothing."""
        if current is None and (self.description is None or self.instructions is None):
            raise _invalid(
                f"There's no skill named {self.name!r} yet; a new skill needs a "
                "description and instructions"
            )
        files = dict(current.get("files") or {}) if current is not None else {}
        for path, text in (self.files or {}).items():
            if text is None:
                files.pop(path, None)
            else:
                files[path] = text
        if len(files) + 1 > SKILL_FILES_MAX:
            raise _invalid(f"A skill holds at most {SKILL_FILES_MAX} files, {SKILL_FILE} included")
        payload = {
            "v": _VERSION,
            "name": self.name,
            "description": (
                self.description if self.description is not None else current["description"]  # type: ignore[index]
            ),
            "instructions": (
                self.instructions if self.instructions is not None else current["instructions"]  # type: ignore[index]
            ),
            "files": files,
            "updated_by": by,
        }
        _require_fits(payload)
        return payload


def _require_fits(payload: Mapping[str, Any]) -> None:
    size = len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    if size > (limit := skill_max_bytes()):
        raise _invalid(
            f"A skill holds at most {limit // 1024} KiB of text; "
            "move long reference material out or split the skill"
        )


def _skill(payload: Mapping[str, Any], updated_at: int) -> AgentSkill | None:
    try:
        name = payload["name"]
        description = payload["description"]
        files = dict(payload.get("files") or {})
        skill_md = _front_matter(name, description) + "\n" + payload["instructions"]
    except (KeyError, TypeError):
        return None
    return AgentSkill(
        name=name,
        description=description,
        files={SKILL_FILE: skill_md, **files},
        updated_at=updated_at,
        updated_by=payload.get("updated_by"),
    )


# ── Listeners ──────────────────────────────────────────────────────────────

_listeners: list[Callable[[str], None]] = []
_listeners_lock = threading.Lock()


def add_skills_listener(callback: Callable[[str], None]) -> Callable[[], None]:
    """Call *callback* with the project id after each committed skill change.

    :returns: A function that removes it.
    """
    with _listeners_lock:
        _listeners.append(callback)

    def remove() -> None:
        with _listeners_lock:
            if callback in _listeners:
                _listeners.remove(callback)

    return remove


def _changed(project_id: str) -> None:
    with _listeners_lock:
        listeners = tuple(_listeners)
    for callback in listeners:
        try:
            callback(project_id)
        except Exception:  # A listener must not undo a saved change.
            # The change is saved; a failed push only waits for the next launch.
            _logger.warning("A skills listener failed", exc_info=True)


# ── Store ──────────────────────────────────────────────────────────────────


def skills_home(factory: FactoryRuntime, project: Project | None) -> Project | None:
    """The agent whose skills *project*'s sessions use, or ``None`` for no agent's.

    An agent's own project is its own home, so a team member keeps its own skills. A project
    scaled up from one of an agent's tasks uses that agent's, once the task names the project
    back, as scaling up records it on both ends.
    """
    from omnigent.omni_agents.task_projects import linked_task, task_project_id

    if project is None:
        return None
    if agent_block(project.config) is not None:
        return project
    link = linked_task(project)
    if link is None:
        return None
    board = factory.project(link[0], refresh_gate=False)
    # Scaling up makes the project the board owner's, so anyone else's project claiming the
    # task would otherwise take the agent's skills.
    if board is None or board.user_id != project.user_id or agent_block(board.config) is None:
        return None
    ticket = factory.tickets.get_ticket(board.id, link[1])
    if ticket is None or task_project_id(ticket) != project.id:
        return None
    return board


def agent_project_active(factory: FactoryRuntime, project_id: str) -> bool:
    """Whether *project_id* is an agent's project with Factory on, so it keeps skills."""
    project = factory.project(project_id, refresh_gate=False)
    return (
        project is not None
        and agent_block(project.config) is not None
        and factory.project_active(project)
    )


#: What a person who may not replace a shared skill is told.
NOT_YOURS_SKILL = (
    "Only a Manager, or the person who last changed this skill, can replace or delete it. "
    "A new skill needs a new name."
)


def may_replace(current: AgentSkill | None, level: int | None, person: str | None) -> bool:
    """Whether *person*, at *level*, may replace or delete *current* on the shared board.

    As for shared memory: a Manager may change any skill, and anyone else only one a
    person last wrote. A skill last written by a session (``session:<id>``) is no
    person's, so only a Manager may change it. A new skill is anyone's to add.
    """
    from omnigent.server.auth import LEVEL_MANAGE

    if current is None or (level or 0) >= LEVEL_MANAGE:
        return True
    return person is not None and current.updated_by == person


def _store_error(error: ValueError) -> OmnigentError:
    _logger.info("Skill write refused by the store: %s", type(error).__name__)
    return _invalid(f"Couldn't save the skill: {error}")


def read_skills(factory: FactoryRuntime, project_id: str) -> list[AgentSkill]:
    """Every skill on the agent's project, latest folders, sorted by name.

    No access check: callers decide who may read. ``[]`` for any other project.
    """
    if not agent_project_active(factory, project_id):
        return []
    found: list[AgentSkill] = []
    after: str | None = None
    while True:
        page = factory.beta.list_docs(project_id, SKILL_KIND, after=after, limit=_PAGE)
        for doc in page.items:
            skill = _skill(doc.payload, doc.updated_at)
            if skill is not None:
                found.append(skill)
        if page.next_cursor is None or len(found) >= SKILLS_MAX:
            break
        after = page.next_cursor
    return sorted(found, key=lambda skill: skill.name)


def read_skill(factory: FactoryRuntime, project_id: str, name: str) -> AgentSkill | None:
    """One skill's latest folder, or ``None``."""
    name = skill_name(name)
    if not agent_project_active(factory, project_id):
        return None
    doc = factory.beta.get_doc(project_id, SKILL_KIND, _key(name))
    if doc is None or doc.payload.get("name") != name:
        return None
    return _skill(doc.payload, doc.updated_at)


def write_skill(
    factory: FactoryRuntime,
    project_id: str,
    change: SkillChange,
    *,
    by: str | None,
    check: Callable[[Mapping[str, Any] | None], None] | None = None,
) -> tuple[AgentSkill, bool]:
    """Apply *change*, creating the skill if it's new. No access check.

    :param check: Raises to refuse the change, given the stored skill it applies to
        (``None`` when it's new), as the save reads it.
    :returns: The saved skill, and whether it was created.
    """
    refuse_system_skill(change.name)
    if not agent_project_active(factory, project_id):
        raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    key = _key(change.name)
    created = False
    try:
        for _attempt in range(2):
            refusal: list[OmnigentError] = []

            def edit(
                current: dict[str, Any], refusal: list[OmnigentError] = refusal
            ) -> dict[str, Any] | None:
                try:
                    if check is not None:
                        check(current)
                    return change.applied(current, by=by)
                except OmnigentError as error:
                    refusal.append(error)
                    return None

            if factory.beta.update_doc(project_id, SKILL_KIND, key, edit):
                break
            if refusal:
                raise refusal[0]
            if check is not None:
                check(None)
            payload = change.applied(None, by=by)
            try:
                factory.beta.put_doc(
                    project_id,
                    SKILL_KIND,
                    key,
                    payload,
                    insert_only=True,
                    conflict_message="The skill was created meanwhile",
                )
            except ValueError as error:
                if not is_revision_conflict(error):
                    raise
                continue  # Created meanwhile: apply the change to it instead.
            created = True
            break
        else:
            raise OmnigentError("The skill is changing; try again", code=ErrorCode.CONFLICT)
    except ValueError as error:
        if is_store_error(error):
            raise _store_error(error) from error
        # The column refuses a payload that won't compress into its stored limit.
        raise _invalid(
            "The skill is too large to store; move long reference material out or split it"
        ) from error
    saved = read_skill(factory, project_id, change.name)
    if saved is None:
        raise OmnigentError("The skill was deleted meanwhile", code=ErrorCode.CONFLICT)
    _changed(project_id)
    return saved, created


def delete_skill(factory: FactoryRuntime, project_id: str, name: str) -> bool:
    """Delete a skill; whether it existed. No access check."""
    name = skill_name(name)
    refuse_system_skill(name)
    if not agent_project_active(factory, project_id):
        raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    deleted = factory.beta.delete_doc(project_id, SKILL_KIND, _key(name))
    if deleted:
        _changed(project_id)
    return deleted


# ── A person's OK for a write from their private chat ──────────────────────
#
# Stands in for the "Save for everyone" ask of per-person memory until it can be shared:
# a pending record the agent can't approve, decided only by that person in person.

SAVE_BLOCK = "omni-skill-save"
CHOICES = ("everyone", "discard")
_ANSWERS = ("saved", "deleted", "discarded")


@dataclass(frozen=True)
class PendingSave:
    id: str
    person: str
    session_id: str
    change: SkillChange
    created_at: int
    #: The person is asked to delete the skill rather than save *change*.
    delete: bool = False
    #: A worker on the person's task asked, so the person's rights gate the approval.
    from_task: bool = False
    #: How the person answered (``"saved"``, ``"deleted"`` or ``"discarded"``), kept so
    #: the chat's card still says so after a reload; ``None`` while it waits.
    answered: str | None = None


def ask_person(
    factory: FactoryRuntime,
    project_id: str,
    change: SkillChange,
    *,
    person: str,
    session_id: str,
    delete: bool = False,
    from_task: bool = False,
) -> PendingSave:
    """Hold *change*, or the skill's deletion, until *person* says to apply it for everyone.

    The change is checked now against the current skill, and applied again when
    approved, so edits made meanwhile are kept. *from_task* marks a worker's ask, which
    :func:`decide_save` holds to the requester's rights.
    """
    refuse_system_skill(change.name)
    current = factory.beta.get_doc(project_id, SKILL_KIND, _key(change.name))
    if delete:
        if current is None:
            raise OmnigentError(f"No skill named {change.name!r}", code=ErrorCode.NOT_FOUND)
    else:
        change.applied(current.payload if current is not None else None, by=person)
    save_id = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "v": _VERSION,
        "person": person,
        "session_id": session_id,
        "change": change.as_arguments(),
    }
    if delete:
        payload["delete"] = True
    if from_task:
        payload["from_task"] = True
    _require_fits(payload)
    try:
        factory.beta.put_doc(project_id, SAVE_KIND, save_id, payload)
    except ValueError as error:
        if is_store_error(error):
            raise _store_error(error) from error
        raise _invalid(
            "The skill is too large to store; move long reference material out or split it"
        ) from error
    return PendingSave(
        save_id, person, session_id, change, int(factory.beta.now()), delete, from_task
    )


#: Most pages of saves read for the names of those still waiting. Answered saves are
#: kept and keys are random, so a waiting one can be on any page.
PENDING_NAMES_PAGES = 50


def skill_names(factory: FactoryRuntime, project_id: str) -> list[str]:
    """The agent's saved skills' names, and those of saves still waiting."""
    names = [skill.name for skill in read_skills(factory, project_id)]
    after: str | None = None
    for _ in range(PENDING_NAMES_PAGES):
        page = factory.beta.list_docs(project_id, SAVE_KIND, after=after, limit=page_max())
        for doc in page.items:
            change = doc.payload.get("change")
            name = change.get("name") if isinstance(change, dict) else None
            if doc.payload.get("answered") is None and isinstance(name, str):
                names.append(name)
        if page.next_cursor is None:
            break
        after = page.next_cursor
    return names


def save_block(project_id: str, save_id: str) -> str:
    """The fenced block a chat shows as the ask, naming the agent and the pending save."""
    return f"```{SAVE_BLOCK}\n{json.dumps({'agent': project_id, 'save': save_id})}\n```"


def read_save(factory: FactoryRuntime, project_id: str, save_id: str) -> PendingSave | None:
    if not re.fullmatch(r"[0-9a-f]{32}", save_id or ""):
        return None
    doc = factory.beta.get_doc(project_id, SAVE_KIND, save_id)
    if doc is None:
        return None
    try:
        change = SkillChange.parse(doc.payload["change"])
        return PendingSave(
            save_id,
            doc.payload["person"],
            doc.payload["session_id"],
            change,
            doc.updated_at,
            bool(doc.payload.get("delete")),
            bool(doc.payload.get("from_task")),
            answered if (answered := doc.payload.get("answered")) in _ANSWERS else None,
        )
    except (KeyError, TypeError, OmnigentError):
        return None


def decide_save(
    factory: FactoryRuntime,
    project_id: str,
    save_id: str,
    *,
    person: str | None,
    choice: str,
    level: int | None,
) -> tuple[str, AgentSkill | None]:
    """*person*'s answer: ``"everyone"`` applies the change, ``"discard"`` drops it.

    Saving needs *person* to be an Editor. A save a worker asked for on the person's task
    must also be one they may replace (:func:`may_replace`), as for shared memory; a
    person's own chat otherwise applies as it always has. The pending save is marked
    answered, keeping only the skill's name, once the change is applied, so a refused
    write leaves it for the person to try again or discard.

    :param level: *person*'s level on the agent.
    :returns: ``"saved"`` with the skill, or ``"deleted"`` or ``"discarded"`` with ``None``.
    :raises OmnigentError: ``NOT_FOUND`` for a missing save or someone else's;
        ``FORBIDDEN`` when *person* may not share this change.
    """
    if choice not in CHOICES:
        raise _invalid(f"choice is one of {', '.join(CHOICES)}")
    pending = read_save(factory, project_id, save_id)
    if pending is None or pending.person != person or pending.answered is not None:
        raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
    skill: AgentSkill | None = None
    status = "discarded"
    if choice == "everyone":
        from omnigent.server.auth import LEVEL_EDIT

        # A Viewer can't share a skill, whether their chat or a worker on their task asked.
        if (level or 0) < LEVEL_EDIT:
            raise OmnigentError(
                "Only an Editor of this agent can save a skill for everyone",
                code=ErrorCode.FORBIDDEN,
            )
        if pending.from_task:
            current = read_skill(factory, project_id, pending.change.name)
            if not may_replace(current, level, person):
                raise OmnigentError(NOT_YOURS_SKILL, code=ErrorCode.FORBIDDEN)
        if pending.delete:
            delete_skill(factory, project_id, pending.change.name)
            status = "deleted"
        else:
            skill, _created = write_skill(factory, project_id, pending.change, by=person)
            status = "saved"
    answered: dict[str, Any] = {
        "v": _VERSION,
        "person": pending.person,
        "session_id": pending.session_id,
        "change": {"name": pending.change.name},
        "answered": status,
    }
    if pending.delete:
        answered["delete"] = True
    marked = factory.beta.update_doc(
        project_id,
        SAVE_KIND,
        save_id,
        lambda _payload: answered,
        # A save applied the change, so it wins over a discard that raced it.
        matches=lambda payload: (
            payload.get("answered") in ((None, "discarded") if choice == "everyone" else (None,))
        ),
        # Answering never fails for a busy agent; a delete never spent a write either.
        take_quota=False,
    )
    if not marked and choice == "discard":
        # Answered meanwhile; a second "everyone" re-applies the same change harmlessly.
        raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
    return status, skill


# ── Startup text ───────────────────────────────────────────────────────────

#: Most bytes of skill lines in the startup text; it counts against the startup budget.
SKILL_INDEX_MAX_BYTES = 2048
INDEX_DESCRIPTION_MAX_CHARS = 200

#: The skills section's heading: shared procedures, ranked below the agent's rules.
SKILLS_HEADING = "## This agent's skills (shared procedures, below its rules)\n"

SKILLS_GUIDANCE = (
    SKILLS_HEADING
    + """\
Skills are this agent's reusable procedures and reference material, shared with \
everyone who uses it. Each is a folder: SKILL.md (what it's for, then the steps) plus \
any scripts or reference files.
- **Where things go:** standing behavior goes in the mandate, a reusable procedure \
or reference goes in a skill, and facts go in memory. Never name a skill in the \
mandate: the list below offers each one, so its description says when to use it.
- **Make a skill** when someone teaches you a procedure ("when reviewing migrations, \
follow this checklist"), when you notice you repeat one, or right after a multi-step \
procedure you worked out succeeds and would help again (how to sign in somewhere, the \
query that finally worked). Write it with `omni_skill_write`; change or remove it the \
same way, or with `omni_skill_delete`.
- **Fix the skill that caused a miss:** when a skill you followed was wrong or missed \
a step, make a targeted edit to that skill, not a new one beside it.
- **Use them:** below are each skill's name and description. When one is relevant, \
read it in full with `omni_skill_read` and follow it.
- In a person's private chat, or on a task someone asked for, a new or changed skill \
waits for that person's OK, since everyone will use it, unless it cites a `source` \
everyone with access can see. Tell them with the tool's one-line `reply`.
- A person's own procedures that aren't for everyone stay as their saved workflows."""
)


def skills_index(skills: list[AgentSkill]) -> str:
    """One line per skill, within :data:`SKILL_INDEX_MAX_BYTES`."""
    if not skills:
        return "This agent has no skills yet."
    lines: list[str] = []
    used = 0
    for position, skill in enumerate(skills):
        description = skill.description
        if len(description) > INDEX_DESCRIPTION_MAX_CHARS:
            description = description[: INDEX_DESCRIPTION_MAX_CHARS - 1].rstrip() + "…"
        line = f"- `{skill.name}`: {description}"
        size = len(line.encode("utf-8")) + 1
        left = len(skills) - position - 1
        trailer = len(_more_line(left).encode("utf-8")) + 1 if left else 0
        if used + size + trailer > SKILL_INDEX_MAX_BYTES:
            lines.append(_more_line(len(skills) - position))
            break
        lines.append(line)
        used += size
    return "\n".join(lines)


def _more_line(count: int) -> str:
    return f"- …and {count} more: call `omni_skill_list`."
