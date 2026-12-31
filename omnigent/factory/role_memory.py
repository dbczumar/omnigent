"""Carrying a role's memory into the agent it becomes.

Lives in the factory package because it reads the beta memory store, which only
factory code imports.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.identity_store import api_identity_id

if TYPE_CHECKING:
    from omnigent.factory.identity_store import ProjectIdentity
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)


#: The most role-memory entries one conversion copies, read a page at a time.
_ROLE_MEMORY_PAGES = 40


def copy_role_memory(
    factory: FactoryRuntime,
    board_id: str,
    role: ProjectIdentity,
    agent_id: str,
    person: str | None,
) -> tuple[int, int]:
    """Carry role *role*'s memory on *board_id* into agent *agent_id*, by the shared rules.

    The agent does only that role's kind of work, so what the role learned carries over.
    An entry citing a source everyone can see is shared, recorded as from *person*, who
    converted it. An uncited one, or one citing a task on the old board, goes to
    *person*'s own memory for the agent, or is left behind without one. Checkpoints of
    its sessions and tickets stay behind: they describe work on the old board.
    Returns how many entries were shared and how many kept for *person*.
    """
    from omnigent.factory.beta.agent_memory import (
        TASK_SOURCE_KINDS,
        personal_path,
        save_personal,
    )
    from omnigent.factory.beta.memory import MemoryList, ProjectMemory
    from omnigent.factory.beta.store import BetaStoreError

    prefix = f"/identities/{api_identity_id(role.id)}"
    source = ProjectMemory(factory.beta, board_id)
    paths: list[str] = []
    token = None
    try:
        for _ in range(_ROLE_MEMORY_PAGES):
            page = source.list_entries(MemoryList(path_prefix=prefix, page_token=token))
            paths.extend(entry["path"] for entry in page["entries"])
            token = page["next_page_token"]
            if token is None:
                break
    except BetaStoreError:
        # A board without memory has nothing to carry over.
        return 0, 0
    target = ProjectMemory(factory.beta, agent_id)
    shared = kept = 0
    today = datetime.now(UTC).date().isoformat()
    for path in paths:
        rest = path.removeprefix(prefix + "/")
        if rest == "working-state" or rest.startswith("tickets/"):
            continue
        entry = source.read(path)
        if entry is None:
            continue
        cited = entry.get("source") or {}
        kind, ref = cited.get("kind"), cited.get("ref")
        if not kind or not ref or kind in TASK_SOURCE_KINDS:
            if person is None:
                continue
            try:
                save_personal(factory, person, personal_path(agent_id, rest), entry["text"])
            except Exception:
                # Their own memory is off, or the entry doesn't fit there: it stays behind.
                _logger.info("Left role memory %s behind for %s", rest, agent_id, exc_info=True)
                continue
            kept += 1
            continue
        record = {
            "kind": kind,
            "ref": ref,
            "date": cited.get("date") or today,
            "by": role.name,
            "from": person,
        }
        try:
            target.write(f"/project/{rest}", entry["text"], record)
        except BetaStoreError as exc:
            raise OmnigentError(
                f"Couldn't copy the role's memory: {exc}", code=ErrorCode.INVALID_INPUT
            ) from exc
        shared += 1
    return shared, kept
