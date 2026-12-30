"""Session start context reaches the model in payloads that each fit the inline limit."""

from __future__ import annotations

import re

from omnigent.runtime.project_instructions_notice import (
    AGENT_MANDATE_HEADING,
    HOOK_CONTEXT_CAP_CHARS,
    INLINE_UPDATE_BUDGET_CHARS,
    PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE,
    PROJECT_INSTRUCTIONS_SESSION_START_NOTICE,
    SAVED_FULL_TEXT_NOTICE,
    _sections,
    compose_session_start_update,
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
        + "## Omni Agent\nYou are Omni.\n\n### How you talk\n"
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
    update = PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE + "## A\nnew intro"

    binding, rest = startup_context_parts(update, launch)
    text = binding + rest

    assert "## A\nnew intro" in text and "\nintro\n" not in text
    assert "### x\nKEEP" in text


def test_a_changed_subsection_keeps_its_place_and_the_intro_appears_once() -> None:
    launch = "## A\nintro\n\n### x\nX1\n\n### y\nY1"
    # A changed "###" travels with its "##" intro, as the composed update sends it.
    update = PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE + "## A\nintro\n\n### y\nY2"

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


def test_a_new_subsection_goes_after_the_last_subsection_of_its_parent() -> None:
    launch = "## A\nintro A\n\n### x\nX\n\n## B\nintro B"
    update = PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE + "## A\nintro A\n\n### z\nZ"

    text = "".join(startup_context_parts(update, launch))

    assert text.index("### x") < text.index("### z") < text.index("## B")


def test_a_new_subsection_under_a_new_parent_follows_that_parent() -> None:
    launch = "## A\nintro A\n\n### x\nX"
    update = PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE + "## C\nintro C\n\n### z\nZ"

    text = "".join(startup_context_parts(update, launch))

    assert text.index("## C") < text.index("### z")


def test_a_resent_subsection_under_a_repeated_title_keeps_every_launch_copy() -> None:
    launch = "## A\nintro\n\n### N\nfirst N\n\n### N\nsecond N"
    update = (
        PROJECT_INSTRUCTIONS_SESSION_START_NOTICE
        + "## A\nintro\n\n### N\nfirst N\n\n### N\nedited"
    )

    text = "".join(startup_context_parts(update, launch))

    assert "first N" in text and "second N" not in text and "edited" in text
    assert startup_context_parts("", launch) == (launch, "")


def test_a_removed_section_is_dropped_from_the_launch_copy_and_still_named() -> None:
    launch = (
        "## A\nintro A\n\n### gone\nGONE.\n\n### keep\nKEEP\n\n## Dropped\nDROPPED.\n\n## B\n"
        + "b. " * 3000
    )
    current = "## A\nintro A\n\n### keep\nKEEP2\n\n## B\n" + "b. " * 3000
    update = compose_session_start_update(current, launched=(launch,))

    text = "".join(startup_context_parts(update, launch))

    assert "GONE." not in text and "DROPPED." not in text
    assert "KEEP2" in text and "KEEP\n" not in text
    assert '"### gone"' in text and '"## Dropped"' in text


def test_a_resent_bare_parent_heading_removes_the_launch_intro_under_it() -> None:
    update = PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + "## A\n\n### x\nX2"

    text = "".join(startup_context_parts(update, "## A\nintro\n\n### x\nX1"))

    assert "intro" not in text and "X2" in text and "X1" not in text


def test_an_under_budget_update_drops_a_removed_subsection() -> None:
    launch = "## A\nintro A\n\n### gone\nGONE_SUB\n\n## B\nB body"
    current = "## A\nintro A\n\n## B\nB body"
    update = compose_session_start_update(current, launched=(launch,))
    assert len(update) <= INLINE_UPDATE_BUDGET_CHARS

    text = "".join(startup_context_parts(update, launch))

    assert "GONE_SUB" not in text and "B body" in text


def test_an_under_budget_update_drops_a_removed_parent_section() -> None:
    launch = "## A\nintro A\n\n## Gone\nGONE_HEAD\n\n## B\nB body"
    current = "## A\nintro A\n\n## B\nB body"
    update = compose_session_start_update(current, launched=(launch,))
    assert len(update) <= INLINE_UPDATE_BUDGET_CHARS

    text = "".join(startup_context_parts(update, launch))

    assert "GONE_HEAD" not in text and "B body" in text


def test_a_small_update_drops_a_removed_guidance_subsection_only() -> None:
    launch = (
        "## Project guidance\nintro\n\n### gone\nGONE_SUB\n\n### keep\nKEEP\n\n"
        "## Memory guidance\nMEM_SECTION\n\n## Routed spawn\nSPAWN_SECTION"
    )
    guidance = "## Project guidance\nintro\n\n### gone\nGONE_SUB\n\n### keep\nKEEP"
    current = "## Project guidance\nintro\n\n### keep\nKEEP"
    update = compose_session_start_update(current, launched=(guidance,))
    assert len(update) <= INLINE_UPDATE_BUDGET_CHARS

    text = "".join(startup_context_parts(update, launch))

    assert "GONE_SUB" not in text and "KEEP" in text
    assert "MEM_SECTION" in text and "SPAWN_SECTION" in text


def test_a_whole_text_update_names_a_launched_section_only_when_the_guidance_lost_it() -> None:
    launch = "## A\nintro\n\n### x\nX\n\n### y\nY"

    kept = compose_session_start_update("## A\nintro\n\n### x\nX2\n\n### y\nY", launched=(launch,))
    lost = compose_session_start_update("## A\nintro\n\n### y\nY", launched=(launch,))

    assert kept.startswith(PROJECT_INSTRUCTIONS_SESSION_START_NOTICE)
    assert "no longer apply" not in kept
    assert lost.startswith(PROJECT_INSTRUCTIONS_SESSION_START_NOTICE)
    assert lost.endswith('no longer apply: "### x".')


def test_a_guidance_line_that_only_looks_like_the_removed_line_stays_text() -> None:
    lead = "These sections Omnigent supplied earlier no longer apply: "
    launch = "## A\nintro\n\n### x\nX1"
    for quoted in ("not a list.", "[1]."):
        update = (
            PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE + "## A\nintro\n\n" + lead + quoted
        )

        text = "".join(startup_context_parts(update, launch))

        assert lead + quoted in text and "X1" in text


def test_a_one_line_guidance_edit_keeps_the_memory_and_spawn_sections_of_the_launch() -> None:
    launch = (
        "## Project guidance\nold line\n\n## Memory guidance\nMEM_SECTION\n\n"
        "## Routed spawn\nSPAWN_SECTION"
    )
    guidance = "## Project guidance\nold line"
    update = compose_session_start_update("## Project guidance\nnew line", launched=(guidance,))

    text = "".join(startup_context_parts(update, launch))

    assert "new line" in text
    assert "MEM_SECTION" in text and "SPAWN_SECTION" in text
