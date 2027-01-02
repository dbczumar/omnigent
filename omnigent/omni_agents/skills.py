"""An Omni Agent's skills: whole folders, latest version only, one document each.

A skill is ``SKILL.md`` (front matter with its name and description, then its
instructions) plus any scripts and reference files. Sessions write through
:mod:`.skill_tools`, Managers through :mod:`.skill_routes`; a write a person must OK is
held as a :class:`PendingSave` until they answer (:func:`decide_save`).
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
import threading
import unicodedata
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Protocol

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.memory import DocStore, StoredDoc
from omnigent.omni_agents.text_patterns import HEX_ID_PATTERN
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE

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
SKILL_MAX_BYTES = 64 * 1024
SKILLS_MAX = 100
_PAGE = 50
_VERSION = 1


def _invalid(message: str) -> OmnigentError:
    return OmnigentError(message, code=ErrorCode.INVALID_INPUT)


@dataclass(frozen=True)
class AgentSkill:
    """One skill's latest folder; *updated_by* is a person's id or ``session:<id>``."""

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
    name = raw.strip() if isinstance(raw, str) else ""
    if len(name) > SKILL_NAME_MAX_CHARS or not SKILL_NAME_PATTERN.fullmatch(name):
        raise _invalid(f"A skill name is like 'review-migrations', {SKILL_NAME_MAX_CHARS} max")
    return name


def _description(raw: object) -> str:
    text = " ".join(raw.split()) if isinstance(raw, str) else ""
    if not text or len(text) > DESCRIPTION_MAX_CHARS:
        raise _invalid(f"A skill needs a description of at most {DESCRIPTION_MAX_CHARS} chars")
    return text


def _path(raw: object) -> str:
    text = unicodedata.normalize("NFC", raw.strip()) if isinstance(raw, str) else ""
    parts = PurePosixPath(text).parts
    unsafe = "\\" in text or "\x00" in text or text.startswith("/")
    if unsafe or not parts or len(text) > SKILL_PATH_MAX_CHARS or {".", ".."} & set(parts):
        raise _invalid(f"{raw!r} isn't a relative path inside the skill's folder")
    path = "/".join(parts)
    # Case variants too: on a case-insensitive disk they'd replace the generated SKILL.md.
    if path.casefold() == SKILL_FILE.casefold():
        raise _invalid(f"Give {SKILL_FILE} as the skill's instructions, not as a file")
    return path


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


def _require_fits(payload: Mapping[str, Any]) -> None:
    size = len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    if size > SKILL_MAX_BYTES:
        raise _invalid(f"A skill holds at most {SKILL_MAX_BYTES // 1024} KiB; split it")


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
        description = arguments.get("description")
        instructions = arguments.get("instructions")
        if instructions is not None and not isinstance(instructions, str):
            raise _invalid("instructions must be text")
        raw_files = arguments.get("files")
        files: dict[str, str | None] | None = None
        if raw_files is not None:
            if not isinstance(raw_files, Mapping):
                raise _invalid("files maps each path to its text, or to null to remove it")
            if not all(text is None or isinstance(text, str) for text in raw_files.values()):
                raise _invalid("Each file's text must be text, or null to remove it")
            files = {_path(path): text for path, text in raw_files.items()}
        return cls(
            name=skill_name(arguments.get("name")),
            description=None if description is None else _description(description),
            instructions=instructions,
            files=files,
        )

    def renamed(self, name: str) -> SkillChange:
        return SkillChange(name, self.description, self.instructions, self.files)

    def as_arguments(self) -> dict[str, Any]:
        files = dict(self.files) if self.files is not None else None
        fields = {"description": self.description, "instructions": self.instructions}
        stored = {"name": self.name, **fields, "files": files}
        return {field: value for field, value in stored.items() if value is not None}

    def applied(self, current: Mapping[str, Any] | None, *, by: str | None) -> dict[str, Any]:
        """The stored payload after this change, from *current* or from nothing."""
        if current is None and (self.description is None or self.instructions is None):
            raise _invalid(f"A new skill {self.name!r} needs a description and instructions")
        merged = {**((current or {}).get("files") or {}), **(self.files or {})}
        files = {path: text for path, text in merged.items() if text is not None}
        if len(files) + 1 > SKILL_FILES_MAX:
            raise _invalid(f"A skill holds at most {SKILL_FILES_MAX} files, {SKILL_FILE} included")
        base = current or {}
        description = base["description"] if self.description is None else self.description
        instructions = base["instructions"] if self.instructions is None else self.instructions
        payload = {"v": _VERSION, "name": self.name, "description": description}
        payload |= {"instructions": instructions, "files": files, "updated_by": by}
        _require_fits(payload)
        return payload


def _skill(payload: Mapping[str, Any], updated_at: int) -> AgentSkill | None:
    try:
        name, description = payload["name"], payload["description"]
        skill_md = _front_matter(name, description) + "\n" + payload["instructions"]
        files = dict(payload.get("files") or {})
    except (KeyError, TypeError):
        return None
    files = {SKILL_FILE: skill_md, **files}
    return AgentSkill(name, description, files, updated_at, payload.get("updated_by"))


def skill_view(skill: AgentSkill, *, full: bool = False) -> dict[str, Any]:
    """The JSON shape tools and routes return for *skill*."""
    view: dict[str, Any] = {"name": skill.name, "description": skill.description}
    view["updated_at"] = skill.updated_at
    if full:
        view["instructions"] = skill.instructions
        view["files"] = {path: text for path, text in skill.files.items() if path != SKILL_FILE}
    return view


# ── Listeners ──────────────────────────────────────────────────────────────

_listeners: list[Callable[[str], None]] = []
_listeners_lock = threading.Lock()


def add_skills_listener(callback: Callable[[str], None]) -> Callable[[], None]:
    """Call *callback* with the agent's id after each committed change; returns a remover."""
    with _listeners_lock:
        _listeners.append(callback)

    def remove() -> None:
        with _listeners_lock:
            if callback in _listeners:
                _listeners.remove(callback)

    return remove


