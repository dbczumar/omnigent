"""Session start context reaches the model in payloads that each fit the inline limit."""

from __future__ import annotations

from omnigent.runtime.project_instructions_notice import (
    AGENT_MANDATE_HEADING,
    PROJECT_INSTRUCTIONS_SESSION_START_NOTICE,
    SAVED_FULL_TEXT_NOTICE,
    startup_context_parts,
)

_GUIDANCE = "## Omni Agent\nYou are Omni.\n\n### How you talk\n" + "Be brief. " * 1200
_NOTICE = "## Factory project notice\nThis session is in a Factory project."


def _guidance(rules: str) -> str:
    mandate = (
        f"{AGENT_MANDATE_HEADING}Standing rules.\n\n<project_mandate>\n{rules}\n</project_mandate>"
    )
    return "\n\n".join((_GUIDANCE, _NOTICE, mandate, "## This agent's skills\nNone yet."))


def test_the_binding_part_of_session_start_context_is_its_own_payload() -> None:
    binding, rest = startup_context_parts("", _guidance("Sign as Ada."))

    assert binding.startswith(AGENT_MANDATE_HEADING) and "Sign as Ada." in binding
    assert "Be brief." not in binding
    assert "Be brief." in rest and "Sign as Ada." not in rest


def test_a_session_start_update_replaces_the_launch_binding_under_its_notice() -> None:
    update = PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + _guidance("Sign as Grace.")

    binding, rest = startup_context_parts(update, _guidance("Sign as Ada."))

    assert binding.startswith(PROJECT_INSTRUCTIONS_SESSION_START_NOTICE.rstrip())
    assert "Sign as Grace." in binding
    assert "Sign as Ada." not in binding + rest


def test_an_over_cap_session_start_binding_leads_with_the_saved_line() -> None:
    binding, _ = startup_context_parts("", _guidance("Keep a log. " * 1000))

    assert binding.startswith(SAVED_FULL_TEXT_NOTICE) and "Keep a log." in binding
