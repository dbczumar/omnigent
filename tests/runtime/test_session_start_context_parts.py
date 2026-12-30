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


def _small_launch(rule: str) -> str:
    return "\n\n".join(
        (
            "## Factory project notice\nThis session is in a Factory project.",
            f"{AGENT_MANDATE_HEADING}<project_mandate>\n{rule}\n</project_mandate>",
        )
    )


def test_a_small_session_start_context_stays_one_payload_in_its_order() -> None:
    launch = _small_launch("Sign as Ada.")

    assert startup_context_parts("", launch) == (launch, "")


def test_a_small_session_start_update_stays_one_payload_with_the_launch_rest_dropped() -> None:
    update = PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + _small_launch("Sign as Grace.")
    launch = _small_launch("Sign as Ada.") + "\n\n## Style\nUse short sentences."

    binding, rest = startup_context_parts(update, launch)

    assert rest == "" and "Sign as Grace." in binding and "Sign as Ada." not in binding
    assert "Use short sentences." in binding


def test_a_resent_rest_section_replaces_the_launch_copy() -> None:
    update = (
        PROJECT_INSTRUCTIONS_SESSION_START_NOTICE
        + "## Omni Agent\nYou are Omni.\n"
        + "New guidance. " * 800
        + "\n\n"
        + _small_launch("Sign as Grace.")
    )
    launch = _guidance("Sign as Grace.")

    binding, rest = startup_context_parts(update, launch)

    assert "Be brief." not in binding + rest
    assert rest.count("## Omni Agent") == 1 and "New guidance." in rest


def test_a_binding_part_under_the_cap_has_no_saved_line() -> None:
    binding, _ = startup_context_parts("", _guidance("Keep a log. " * 700))

    assert not binding.startswith(SAVED_FULL_TEXT_NOTICE) and len(binding) <= 10_000


def test_a_resent_subsection_replaces_the_launch_copy_in_its_place() -> None:
    update = (
        PROJECT_INSTRUCTIONS_SESSION_START_NOTICE
        + "## Omni Agent\n\n### How you talk\n"
        + "New guidance. " * 800
        + "\n\n"
        + _small_launch("Sign as Grace.")
    )
    launch = _guidance("Sign as Grace.")

    binding, rest = startup_context_parts(update, launch)

    assert "Be brief." not in binding + rest
    assert rest.count("### How you talk") == 1 and "New guidance." in rest
    assert "You are Omni." in rest