def _changed(agent_id: str) -> None:
    with _listeners_lock:
        listeners = tuple(_listeners)
    for callback in listeners:
        try:
            callback(agent_id)
        except Exception:  # The change is saved; a failed push waits for the next launch.
            _logger.warning("A skills listener failed", exc_info=True)


_held_delete_listeners: list[Callable[[str, str, str, str], None]] = []


def add_held_delete_listener(
    callback: Callable[[str, str, str, str], None],
) -> Callable[[], None]:
    """Call *callback* with ``(agent_id, save_id, person, answer)`` once a held skill
    deletion is answered or reconciled, so copies of its confirmation elsewhere settle too."""
    with _listeners_lock:
        _held_delete_listeners.append(callback)

    def remove() -> None:
        with _listeners_lock:
            if callback in _held_delete_listeners:
                _held_delete_listeners.remove(callback)

    return remove


def _held_delete_resolved(agent_id: str, save_id: str, person: object, answer: str) -> None:
    if not isinstance(person, str):
        return
    with _listeners_lock:
        listeners = tuple(_held_delete_listeners)
    for callback in listeners:
        try:
            callback(agent_id, save_id, person, answer)
        except Exception:  # The answer is saved; readers reconcile a stale copy on read.
            _logger.warning("A held skill deletion listener failed", exc_info=True)


class ProjectRef(Protocol):
    id: str
    user_id: str | None


class SkillHomeLookup(Protocol):
    """The project reads :func:`skills_home` needs.

    ``linked_task`` is the ``(board_id, ticket_id)`` a project was scaled up from, and
    ``task_project_id`` the project that task names back.
    """

    def project(self, project_id: str) -> ProjectRef | None: ...
    def is_agent(self, project: ProjectRef) -> bool: ...
    def linked_task(self, project: ProjectRef) -> tuple[str, str] | None: ...
    def task_project_id(self, board_id: str, ticket_id: str) -> str | None: ...


