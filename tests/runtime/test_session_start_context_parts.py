"""Session start context reaches the model in payloads that each fit the inline limit."""

from __future__ import annotations

import re

from omnigent.runtime.project_instructions_notice import (
    AGENT_MANDATE_HEADING,
    HOOK_CONTEXT_CAP_CHARS,
    PROJECT_INSTRUCTIONS_SESSION_START_NOTICE,
    SAVED_FULL_TEXT_NOTICE,
    _sections,
    hook_chunks,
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


def test_an_over_cap_session_start_binding_arrives_in_pieces_under_the_cap() -> None:
    binding, _ = startup_context_parts("", _guidance("Keep a log. " * 1000))

    chunks = hook_chunks(binding)
    assert len(chunks) > 1 and all(len(c) <= HOOK_CONTEXT_CAP_CHARS for c in chunks)
    assert not any(SAVED_FULL_TEXT_NOTICE in chunk for chunk in chunks)
    opening = re.compile(r"Omnigent: this context arrives in \d+ blocks; [^\n]*\n\n")
    assert "".join(opening.sub("", chunk) for chunk in chunks) == binding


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

    # The resent "##" replaces the launch intro; its unchanged "###" subsection keeps its place.
    assert (binding + rest).count("You are Omni.") == 1
    assert rest.count("## Omni Agent") == 1 and "New guidance." in rest
    assert rest.index("New guidance.") < rest.index("### How you talk") < rest.index("Be brief.")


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


def test_a_bare_intro_heading_in_an_update_removes_the_launch_intro() -> None:
    update = (
        PROJECT_INSTRUCTIONS_SESSION_START_NOTICE
        + "## Omni Agent\n\n"
        + _small_launch("Sign as Grace.")
    )

    binding, rest = startup_context_parts(update, _guidance("Sign as Ada."))

    assert "You are Omni." not in binding + rest
    assert "Sign as Grace." in binding


def test_a_changed_intro_keeps_the_unchanged_subsections_under_it() -> None:
    launch = "## A\nintro\n\n### x\nKEEP"
    update = PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + "## A\nnew intro"

    binding, rest = startup_context_parts(update, launch)
    text = binding + rest

    assert "## A\nnew intro" in text and "\nintro\n" not in text
    assert "### x\nKEEP" in text


def test_a_changed_subsection_keeps_its_place_and_the_intro_appears_once() -> None:
    launch = "## A\nintro\n\n### x\nX1\n\n### y\nY1"
    # A changed "###" travels with its "##" intro, as the composed update sends it.
    update = PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + "## A\nintro\n\n### y\nY2"

    binding, rest = startup_context_parts(update, launch)
    text = binding + rest

    assert text.count("## A") == 1
    assert text.index("### x") < text.index("### y")
    assert "Y2" in text and "Y1" not in text


def test_a_tilde_fence_keeps_its_heading_like_lines_inside_one_section() -> None:
    assert _sections("## A\n~~~\n\n## fake\n~~~\n\n## B\nbody") == [
        "## A\n~~~\n\n## fake\n~~~",
        "## B\nbody",
    ]


def test_an_indented_fence_keeps_its_heading_like_lines_inside_one_section() -> None:
    assert _sections("## A\n  ```\n\n## fake\n  ```\n\n## B\nbody") == [
        "## A\n  ```\n\n## fake\n  ```",
        "## B\nbody",
    ]
