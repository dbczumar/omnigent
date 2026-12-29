"""An instruction update fits the inline hook context, so the model reads it in full."""

from __future__ import annotations

import shutil
import uuid

from omnigent.runtime.project_instructions_notice import (
    AGENT_MANDATE_HEADING,
    INLINE_UPDATE_BUDGET_CHARS,
    PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE,
    PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE,
    PROJECT_INSTRUCTIONS_SESSION_START_NOTICE,
    PROJECT_INSTRUCTIONS_UPDATED_NOTICE,
    compose_project_instructions_update,
    compose_session_start_update,
    deliver_claude_instructions_update,
)

_GUIDANCE = "## Omni Agent\nYou are Omni.\n\n### How you talk\n" + "Be brief. " * 1200
_NOTICE = "## Factory project notice\nThis session is in a Factory project."
_SKILLS = "## This agent's skills\nNone yet."


def _guidance(rules: str, *, skills: str = _SKILLS) -> str:
    mandate = (
        f"{AGENT_MANDATE_HEADING}Standing rules.\n\n<project_mandate>\n{rules}\n</project_mandate>"
    )
    return "\n\n".join((_GUIDANCE, _NOTICE, mandate, skills))


def test_a_small_update_still_carries_the_whole_text() -> None:
    assert compose_project_instructions_update("Sign as Grace.", earlier=("Sign as Ada.",)) == (
        PROJECT_INSTRUCTIONS_UPDATED_NOTICE + "Sign as Grace."
    )


def test_a_large_update_carries_only_the_changed_section() -> None:
    old, new = _guidance("Sign as Ada."), _guidance("Sign as Grace.")
    assert len(PROJECT_INSTRUCTIONS_UPDATED_NOTICE + new) > INLINE_UPDATE_BUDGET_CHARS

    update = compose_project_instructions_update(new, earlier=(old, old))

    assert update.startswith(PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE)
    assert len(update) <= INLINE_UPDATE_BUDGET_CHARS
    assert "Sign as Grace." in update and "Be brief." not in update and _NOTICE not in update


def test_the_mandate_comes_first_and_a_removed_section_is_named() -> None:
    old = _guidance("Sign as Ada.")
    new = _guidance("Sign as Grace.", skills="## Preferences\nShort replies.")

    update = compose_project_instructions_update(new, earlier=(old,))
    body = update.removeprefix(PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE)

    assert body.startswith(AGENT_MANDATE_HEADING)
    assert body.index("Sign as Grace.") < body.index("## Preferences")
    assert body.endswith(f'no longer apply: "{_SKILLS.splitlines()[0]}".')


def test_a_revert_after_an_unconfirmed_write_resends_what_that_write_changed() -> None:
    old, written = _guidance("Sign as Ada."), _guidance("Sign as Grace.")

    update = compose_project_instructions_update(old, earlier=(old, written))

    assert "Sign as Ada." in update and "Be brief." not in update


def test_an_unknown_process_text_gets_the_whole_text_with_the_mandate_first() -> None:
    new = _guidance("Sign as Grace.")

    update = compose_project_instructions_update(new, earlier=None)

    body = update.removeprefix(PROJECT_INSTRUCTIONS_UPDATED_NOTICE)
    assert body.startswith(AGENT_MANDATE_HEADING) and "Be brief." in body
    assert len(body) == len(new)


def test_text_before_any_heading_gets_the_whole_text() -> None:
    old = "Preamble.\n\n" + _guidance("Sign as Ada.")
    new = "Preamble.\n\n" + _guidance("Sign as Grace.")

    update = compose_project_instructions_update(new, earlier=(old,))

    assert update.startswith(PROJECT_INSTRUCTIONS_UPDATED_NOTICE) and "Be brief." in update


def test_headings_inside_the_mandate_stay_in_its_section() -> None:
    old = _guidance("Rules.\n\n## Style\nSign as Ada.")
    new = _guidance("Rules.\n\n## Style\nSign as Grace.")

    update = compose_project_instructions_update(new, earlier=(old,))

    body = update.removeprefix(PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE)
    assert body.startswith(AGENT_MANDATE_HEADING)
    assert body.endswith("Sign as Grace.\n</project_mandate>")


def test_a_reordering_alone_gets_the_whole_text() -> None:
    old = _guidance("Sign as Ada.")
    guidance, notice, mandate, skills = old.split("\n\n## ")
    swapped = "\n\n## ".join((guidance, mandate, notice, skills))

    update = compose_project_instructions_update(swapped, earlier=(old,))

    assert update.startswith(PROJECT_INSTRUCTIONS_UPDATED_NOTICE) and "Be brief." in update


def test_a_session_start_after_a_large_edit_carries_only_what_changed_since_launch() -> None:
    launched = _guidance("Sign as Ada.")
    # A later delivered edit isn't in the launch prompt, so /clear must still carry it.
    current = _guidance("Sign as Grace.", skills="## Preferences\nShort replies.")

    update = compose_session_start_update(current, launched=(launched,))

    assert update.startswith(PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE)
    assert len(update) <= INLINE_UPDATE_BUDGET_CHARS
    assert "Sign as Grace." in update and "Short replies." in update
    assert "Be brief." not in update


def test_a_session_start_adds_nothing_when_the_text_is_the_launch_text() -> None:
    launched = _guidance("Sign as Ada.")
    assert compose_session_start_update(launched, launched=(launched,)) == ""


def test_a_session_start_without_the_launch_text_carries_the_whole_text() -> None:
    small = compose_session_start_update("Sign as Grace.", launched=None)
    assert small == PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + "Sign as Grace."
    large = compose_session_start_update(_guidance("Sign as Grace."), launched=None)
    assert large.startswith(PROJECT_INSTRUCTIONS_SESSION_START_NOTICE) and "Be brief." in large


def test_delivery_says_whether_the_model_sees_the_whole_update() -> None:
    from omnigent.harnesses.claude_native.bridge import bridge_dir_for_bridge_id

    bridge = bridge_dir_for_bridge_id(f"size-test-{uuid.uuid4().hex}")
    bridge.mkdir(parents=True, mode=0o700)
    old = _guidance("Sign as Ada.")
    # A change to the long Omni guidance itself can't be cut below the cap.
    over_cap = _guidance("Sign as Ada.").replace("Be brief. ", "Be kind. ")

    try:
        assert deliver_claude_instructions_update(
            bridge, _guidance("Sign as Grace."), earlier=(old,), launched=(old,)
        )
        assert not deliver_claude_instructions_update(
            bridge, over_cap, earlier=(old,), launched=(old,)
        )
    finally:
        shutil.rmtree(bridge, ignore_errors=True)