def skills_home(lookup: SkillHomeLookup, project: ProjectRef | None) -> ProjectRef | None:
    """The agent whose skills *project*'s sessions use, or ``None``.

    A project scaled up from an agent's task uses the agent's only when the task names it
    back and both have one owner, so no one else's project can claim them.
    """
    if project is None or lookup.is_agent(project):
        return project
    link = lookup.linked_task(project)
    board = lookup.project(link[0]) if link is not None else None
    if board is None or board.user_id != project.user_id or not lookup.is_agent(board):
        return None
    return board if lookup.task_project_id(*link) == project.id else None  # type: ignore[misc]


NOT_AN_EDITOR_SKILL = "Only an Editor of this agent can save a skill for everyone"
#: What a person who may not replace a shared skill is told.
NOT_YOURS_SKILL = (
    "Only a Manager, or the person who last changed this skill, can replace or delete it. "
    "A new skill needs a new name."
)


def may_replace(current: AgentSkill | None, level: int | None, person: str | None) -> bool:
    """Whether *person* may replace *current*: a Manager any, others only their own."""
    if current is None or (level or 0) >= LEVEL_MANAGE:
        return True
    return person is not None and current.updated_by == person


def refuse_reserved(name: str, reserved: Collection[str]) -> None:
    """Refuse a write to a built-in skill's name; callers that serve them check first."""
    if name in reserved:
        message = f"{name!r} is one of Omnigent's built-in skills, which can't be changed"
        raise OmnigentError(message, code=ErrorCode.FORBIDDEN)


def read_skills(docs: DocStore, agent_id: str) -> list[AgentSkill]:
    """Every skill on the agent, latest folders, sorted by name. No access check."""
    found: list[AgentSkill] = []
    after: str | None = None
    while len(found) < SKILLS_MAX:
        page = docs.list_docs(agent_id, SKILL_KIND, after=after, limit=_PAGE)
        for doc in page.items:
            skill = _skill(doc.payload, doc.updated_at)
            if skill is None:
                _logger.warning("Skipping a damaged skill document %s on %s", doc.key, agent_id)
                continue
            found.append(skill)
        if page.next_cursor is None:
            break
        after = page.next_cursor
    return sorted(found, key=lambda skill: skill.name)


def read_skill(docs: DocStore, agent_id: str, name: str) -> AgentSkill | None:
    name = skill_name(name)
    doc = docs.get_doc(agent_id, SKILL_KIND, _key(name))
    if doc is None or doc.payload.get("name") != name:
        return None
    skill = _skill(doc.payload, doc.updated_at)
    if skill is None:
        _logger.warning("Skipping a damaged skill document %s on %s", doc.key, agent_id)
    return skill


#: What a write is told while the Factory gate is closed for the agent.
FACTORY_OFF_SKILL = "Factory is off for this agent, so the skill wasn't saved"


def write_skill(
    docs: DocStore, agent_id: str, change: SkillChange, *, by: str | None
) -> tuple[AgentSkill, bool]:
    """Apply *change*, creating the skill if new; ``(skill, created)``. No access check."""
    key = _key(change.name)
    try:
        # A new skill is inserted; an existing one, or one created meanwhile, is edited
        # under the store's lock so concurrent edits to other fields are kept.
        new = docs.get_doc(agent_id, SKILL_KIND, key) is None
        created = new and docs.put_doc(
            agent_id, SKILL_KIND, key, change.applied(None, by=by), insert_only=True
        )
        if not created and not docs.update_doc(
            agent_id, SKILL_KIND, key, functools.partial(change.applied, by=by)
        ):
            # With the gate closed reads are empty and writes are dropped, so a new skill
            # that can be neither inserted nor updated is still absent.
            if new and docs.get_doc(agent_id, SKILL_KIND, key) is None:
                raise OmnigentError(FACTORY_OFF_SKILL, code=ErrorCode.STORAGE_UNAVAILABLE)
            raise OmnigentError("The skill is changing; try again", code=ErrorCode.CONFLICT)
    except ValueError as error:
        raise _invalid(f"Couldn't save the skill: {error}") from error
    saved = read_skill(docs, agent_id, change.name)
    if saved is None:
        raise OmnigentError("The skill was deleted meanwhile", code=ErrorCode.CONFLICT)
    _changed(agent_id)
    return saved, created


