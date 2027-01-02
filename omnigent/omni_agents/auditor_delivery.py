"""Deliver scheduled and event-driven self-auditor passes to an agent's auditor session.

Resolves the agent's project, ensures the per-agent Auditor identity exists (skipping
projects that retired it), looks up the live read-only identity session, and hands a
stable-id ``TurnDeliveryRequest`` to the server's ``turn_delivery`` boundary. All store
calls run in ``asyncio.to_thread`` so the event loop is never blocked.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.background import background_scope
from omnigent.omni_agents.auditor import AUDITOR_IDENTITY_UUID, ensure_auditor
from omnigent.planes.api import TurnDeliveryRequest
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.util.session_lifecycle import CLOSED_LABEL_KEY

_logger = logging.getLogger(__name__)

AUDITOR_PASS_AUTOMATIC = "auditor_pass"
_AUDITOR_LABEL_KEYS = (PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY)


def auditor_pass_stable_id(project_id: str, idempotency_key: str) -> str:
    """Deterministic 32-hex stable_id for an auditor wake turn."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"omni-auditor-pass:{project_id}:{idempotency_key}").hex


class AuditorPassDelivery:
    """Delivers an auditor pass wake message to the agent's live auditor session.

    If a deployment sets ``app.state.omni_auditor_deliver`` to an async callable
    ``(project_id, idempotency_key, text) -> bool``, that hook takes precedence so
    deployments with custom session-creation flows can override delivery.
    """

    def __init__(self, app: FastAPI, factory: Any) -> None:
        self._app = app
        self._factory = factory

    async def __call__(self, project_id: str, idempotency_key: str, text: str) -> bool:
        override: Callable[[str, str, str], Awaitable[bool]] | None = getattr(
            self._app.state, "omni_auditor_deliver", None
        )
        if override is not None:
            return bool(await override(project_id, idempotency_key, text))

        turn_delivery = getattr(self._app.state, "turn_delivery", None)
        if turn_delivery is None:
            return False

        target = await asyncio.to_thread(self._resolve_target, project_id)
        if target is None:
            return False
        session_id, owner_id, workspace_id = target

        request = TurnDeliveryRequest(
            workspace_id=workspace_id,
            project_id=project_id,
            stable_id=auditor_pass_stable_id(project_id, idempotency_key),
            text=text,
            user_id=owner_id,
            automatic=AUDITOR_PASS_AUTOMATIC,
            label_keys=_AUDITOR_LABEL_KEYS,
        )
        try:
            delivered = await turn_delivery.deliver(session_id, request)
        except Exception:
            _logger.warning(
                "Failed to deliver auditor pass for project %s to session %s",
                project_id,
                session_id,
                exc_info=True,
            )
            return False
        return delivered is True

    def _resolve_target(self, project_id: str) -> tuple[str, str | None, int] | None:
        """Resolve ``(session_id, owner_id, workspace_id)`` for *project_id*'s auditor.

        When the Auditor identity has no live session yet and ``conversation_store`` is
        mounted on ``app.state``, creates and binds one owned by the agent's owner within
        existing project authority so background passes can wake automatically.
        """
        ws_id = current_workspace_id()
        with background_scope(ws_id):
            project = self._factory.project(project_id)
            if project is None:
                return None
            if not ensure_auditor(self._factory, project):
                return None
            identity = self._factory.identities.get_identity(project.id, AUDITOR_IDENTITY_UUID)
            if identity is None:
                return None
            session = self._factory.live_identity_session(project, identity, read_only=True)
            if session is None:
                session = self._ensure_auditor_session(project, identity)
                if session is None:
                    return None
            return session.id, project.user_id, ws_id

    def _ensure_auditor_session(self, project: Any, identity: Any) -> Any | None:
        """Create and atomically bind a live session for *project*'s Auditor identity."""
        conversation_store = getattr(self._factory, "conversation_store", None) or getattr(
            self._app.state, "conversation_store", None
        )
        if conversation_store is None:
            return None
        conv = conversation_store.create_conversation(
            project_id=project.id,
            title=f"{project.name} — Self-auditor",
            labels={PROJECT_IDENTITY_LABEL_KEY: AUDITOR_IDENTITY_UUID},
        )
        permission_store = getattr(self._factory, "permission_store", None) or getattr(
            self._app.state, "permission_store", None
        )
        if permission_store is not None and project.user_id:
            permission_store.grant(project.user_id, conv.id, LEVEL_OWNER)
        bound = self._factory.identities.set_active_session(
            project.id,
            AUDITOR_IDENTITY_UUID,
            conv.id,
            expected=identity.active_session_id,
        )
        if bound:
            return conv
        # Another concurrent wake bound a live session first; archive our duplicate and reuse it.
        try:
            conversation_store.update_conversation(conv.id, archived=True)
        except Exception:
            _logger.warning(
                "Couldn't archive duplicate auditor session %s", conv.id, exc_info=True
            )
        fresh = self._factory.identities.get_identity(project.id, AUDITOR_IDENTITY_UUID)
        if fresh is None:
            return None
        return self._factory.live_identity_session(project, fresh, read_only=True)


__all__ = [
    "AUDITOR_PASS_AUTOMATIC",
    "AuditorPassDelivery",
    "auditor_pass_stable_id",
]
