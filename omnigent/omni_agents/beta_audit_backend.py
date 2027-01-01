"""The auditor's self-edit records kept in the Factory beta document store.

The store is duck-typed (``get_doc``/``put_doc``/``list_docs``/``delete_doc``), so this
module never imports the beta package, which only Factory code may load.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any, Protocol

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.auditor import DocAuditActionStore, audit_doc_kind
from omnigent.omni_agents.learning_wiring import FactoryBetaDocStore
from omnigent.omni_agents.memory import DocPage, StoredDoc

#: Documents one ``list_docs`` read asks for while walking a prefix.
_LIST_PAGE = 200

#: What a dropped write is told: the Factory gate is closed for the agent.
AUDIT_STORE_OFF = "Factory is off for this agent, so the self-edit record wasn't saved"


class BetaDocs(Protocol):
    """The document calls of the Factory beta store this adapter makes."""

    def get_doc(self, project_id: str, kind: str, key: str) -> StoredDoc | None: ...

    def put_doc(self, project_id: str, kind: str, key: str, payload: dict[str, Any]) -> bool: ...

    def list_docs(
        self, project_id: str, kind: str, *, prefix: str = "", after: str | None = None, limit: int
    ) -> DocPage: ...

    def delete_doc(self, project_id: str, kind: str, key: str) -> bool: ...


class FactoryBetaAuditBackend:
    """An :class:`~omnigent.omni_agents.auditor.AuditDocBackend` over the beta store.

    Each key goes to the kind :func:`audit_doc_kind` names: ``action:<id>`` to the
    90-day self-edit history, ``blocked:<fingerprint>`` to the do-not-redo blocks that
    never expire. The agent id is the beta project id.
    """

    def __init__(self, store: BetaDocs) -> None:
        self._store = store

    def get(self, agent_id: str, key: str) -> dict[str, Any] | None:
        doc = self._store.get_doc(agent_id, audit_doc_kind(key), key)
        return dict(doc.payload) if doc is not None else None

    def put(self, agent_id: str, key: str, payload: dict[str, Any]) -> None:
        """Write *payload* under *key*.

        :raises OmnigentError: ``STORAGE_UNAVAILABLE`` when the store dropped the write;
            a silently lost do-not-redo block would let the auditor reapply an undone edit.
        """
        if not self._store.put_doc(agent_id, audit_doc_kind(key), key, payload):
            raise OmnigentError(AUDIT_STORE_OFF, code=ErrorCode.STORAGE_UNAVAILABLE)

    def list(self, agent_id: str, prefix: str, *, limit: int) -> list[dict[str, Any]]:
        """Up to *limit* documents under *prefix*, greatest key (newest) first.

        The store lists in ascending key order, so this walks the prefix and keeps the
        last *limit*; the kind's cap bounds the walk.
        """
        if limit < 1:
            return []
        kind = audit_doc_kind(prefix)
        newest: deque[dict[str, Any]] = deque(maxlen=limit)
        after: str | None = None
        while True:
            page = self._store.list_docs(
                agent_id, kind, prefix=prefix, after=after, limit=_LIST_PAGE
            )
            newest.extend(dict(doc.payload) for doc in page.items)
            if page.next_cursor is None:
                break
            after = page.next_cursor
        return list(reversed(newest))

    #: The same read under the name callers outside the protocol use.
    list_prefix = list

    def delete(self, agent_id: str, key: str) -> bool:
        """Delete the document under *key*; whether it existed."""
        return bool(self._store.delete_doc(agent_id, audit_doc_kind(key), key))


def build_beta_audit_store(
    beta_store: BetaDocs, *, clock: Callable[[], float] = time.time
) -> DocAuditActionStore:
    """The auditor's self-edit store, kept in *beta_store*."""
    return DocAuditActionStore(FactoryBetaAuditBackend(beta_store), clock=clock)


def build_beta_doc_store(
    beta_store: Any, *, clock: Callable[[], int] | None = None
) -> FactoryBetaDocStore:
    """The learning primitives' :class:`~omnigent.omni_agents.memory.DocStore` in *beta_store*."""
    return FactoryBetaDocStore(beta_store, clock=clock)