def delete_skill(docs: DocStore, agent_id: str, name: str) -> bool:
    """Delete a skill; whether it existed. No access check."""
    name = skill_name(name)
    deleted = docs.delete_doc(agent_id, SKILL_KIND, _key(name))
    if deleted:
        _changed(agent_id)
    return deleted


def _normalized_name(text: str) -> str:
    return "-".join(word for word in re.split(r"[^a-z0-9]+", text.casefold()) if word)


def find_matching_skill(skills: Sequence[AgentSkill], name: str) -> AgentSkill | None:
    """The skill named exactly *name*, after case and separators are normalized.

    Never a different skill whose name shares words: ``deploy-checklist`` is not
    ``deploy-rollback``. A refinement of another skill names it explicitly.
    """
    wanted = _normalized_name(name)
    if not wanted:
        return None
    return next((skill for skill in skills if _normalized_name(skill.name) == wanted), None)


def refinement_target(
    docs: DocStore, agent_id: str, change: SkillChange, existing_skill_name: str | None = None
) -> tuple[SkillChange, bool]:
    """*change* aimed at the skill it refines, and whether that skill exists.

    :param existing_skill_name: The skill the model picked from the index to refine; it
        must exist. Without it, only a skill of exactly the change's name is refined.
    """
    skills = read_skills(docs, agent_id)
    if existing_skill_name is not None:
        match = find_matching_skill(skills, skill_name(existing_skill_name))
        if match is None:
            message = f"No skill named {existing_skill_name!r} to refine"
            raise OmnigentError(message, code=ErrorCode.NOT_FOUND)
    else:
        match = find_matching_skill(skills, change.name)
    return (change.renamed(match.name), True) if match is not None else (change, False)


def update_skill_in_place(
    docs: DocStore,
    agent_id: str,
    change: SkillChange,
    *,
    by: str | None,
    existing_skill_name: str | None = None,
) -> tuple[AgentSkill, bool]:
    """Write *change* to the skill it refines (see :func:`refinement_target`), or create it."""
    target, _exists = refinement_target(docs, agent_id, change, existing_skill_name)
    return write_skill(docs, agent_id, target, by=by)


# ── A person's OK for a shared write ───────────────────────────────────────

CARD_TYPE = "omni_skill_save"
CHOICES = ("everyone", "discard", "undo")
_ANSWERS = ("saved", "deleted", "discarded", "undone")


@dataclass(frozen=True)
class PendingSave:
    """A skill write (or *delete*) held for an OK, or saved immediately with Undo.

    :param from_task: A worker on the person's task asked, so their rights gate it.
    :param proactive: The agent saved or offered it unasked, after a procedure worked.
    :param applied: ``True`` when the write was saved immediately and can be undone.
    :param previous: Prior skill document payload before an immediate save, or ``None`` if new.
    :param answered: ``"saved"``, ``"deleted"``, ``"discarded"`` or ``"undone"``;
        ``None`` while waiting.
    """

    id: str
    person: str
    session_id: str
    change: SkillChange
    created_at: int
    delete: bool = False
    from_task: bool = False
    proactive: bool = False
    answered: str | None = None
    applied: bool = False
    previous: dict[str, Any] | None = None


def save_skill_with_undo(
    docs: DocStore,
    agent_id: str,
    change: SkillChange,
    *,
    person: str,
    session_id: str,
    proactive: bool = False,
) -> tuple[PendingSave, AgentSkill, bool]:
    """Save and activate *change* immediately, recording a snapshot so *person* can Undo it."""
    previous_doc = docs.get_doc(agent_id, SKILL_KIND, _key(change.name))
    previous = dict(previous_doc.payload) if previous_doc is not None else None
    skill, created = write_skill(docs, agent_id, change, by=person)
    save_id = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "v": _VERSION,
        "person": person,
        "session_id": session_id,
        "change": change.as_arguments(),
        "delete": False,
        "from_task": False,
        "proactive": proactive,
        "applied": True,
        "previous": previous,
        "answered": "saved",
    }
    try:
        docs.put_doc(agent_id, SAVE_KIND, save_id, payload)
    except ValueError as error:
        raise _invalid(f"Couldn't record skill undo state: {error}") from error
    record = PendingSave(
        save_id,
        person,
        session_id,
        change,
        int(docs.now()),
        delete=False,
        from_task=False,
        proactive=proactive,
        answered="saved",
        applied=True,
        previous=previous,
    )
    return record, skill, created


