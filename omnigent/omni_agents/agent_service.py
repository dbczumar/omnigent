"""Persistent Omni Agent lifecycle service backed by ``ProjectStore``.

Each Omni Agent is stored as an owner-private project whose ``config`` carries
a typed ``omni_agent`` block. The agent's ``id`` equals its backing project's
``id``, so sessions, tasks, goals, skills, and shares attach directly without
introducing a parallel entity table or ticket-label hacks.
"""

from __future__ import annotations

import hashlib
import threading
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.db.utils import now_epoch
from omnigent.entities import Project
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.stores.project_store import ProjectStore, apply_project_order

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime

__all__ = [
    "AGENT_ICONS",
    "DESCRIPTION_MAX_CHARS",
    "INSTRUCTIONS_MAX_CHARS",
    "MONTHLY_LIMIT_MAX_MICROS",
    "NAME_MAX_CHARS",
    "NEW_AGENT_NAME",
    "OMNI_AGENT_CONFIG_KEY",
    "OMNI_BUILTIN",
    "OMNI_DESCRIPTION",
    "OMNI_ICON",
    "OMNI_INSTRUCTIONS",
    "OMNI_NAME",
    "TASK_CHAT_LABEL_KEY",
    "THREAD_LABEL_KEY",
    "OmniAgentRecord",
    "OmniAgentService",
    "agent_icon",
    "is_omni_agent_project",
    "pick_icon",
]

OMNI_AGENT_CONFIG_KEY = "omni_agent"
OMNI_AGENT_VERSION = 2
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

THREAD_LABEL_KEY = "omni_agent_thread"
TASK_CHAT_LABEL_KEY = "omni_agent_task_chat"
NEW_AGENT_NAME = "New agent"
NAME_MAX_CHARS = 120
DESCRIPTION_MAX_CHARS = 500
INSTRUCTIONS_MAX_CHARS = 16_000
MONTHLY_LIMIT_MAX_MICROS = 1_000_000 * 1_000_000
OMNI_ICON = "starfish"

AGENT_ICONS: tuple[str, ...] = (
    "pip", "blob", "squircle", "mochi", "gemma", "dewey", "bean", "nimbus", "clover",
    "hugo", "orbit", "tilda", "brio", "felix", "koda", "milo", "margo", "penny", "ziggy",
    "sol", "bibi", "echo", "faye", "puff", "quill", "sundae", "juno", "fizz", "amie",
    "pogo", "peep", "inky", "nibbles", "hattie", "cora", "bubbles", "rivet", "ducky",
    "rory", "tango", "pomme", "boo", "misty", "stella", "wisp", "roary", "gooey", "ollie",
    "axel", "vixie", "ruby",
)  # fmt: skip

# Fixed namespace so concurrent first reads for the same user converge on one Omni id.
_OMNI_PROJECT_NAMESPACE = uuid.UUID("6f6d6e69-6167-4e74-8000-000000000001")
_NEW_AGENT_NAME_ATTEMPTS = 20
_create_lock = threading.Lock()


def is_omni_agent_project(project: Project) -> bool:
    """Return True when *project* backs an Omni Agent."""
    return isinstance(project.config.get(OMNI_AGENT_CONFIG_KEY), dict)


def pick_icon(agent_id: str, taken: Collection[str] = ()) -> str:
    """Pick a deterministic pixel avatar for *agent_id*, preferring unused ones."""
    start = int.from_bytes(hashlib.sha256(agent_id.encode()).digest()[:8], "big")
    ordered = [AGENT_ICONS[(start + n) % len(AGENT_ICONS)] for n in range(len(AGENT_ICONS))]
    return next((icon for icon in ordered if icon not in taken), ordered[0])


def agent_icon(agent_id: str, builtin: object, stored: object) -> str:
    """Return the avatar name for an agent; built-in Omni always uses ``starfish``."""
    if builtin == OMNI_BUILTIN:
        return OMNI_ICON
    return stored if isinstance(stored, str) and stored in AGENT_ICONS else pick_icon(agent_id)


def _validate_icon(icon: str | None) -> None:
    if icon is not None and icon not in AGENT_ICONS:
        raise OmnigentError(f"Unknown icon {icon!r}", code=ErrorCode.INVALID_INPUT)


