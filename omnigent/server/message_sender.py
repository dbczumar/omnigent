"""Resolve model-only sender context without changing stored messages or authority."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from omnigent.harness_aliases import canonicalize_harness
from omnigent.harness_plugins import harness_capabilities
from omnigent.inner.native_attachments import framework_text_notice_block
from omnigent.runtime.prompt import names_sender, sender_context_enabled, sender_notice

logger = logging.getLogger(__name__)

# Harnesses whose executors read framework notices: OpenAI Agents as system
# context, the Claude SDK and Claude Code through their prompt-hook context, and
# Codex through a developer item injected before the turn. Others would drop the
# block or reject it, so they get the message as typed.
_NOTICE_HARNESSES = frozenset({"openai-agents", "claude-sdk", "claude-native", "codex-native"})


def _notice_harness(harness: str | None) -> str | None:
    """The harness name in the spelling the sets here use, e.g. ``claude_sdk`` → ``claude-sdk``."""
    canonical = canonicalize_harness(harness)
    return canonical.replace("_", "-") if canonical else None


def _is_harness_command(content: list[dict[str, Any]], harness: str | None) -> bool:
    """Whether the harness runs this message itself, so it must arrive exactly as typed.

    Only text-only content can be a command; an attachment makes it a prompt.
    """
    if not all(block.get("type") in {"input_text", "text"} for block in content):
        return False
    if harness == "codex-native":
        from omnigent.harnesses.codex_native.shell_input import shell_command_from_content
        from omnigent.harnesses.codex_native.side_chat import side_chat_question_from_content
        from omnigent.inner.codex_goal_command import goal_objective_from_content

        return (
            side_chat_question_from_content(content) is not None
            or shell_command_from_content(content) is not None
            or goal_objective_from_content(content) is not None
        )
    text = "\n".join(str(block.get("text", "")) for block in content).strip()
    if harness == "claude-sdk":
        return text == "/compact"
    if harness == "claude-native":
        from omnigent.harnesses.claude_native.bridge import is_passthrough_slash_command

        return (
            text in {"exit", "quit", ":q", ":q!", ":wq", ":wq!"}
            or text.startswith("!")
            or is_passthrough_slash_command(text)
        )
    return False


def claude_native_content_with_sender(
    content: list[dict[str, Any]],
    sender: str | None,
    role: str | None = None,
    today: str | None = None,
) -> list[dict[str, Any]]:
    """Add the sender beside a Claude Code message; its typed text stays as sent.

    Commands the terminal runs itself get no context, so a notice can't linger
    for the next prompt typed directly in the terminal.
    """
    return runner_message_content(content, sender, "claude-native", role, today)


def _with_notice(
    content: list[dict[str, Any]], notice: str, harness: str | None
) -> list[dict[str, Any]]:
    """Add *notice* beside the message as a framework block, which clients can never author.

    Harness commands get the message exactly as typed.
    """
    harness = _notice_harness(harness)
    if _is_harness_command(content, harness):
        return content
    return [*content, framework_text_notice_block(notice)]


def runner_message_content(
    content: list[dict[str, Any]],
    sender: str | None,
    harness: str | None,
    role: str | None = None,
    today: str | None = None,
) -> list[dict[str, Any]]:
    """Name the sender, and their role on the agent when known, beside the message.

    :param today: The date line from :func:`sender_today`, for an agent's chat.
    """
    if _notice_harness(harness) not in _NOTICE_HARNESSES or not names_sender(content, sender):
        return content
    notice = sender_notice(sender, role)
    if today:
        notice = f"{notice}\n{today}"
    return _with_notice(content, notice, harness)


def sender_today(factory: Any, conversation: Any) -> str | None:
    """Today's date in the person's time zone, for a chat with an agent (blocking).

    ``None`` outside an agent's project, where no person's time zone is kept.
    """
    if factory is None:
        return None
    from omnigent.omni_agents.person_time import agent_chat_today

    # The date is context; a failed read leaves it out rather than failing the send.
    try:
        return agent_chat_today(factory, conversation)
    except Exception:  # noqa: BLE001 - the date is optional context
        logger.warning("Couldn't read today's date for an agent chat", exc_info=True)
        return None


def runner_delivery_content(
    content: list[dict[str, Any]], delivery: object, harness: str | None
) -> list[dict[str, Any]]:
    """Add a saved delivery's notice beside its message; without one, the message goes as sent."""
    from omnigent.factory.connection_deliveries import ConnectionDelivery

    found = ConnectionDelivery.from_saved(delivery)
    capabilities = harness_capabilities().get(_notice_harness(harness) or "")
    if found is None or capabilities is None or not capabilities.connection_delivery_notices:
        return content
    return _with_notice(content, found.notice(), harness)


async def session_sender_context(app: Any, conversation: Any) -> bool:
    """Resolve the project boundary once for a send or history page."""
    return await sender_context_enabled(getattr(app.state, "factory", None), conversation)


def from_another_session(content: Any) -> bool:
    """Whether a stored user message is one session's message to another."""
    from omnigent.server.session_orchestration import PEER_MESSAGE_PREFIX

    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return False
    text = content[0].get("text")
    return isinstance(text, str) and text.startswith(PEER_MESSAGE_PREFIX)


async def sender_role(factory: Any, conversation: Any, sender: str | None) -> str | None:
    """*sender*'s role on the Omni Agent *conversation* works for, or ``None``.

    Callers pass only input a person sent: another session's message names the person
    who drove it, and their role must not vouch for it. Read off the event loop and only
    where sender context is on, so a session outside an agent reads nothing more. A
    failed read leaves the role out rather than guessing one.
    """
    if factory is None or not sender or conversation.project_id is None:
        return None
    from omnigent.omni_agents.automations import agent_sender_role

    return await asyncio.to_thread(agent_sender_role, factory, conversation.project_id, sender)