def ask_person(
    docs: DocStore,
    agent_id: str,
    change: SkillChange,
    *,
    person: str,
    session_id: str,
    delete: bool = False,
    from_task: bool = False,
    proactive: bool = False,
) -> PendingSave:
    """Hold *change*, or the deletion, until *person* OKs it; checked now, applied then."""
    current = docs.get_doc(agent_id, SKILL_KIND, _key(change.name))
    if delete and current is None:
        raise OmnigentError(f"No skill named {change.name!r}", code=ErrorCode.NOT_FOUND)
    if not delete:
        change.applied(current.payload if current is not None else None, by=person)
    save_id = uuid.uuid4().hex
    payload: dict[str, Any] = {"v": _VERSION, "person": person, "session_id": session_id}
    payload |= {"change": change.as_arguments(), "delete": delete, "from_task": from_task}
    payload["proactive"] = proactive
    _require_fits(payload)
    try:
        docs.put_doc(agent_id, SAVE_KIND, save_id, payload)
    except ValueError as error:
        raise _invalid(f"Couldn't hold the skill for an OK: {error}") from error
    return PendingSave(
        save_id, person, session_id, change, int(docs.now()), delete, from_task, proactive
    )


def save_card(
    agent_id: str, save_id: str, *, name: str | None = None, applied: bool = False
) -> dict[str, Any]:
    """The structured card a chat renders from the tool result."""
    card: dict[str, Any] = {"type": CARD_TYPE, "agent": agent_id, "save": save_id}
    if applied:
        card["applied"] = True
        if name:
            card["name"] = name
    return card


def read_save(docs: DocStore, agent_id: str, save_id: str) -> PendingSave | None:
    if not HEX_ID_PATTERN.fullmatch(save_id or ""):
        return None
    doc = docs.get_doc(agent_id, SAVE_KIND, save_id)
    if doc is None:
        return None
    return _pending_save(
        doc,
        lambda name: read_skill(docs, agent_id, name) is not None,
    )


#: Most documents one cross-agent read asks for, within the store's page limit.
_ACROSS_READ = 100


def read_saves_across_agents(
    docs: DocStore, saves: Collection[tuple[str, str]]
) -> dict[tuple[str, str], PendingSave]:
    """The held saves among the ``(agent_id, save_id)`` pairs, however many agents they span.

    The saves take one read per hundred pairs, and the skills of still-open deletions take
    one more. Missing and damaged saves are left out.
    """
    wanted = list(
        dict.fromkeys(
            (agent_id, save_id)
            for agent_id, save_id in saves
            if HEX_ID_PATTERN.fullmatch(save_id or "")
        )
    )
    found = _read_across(docs, SAVE_KIND, wanted)
    needed: list[tuple[str, str]] = []

    def record_need(agent_id: str) -> Callable[[str], bool]:
        def record(name: str) -> bool:
            needed.append((agent_id, skill_name(name)))
            return True

        return record

    for (agent_id, _save_id), doc in found.items():
        _pending_save(doc, record_need(agent_id))
    names = {(agent_id, _key(name)): name for agent_id, name in dict.fromkeys(needed)}
    present = {
        ref
        for ref, doc in _read_across(docs, SKILL_KIND, list(names)).items()
        if doc.payload.get("name") == names[ref] and _skill(doc.payload, doc.updated_at)
    }

    def skill_exists_for(agent_id: str) -> Callable[[str], bool]:
        return lambda name: (agent_id, _key(skill_name(name))) in present

    pending = {ref: _pending_save(doc, skill_exists_for(ref[0])) for ref, doc in found.items()}
    return {ref: save for ref, save in pending.items() if save is not None}


def _read_across(
    docs: DocStore, kind: str, refs: Sequence[tuple[str, str]]
) -> dict[tuple[str, str], StoredDoc]:
    found: dict[tuple[str, str], StoredDoc] = {}
    for start in range(0, len(refs), _ACROSS_READ):
        found.update(docs.get_docs_across_projects(kind, refs[start : start + _ACROSS_READ]))
    return found