def _omni_project_id(user_id: str | None) -> str:
    return uuid.uuid5(_OMNI_PROJECT_NAMESPACE, user_id or "single-user").hex


@dataclass(frozen=True)
class OmniAgentRecord:
    """Typed view of an Omni Agent serialized to ``/v1/omni-agents`` clients."""

    project: Project
    access: str = "owner"
    shared: bool = False
    managers: tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return self.project.id

    @property
    def block(self) -> dict[str, Any]:
        raw = self.project.config.get(OMNI_AGENT_CONFIG_KEY)
        return raw if isinstance(raw, dict) else {}

    @property
    def builtin(self) -> str | None:
        raw = self.block.get("builtin")
        return raw if isinstance(raw, str) and raw else None

    @property
    def deleted_at(self) -> int | None:
        raw = self.block.get("deleted_at")
        return int(raw) if isinstance(raw, (int, float)) else None

    @property
    def warm(self) -> bool:
        return self.block.get("warm_at") is not None

    def to_dict(self) -> dict[str, Any]:
        block = self.block
        builtin = self.builtin
        owner = self.project.user_id
        identity = block.get("identity")
        if not isinstance(identity, str) or not identity:
            identity = owner
        monthly = block.get("monthly_limit_micros")
        monthly_limit = int(monthly) if isinstance(monthly, int) else None
        transfer = block.get("transfer")
        transfers = block.get("transfers")
        return {
            "object": "omni_agent",
            "id": self.project.id,
            "project_id": self.project.id,
            "name": self.project.name,
            "description": str(block.get("description") or ""),
            "instructions": str(block.get("instructions") or ""),
            "builtin": builtin,
            "owner": owner,
            "managers": list(self.managers),
            "identity": identity,
            "access": self.access,
            "shared": self.shared,
            "icon": agent_icon(self.project.id, builtin, block.get("icon")),
            "worker_harness": block.get("worker_harness")
            if isinstance(block.get("worker_harness"), str)
            else None,
            "model": block.get("model") if isinstance(block.get("model"), str) else None,
            "effort": block.get("effort") if isinstance(block.get("effort"), str) else None,
            "host_id": block.get("host_id") if isinstance(block.get("host_id"), str) else None,
            "host_type": block.get("host_type")
            if isinstance(block.get("host_type"), str)
            else None,
            "created_by": block.get("created_by")
            if isinstance(block.get("created_by"), str)
            else None,
            "promoted": bool(block.get("promoted", False)),
            "parent_id": block.get("parent_id")
            if isinstance(block.get("parent_id"), str)
            else None,
            "is_new": bool(block.get("is_new", False)),
            "unnamed": bool(block.get("unnamed", False)),
            "warm": self.warm,
            "monthly_limit_micros": monthly_limit,
            "deleted_at": self.deleted_at,
            "transfer": transfer if isinstance(transfer, dict) else None,
            "transfers": transfers if isinstance(transfers, list) else [],
            "created_at": int(self.project.created_at),
            "updated_at": int(
                self.project.updated_at
                if self.project.updated_at is not None
                else self.project.created_at
            ),
        }