def _pending_save(doc: StoredDoc, skill_exists: Callable[[str], bool]) -> PendingSave | None:
    payload = doc.payload
    flags = {
        flag: bool(payload.get(flag)) for flag in ("delete", "from_task", "proactive", "applied")
    }
    answered = payload.get("answered")
    raw_previous = payload.get("previous")
    previous = dict(raw_previous) if isinstance(raw_previous, dict) else None
    try:
        change = SkillChange.parse(payload["change"])
        person, session_id = payload["person"], payload["session_id"]
    except (KeyError, TypeError, OmnigentError):
        return None
    resolved_answer = answered if answered in _ANSWERS else None
    if flags["delete"] and resolved_answer is None and not skill_exists(change.name):
        resolved_answer = "undone"
    return PendingSave(
        doc.key,
        person,
        session_id,
        change,
        doc.updated_at,
        **flags,
        answered=resolved_answer,
        previous=previous,
    )


def _reconcile_pending_deletes(
    docs: DocStore,
    agent_id: str,
    name: str,
    *,
    reason: str,
    exclude_save_id: str | None = None,
) -> int:
    """Resolve open held delete requests for *name* after that skill revision is undone/deleted."""
    wanted = _normalized_name(name)
    if not wanted:
        return 0
    reconciled = 0
    after: str | None = None
    while True:
        page = docs.list_docs(agent_id, SAVE_KIND, after=after, limit=_PAGE)
        for doc in page.items:
            if doc.key == exclude_save_id:
                continue
            payload = doc.payload
            if not payload.get("delete") or payload.get("answered") is not None:
                continue
            change_payload = payload.get("change")
            raw_name = change_payload.get("name") if isinstance(change_payload, dict) else None
            if not isinstance(raw_name, str) or _normalized_name(raw_name) != wanted:
                continue
            resolved = {
                "v": _VERSION,
                "person": payload.get("person"),
                "session_id": payload.get("session_id"),
                "change": {"name": raw_name},
                "delete": True,
                "answered": reason,
            }
            if docs.update_doc(
                agent_id,
                SAVE_KIND,
                doc.key,
                lambda _payload, _resolved=resolved: _resolved,
                matches=lambda current: current.get("answered") is None,
                take_quota=False,
            ):
                reconciled += 1
                _held_delete_resolved(agent_id, doc.key, payload.get("person"), reason)
        if page.next_cursor is None:
            break
        after = page.next_cursor
    return reconciled


def decide_save(
    docs: DocStore,
    agent_id: str,
    save_id: str,
    *,
    person: str | None,
    choice: str,
    level: int | None,
) -> tuple[str, AgentSkill | None]:
    """*person*'s answer: ``"everyone"`` applies a held change, ``"discard"`` drops it,
    ``"undo"`` reverses an immediately saved skill.

    Saving, deleting or undoing needs an Editor who :func:`may_replace` the skill as it is now.
    """
    if choice not in CHOICES:
        raise _invalid(f"choice is one of {', '.join(CHOICES)}")
    pending = read_save(docs, agent_id, save_id)
    if pending is None or pending.person != person:
        raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
    if choice == "undo":
        if not pending.applied:
            raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
        if pending.answered == "undone":
            return "undone", None
        if pending.answered != "saved":
            raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
        if (level or 0) < LEVEL_EDIT:
            raise OmnigentError(NOT_AN_EDITOR_SKILL, code=ErrorCode.FORBIDDEN)
        current = read_skill(docs, agent_id, pending.change.name)
        if not may_replace(current, level, person):
            raise OmnigentError(NOT_YOURS_SKILL, code=ErrorCode.FORBIDDEN)
        if pending.previous is None:
            delete_skill(docs, agent_id, pending.change.name)
        else:
            docs.put_doc(agent_id, SKILL_KIND, _key(pending.change.name), pending.previous)
            _changed(agent_id)
        undone_payload: dict[str, Any] = {
            "v": _VERSION,
            "person": pending.person,
            "session_id": pending.session_id,
            "change": {"name": pending.change.name},
            "delete": False,
            "applied": True,
            "answered": "undone",
        }
        docs.update_doc(
            agent_id,
            SAVE_KIND,
            save_id,
            lambda _payload: undone_payload,
            matches=lambda payload: payload.get("answered") in ("saved", "undone"),
            take_quota=False,
        )
        _reconcile_pending_deletes(docs, agent_id, pending.change.name, reason="undone")
        return "undone", None
    if pending.answered is not None:
        raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
    skill: AgentSkill | None = None
    status = "discarded"
    if choice == "everyone":
        if (level or 0) < LEVEL_EDIT:
            raise OmnigentError(NOT_AN_EDITOR_SKILL, code=ErrorCode.FORBIDDEN)
        # Read now, not when asked: the skill may have changed hands since.
        current = read_skill(docs, agent_id, pending.change.name)
        if not may_replace(current, level, person):
            raise OmnigentError(NOT_YOURS_SKILL, code=ErrorCode.FORBIDDEN)
        if pending.delete:
            delete_skill(docs, agent_id, pending.change.name)
            _reconcile_pending_deletes(
                docs, agent_id, pending.change.name, reason="deleted", exclude_save_id=save_id
            )
            status = "deleted"
        else:
            skill, _created = write_skill(docs, agent_id, pending.change, by=person)
            status = "saved"
    answered = {"v": _VERSION, "person": pending.person, "session_id": pending.session_id}
    answered |= {"change": {"name": pending.change.name}, "delete": pending.delete}
    answered["answered"] = status
    allowed = (None, "discarded") if choice == "everyone" else (None,)
    marked = docs.update_doc(
        agent_id,
        SAVE_KIND,
        save_id,
        lambda _payload: answered,
        # A save applied the change, so it wins over a discard that raced it.
        matches=lambda payload: payload.get("answered") in allowed,
        take_quota=False,
    )
    if not marked and choice == "discard":
        raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
    if pending.delete and marked:
        _held_delete_resolved(agent_id, save_id, pending.person, status)
    return status, skill


# ── Startup text ───────────────────────────────────────────────────────────

#: Most bytes of skill lines in the startup text; it counts against the startup budget.
SKILL_INDEX_MAX_BYTES = 1_500
INDEX_DESCRIPTION_MAX_CHARS = 120

#: The index's two-line header: where skills rank, and their one trigger.
SKILLS_HEADER = (
    "## Skills (shared procedures, below the mandate)\n"
    "Read a matching skill with `sys_skill_read`; save or update skills only with "
    "`sys_skill_write` (never write local SKILL.md files on disk). In chat, "
    "`sys_skill_write` saves and activates immediately with one-click Undo (it is NOT a "
    "proposal) — never call it when the person explicitly forbids saving or sharing "
    "skills. Otherwise, before finishing each distinct repeatable "
    "multi-step procedure (comparison, check, analysis, report, audit — direct or "
    "delivered from a task) with no matching skill, call `sys_skill_write` "
    "(`proactive: true`) for that specific procedure — even if another skill was saved "
    "earlier or undone, a neighboring skill never covers a distinct new procedure."
)


def _more_line(count: int) -> str:
    return f"- …and {count} more: call `sys_skill_list`."


def skills_index(skills: Sequence[AgentSkill]) -> str:
    """One line per skill, within :data:`SKILL_INDEX_MAX_BYTES`."""
    if not skills:
        return "No skills yet."
    lines: list[str] = []
    for position, skill in enumerate(skills):
        description = skill.description
        if len(description) > INDEX_DESCRIPTION_MAX_CHARS:
            description = description[: INDEX_DESCRIPTION_MAX_CHARS - 1].rstrip() + "…"
        left = len(skills) - position - 1
        candidate = [
            *lines,
            f"- `{skill.name}`: {description}",
            *([_more_line(left)] * bool(left)),
        ]
        if len("\n".join(candidate).encode("utf-8")) > SKILL_INDEX_MAX_BYTES:
            return "\n".join([*lines, _more_line(left + 1)])
        lines = candidate[: len(lines) + 1]
    return "\n".join(lines)