class OmniAgentService:
    """Owner-scoped CRUD and lifecycle transitions for persistent Omni Agents."""

    def __init__(
        self,
        project_store: ProjectStore,
        *,
        factory: FactoryRuntime | None = None,
    ) -> None:
        self._projects = project_store
        self._factory = factory

    def _owned_agent_projects(self, user_id: str | None) -> list[Project]:
        return [p for p in self._projects.list(user_id=user_id) if is_omni_agent_project(p)]

    def _taken_icons(self, user_id: str | None) -> set[str]:
        icons: set[str] = set()
        for project in self._owned_agent_projects(user_id):
            block = project.config.get(OMNI_AGENT_CONFIG_KEY)
            if isinstance(block, dict) and isinstance(block.get("icon"), str):
                icons.add(block["icon"])
        return icons

    def ensure_omni(self, user_id: str | None) -> OmniAgentRecord:
        """Return the caller's built-in Omni agent, creating it on first visit."""
        omni_id = _omni_project_id(user_id)
        existing = self._projects.get(omni_id, user_id=user_id)
        if existing is not None and is_omni_agent_project(existing):
            return OmniAgentRecord(existing)

        default_block = {
            "version": OMNI_AGENT_VERSION,
            "builtin": OMNI_BUILTIN,
            "description": OMNI_DESCRIPTION,
            "instructions": OMNI_INSTRUCTIONS,
            "icon": OMNI_ICON,
            "identity": user_id,
        }
        config = {OMNI_AGENT_CONFIG_KEY: default_block}
        with _create_lock:
            existing = self._projects.get(omni_id, user_id=user_id)
            if existing is not None:
                if is_omni_agent_project(existing):
                    return OmniAgentRecord(existing)
                restored_config = dict(existing.config)
                restored_config[OMNI_AGENT_CONFIG_KEY] = default_block
                updated = self._projects.update(omni_id, user_id=user_id, config=restored_config)
                if updated is not None:
                    return OmniAgentRecord(updated)
            for candidate in (OMNI_NAME, OMNI_FALLBACK_NAME, f"{OMNI_NAME} ({omni_id[:6]})"):
                try:
                    created = self._projects.create(
                        omni_id, candidate, user_id=user_id, config=config
                    )
                    return OmniAgentRecord(created)
                except OmnigentError as exc:
                    if exc.code != ErrorCode.ALREADY_EXISTS:
                        raise
                    refetched = self._projects.get(omni_id, user_id=user_id)
                    if refetched is not None and is_omni_agent_project(refetched):
                        return OmniAgentRecord(refetched)
        raise OmnigentError(
            "Could not initialize built-in Omni agent", code=ErrorCode.INTERNAL_ERROR
        )

    def list_agents(self, user_id: str | None) -> list[OmniAgentRecord]:
        """List active agents: Omni first, then caller's own in saved order."""
        omni = self.ensure_omni(user_id)
        owned_projects = self._owned_agent_projects(user_id)
        active_custom: list[Project] = []
        for project in owned_projects:
            if project.id == omni.id:
                continue
            record = OmniAgentRecord(project)
            if record.deleted_at is not None or record.warm:
                continue
            active_custom.append(project)

        raw_order = omni.block.get("agent_order")
        order = (
            [entry for entry in raw_order if isinstance(entry, str)]
            if isinstance(raw_order, list)
            else None
        )
        ordered_custom = apply_project_order(
            active_custom,
            order,
            project_id=lambda p: p.id,
            project_name=lambda p: p.name,
        )
        return [omni, *(OmniAgentRecord(project) for project in ordered_custom)]

    def list_deleted(self, user_id: str | None) -> list[OmniAgentRecord]:
        """List the caller's soft-deleted agents, newest deleted first."""
        deleted = [
            OmniAgentRecord(project)
            for project in self._owned_agent_projects(user_id)
            if OmniAgentRecord(project).deleted_at is not None
        ]
        deleted.sort(key=lambda rec: rec.deleted_at or 0, reverse=True)
        return deleted

    def get_agent(
        self, agent_id: str, user_id: str | None, *, include_deleted: bool = False
    ) -> OmniAgentRecord | None:
        """Fetch an agent visible to *user_id*, or ``None`` if absent/unauthorized."""
        project = self._projects.get(agent_id, user_id=user_id)
        if project is not None and is_omni_agent_project(project):
            record = OmniAgentRecord(project)
            if record.deleted_at is not None and not include_deleted:
                return None
            return record
        return None

    def _allocate_name(self, base_name: str, user_id: str | None) -> str:
        existing_names = {p.name for p in self._projects.list(user_id=user_id)}
        if base_name not in existing_names:
            return base_name
        for index in range(2, _NEW_AGENT_NAME_ATTEMPTS + 2):
            candidate = f"{base_name} {index}"
            if candidate not in existing_names:
                return candidate
        return f"{base_name} {uuid.uuid4().hex[:6]}"

    def create_agent(
        self,
        user_id: str | None,
        *,
        name: str | None = None,
        chosen_name: str | None = None,
        description: str | None = None,
        instructions: str | None = None,
        icon: str | None = None,
        warm: bool = False,
        worker_harness: str | None = None,
        chat_agent_id: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        created_by: str | None = None,
    ) -> OmniAgentRecord:
        """Create a new persistent Omni Agent backed by a project row."""
        _validate_icon(icon)
        agent_id = uuid.uuid4().hex
        taken = self._taken_icons(user_id)
        resolved_icon = icon if icon is not None else pick_icon(agent_id, taken)

        explicit_name = name.strip() if isinstance(name, str) and name.strip() else None
        chosen = (
            chosen_name.strip() if isinstance(chosen_name, str) and chosen_name.strip() else None
        )
        unnamed = explicit_name is None and chosen is None
        desired_name = explicit_name or chosen or NEW_AGENT_NAME

        block: dict[str, Any] = {
            "version": OMNI_AGENT_VERSION,
            "description": (description or "").strip(),
            "instructions": (instructions or "").strip(),
            "icon": resolved_icon,
            "identity": user_id,
            "unnamed": unnamed,
        }
        if chosen is not None:
            block["name_chosen"] = True
        if icon is not None:
            block["icon_chosen"] = True
        if warm:
            block["warm_at"] = now_epoch()
        if worker_harness is not None:
            block["worker_harness"] = worker_harness
        if chat_agent_id is not None:
            block["chat_agent_id"] = chat_agent_id
        if model is not None:
            block["model"] = model
        if effort is not None:
            block["effort"] = effort
        if created_by is not None:
            block["created_by"] = created_by
            block["parent_id"] = created_by
            block["is_new"] = True

        config = {OMNI_AGENT_CONFIG_KEY: block}
        with _create_lock:
            final_name = (
                desired_name
                if explicit_name is not None
                else self._allocate_name(desired_name, user_id)
            )
            project = self._projects.create(agent_id, final_name, user_id=user_id, config=config)
        return OmniAgentRecord(project)

    def _mutate_block(
        self,
        agent_id: str,
        user_id: str | None,
        *,
        name: str | None = None,
        patch_block: dict[str, Any] | None = None,
        drop_keys: Collection[str] = (),
        include_deleted: bool = False,
    ) -> OmniAgentRecord:
        record = self.get_agent(agent_id, user_id, include_deleted=include_deleted)
        if record is None:
            raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
        config = dict(record.project.config)
        block = dict(record.block)
        if patch_block:
            block.update(patch_block)
        for key in drop_keys:
            block.pop(key, None)
        config[OMNI_AGENT_CONFIG_KEY] = block
        updated = self._projects.update(agent_id, user_id=user_id, name=name, config=config)
        if updated is None:
            raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
        return OmniAgentRecord(updated)

    def update_agent(
        self,
        agent_id: str,
        user_id: str | None,
        *,
        fields: dict[str, Any],
    ) -> OmniAgentRecord:
        """Apply partial updates to an agent's name, instructions, icon, or limits."""
        record = self.get_agent(agent_id, user_id)
        if record is None:
            raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
        if "icon" in fields:
            _validate_icon(fields["icon"])
        if (
            record.builtin == OMNI_BUILTIN
            and "name" in fields
            and fields["name"] != record.project.name
        ):
            raise OmnigentError("Omni cannot be renamed", code=ErrorCode.INVALID_INPUT)

        new_name: str | None = None
        patch_block: dict[str, Any] = {}
        drop_keys: list[str] = []

        if "name" in fields and fields["name"] is not None:
            trimmed = str(fields["name"]).strip()
            if not trimmed:
                raise OmnigentError("Agent name cannot be empty", code=ErrorCode.INVALID_INPUT)
            new_name = trimmed
            patch_block["unnamed"] = False
        for key in ("description", "instructions"):
            if key in fields and fields[key] is not None:
                patch_block[key] = str(fields[key])
        if "icon" in fields and fields["icon"] is not None:
            patch_block["icon"] = fields["icon"]
        for nullable_key in ("monthly_limit_micros", "model", "effort"):
            if nullable_key in fields:
                if fields[nullable_key] is None:
                    drop_keys.append(nullable_key)
                else:
                    patch_block[nullable_key] = fields[nullable_key]

        return self._mutate_block(
            agent_id,
            user_id,
            name=new_name,
            patch_block=patch_block,
            drop_keys=drop_keys,
        )

    def claim_warm(self, agent_id: str, user_id: str | None) -> OmniAgentRecord:
        """Promote a warm-started composer agent to a listed active agent."""
        return self._mutate_block(agent_id, user_id, drop_keys=("warm_at",))

    def discard_warm(self, agent_id: str, user_id: str | None) -> bool:
        """Delete an unused warm-started agent; no-op once already claimed."""
        record = self.get_agent(agent_id, user_id)
        if record is None or not record.warm:
            return False
        return self._projects.delete(agent_id, user_id=user_id)

    def promote_agent(self, agent_id: str, user_id: str | None) -> OmniAgentRecord:
        """Promote a nested specialist agent to top-level navigation."""
        return self._mutate_block(
            agent_id,
            user_id,
            patch_block={"promoted": True, "is_new": False},
            drop_keys=("parent_id",),
        )

    def delete_agent(self, agent_id: str, user_id: str | None) -> OmniAgentRecord:
        """Soft-archive a custom agent so it can be restored or purged."""
        record = self.get_agent(agent_id, user_id)
        if record is None:
            raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
        if record.builtin == OMNI_BUILTIN:
            raise OmnigentError("Built-in Omni cannot be deleted", code=ErrorCode.INVALID_INPUT)
        return self._mutate_block(
            agent_id,
            user_id,
            patch_block={"deleted_at": now_epoch()},
        )

    def restore_agent(self, agent_id: str, user_id: str | None) -> OmniAgentRecord:
        """Restore a soft-archived agent back to the active list."""
        return self._mutate_block(
            agent_id,
            user_id,
            drop_keys=("deleted_at",),
            include_deleted=True,
        )

    def purge_agent(self, agent_id: str, user_id: str | None) -> None:
        """Permanently delete a custom agent's backing project."""
        record = self.get_agent(agent_id, user_id, include_deleted=True)
        if record is None:
            raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
        if record.builtin == OMNI_BUILTIN:
            raise OmnigentError("Built-in Omni cannot be purged", code=ErrorCode.INVALID_INPUT)
        self._projects.delete(agent_id, user_id=user_id)

    def save_order(self, user_id: str | None, ordered_agent_ids: list[str]) -> None:
        """Persist sidebar order for the caller's custom agents on Omni's config."""
        omni = self.ensure_omni(user_id)
        deduped = list(dict.fromkeys(ordered_agent_ids))
        self._mutate_block(omni.id, user_id, patch_block={"agent_order": deduped})

    def transfer_agent(self, agent_id: str, user_id: str | None, *, to: str) -> OmniAgentRecord:
        """Record a pending ownership transfer offered to *to*."""
        record = self.get_agent(agent_id, user_id)
        if record is None:
            raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
        if record.builtin == OMNI_BUILTIN:
            raise OmnigentError(
                "Built-in Omni cannot be transferred", code=ErrorCode.INVALID_INPUT
            )
        return self._mutate_block(
            agent_id,
            user_id,
            patch_block={"transfer": {"to": to, "by": user_id, "at": now_epoch()}},
        )

    def cancel_transfer(self, agent_id: str, user_id: str | None) -> OmniAgentRecord:
        """Withdraw an unaccepted transfer offer."""
        return self._mutate_block(agent_id, user_id, drop_keys=("transfer",))

    def accept_identity(self, agent_id: str, user_id: str | None) -> OmniAgentRecord:
        """Set the execution identity to the caller and finalize any pending transfer."""
        record = self.get_agent(agent_id, user_id)
        if record is None:
            raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
        transfers = list(record.block.get("transfers") or [])
        pending = record.block.get("transfer")
        if isinstance(pending, dict):
            if pending.get("to") != user_id:
                raise OmnigentError(
                    "Only the transfer recipient can accept this transfer",
                    code=ErrorCode.FORBIDDEN,
                )
            transfers.append(
                {
                    "from": record.project.user_id,
                    "to": user_id,
                    "by": pending.get("by"),
                    "at": pending.get("at"),
                    "identity_set_at": now_epoch(),
                }
            )
        return self._mutate_block(
            agent_id,
            user_id,
            patch_block={"identity": user_id, "transfers": transfers},
            drop_keys=("transfer",),
        )

    def reset_omni(self, user_id: str | None) -> OmniAgentRecord:
        """Restore the caller's built-in Omni agent to default description and instructions."""
        omni = self.ensure_omni(user_id)
        return self._mutate_block(
            omni.id,
            user_id,
            patch_block={
                "description": OMNI_DESCRIPTION,
                "instructions": OMNI_INSTRUCTIONS,
                "icon": OMNI_ICON,
            },
        )
