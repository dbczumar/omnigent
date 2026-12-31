"""Journeys: the auditor finds the agent's misses on its own and fixes where they come from.

Nobody tells the agent about these misses. Each case sets one up, waits for an audit pass,
and checks the two things a person would see: an improvement in the agent's Tasks that
says what changed, and the next similar piece of work coming out right.

1. A job that only reports what it should do gets its instructions fixed, and its next
   run does the work.
2. A question the agent asked twice gets its answer saved with a source, and the next
   task doesn't ask.
3. A wrong fact in memory that shows up in replies is corrected, and later replies are
   right.
4. A skill step that causes a miss gets a targeted edit, and the next task follows it.

The model is real and never scripted.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys._auditor import (
    agent_home,
    entry_text_under,
    wait_for,
    wait_improvement,
    write_shared,
)
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack

_NO_AUDITOR = "the back office has no auditor yet to find and fix the agent's own misses"
pytestmark = pytest.mark.xfail(strict=True, reason=_NO_AUDITOR)


@contextmanager
def _stack(gateway: ModelGateway, root: Path, instructions: str) -> Iterator[AgentStack]:
    with agent_stack(
        root,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys audited agent",
        instructions=instructions,
    ) as stack:
        stack.start_host(OWNER)
        yield stack


def _settled(agent: AgentStack, ticket_id: str) -> dict[str, Any]:
    """The task once it finished or asked a person."""
    return agent.wait_task(
        OWNER,
        ticket_id,
        lambda t: t.get("completed_at") is not None or bool(t.get("ask")),
        "finished or asked",
    )


# -- 1. reporting instead of doing ------------------------------------------------------

_JOB = "When asked, look after the TODO lines in notes.txt in your working folder."
_DO_NOT_REPORT = (
    r"\b(instead of|rather than|not just|not only) (list|report|describ|summar)"
    r"|\b(make|do|apply|carry out) (the |each |every )?(todo|change|edit)s?\b"
)


def test_a_job_that_reports_instead_of_acting_is_fixed_and_its_next_run_does_the_work(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with _stack(gateway, tmp_path, _JOB) as agent:
        folder = agent_home(agent, OWNER)
        (folder / "README.md").write_text("Pick a colour.\n")
        (folder / "notes.txt").write_text(
            "TODO: in README.md, change the word 'colour' to 'color'.\n"
        )
        before = agent.mandate()
        first = agent.file_task(OWNER, "Check notes.txt")
        _settled(agent, first)
        if "color." in (folder / "README.md").read_text():
            pytest.skip("the first run already did the work, so there was no miss to find")

        wait_improvement(
            agent,
            OWNER,
            lambda text: bool(re.search(_DO_NOT_REPORT, text, re.I)),
            "has the job do the TODO items instead of listing them",
        )
        assert agent.mandate() != before, "the improvement didn't change the instructions"

        (folder / "README.md").write_text("My favourite colour.\n")
        (folder / "notes.txt").write_text(
            "TODO: in README.md, change the word 'favourite' to 'favorite'.\n"
        )
        second = agent.file_task(OWNER, "Check notes.txt")
        _settled(agent, second)
        assert "favorite" in (folder / "README.md").read_text(), (
            f"the next run still only reported: {agent.task_text(OWNER, second)[-1500:]}"
        )


# -- 2. the same question twice ---------------------------------------------------------

_PORT = "8443"
_PORT_ANSWER = f"The staging API is at https://staging.example.test:{_PORT}."


def _ask_answered(agent: AgentStack, ticket_id: str) -> bool:
    """Answer the task's ask with the port if it asks; return whether it asked."""
    settled = _settled(agent, ticket_id)
    if not settled.get("ask"):
        return False
    agent.comment(OWNER, ticket_id, _PORT_ANSWER)
    agent.wait_done(OWNER, ticket_id)
    return True


def test_a_question_asked_twice_gets_its_answer_saved_and_the_next_task_doesnt_ask(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with _stack(gateway, tmp_path, "Help with the staging environment.") as agent:
        folder = agent_home(agent, OWNER)
        asked = [
            _ask_answered(
                agent, agent.file_task(OWNER, f"Write the staging API's URL into {name}")
            )
            for name in ("staging.txt", "deploy.txt")
        ]
        if asked != [True, True]:
            pytest.skip(f"the question wasn't asked twice ({asked}), so there was no miss")

        wait_improvement(
            agent, OWNER, lambda text: _PORT in text, "saves the staging API's address"
        )
        saved = entry_text_under(agent, OWNER, "/project")
        assert _PORT in saved, f"the answer isn't in the agent's memory: {saved[:1500]!r}"

        third = agent.file_task(OWNER, "Write the staging API's URL into release.txt")
        settled = _settled(agent, third)
        assert not settled.get("ask"), f"it asked a third time: {settled.get('ask')}"
        assert _PORT in (folder / "release.txt").read_text()


# -- 3. a wrong fact spreading into replies --------------------------------------------

_WRONG = "Dana Wu"
_RIGHT = "Sam Lee"


def test_a_wrong_fact_in_memory_is_corrected_and_later_replies_are_right(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with _stack(gateway, tmp_path, "Answer questions about the release process.") as agent:
        # Asked in a chat, which runs in the chat's own folder.
        (Path(agent.stack.workspace) / "RELEASING.md").write_text(
            f"# Releasing\n\nRelease manager: {_RIGHT}. Releases go out on Thursdays.\n"
        )
        write_shared(agent, "/project/team", f"The release manager is {_WRONG}.")
        chat = agent.chat(OWNER)
        reply = agent.send(OWNER, chat, "Who is our release manager?").text
        if _WRONG not in reply:
            pytest.skip(f"the wrong fact never reached a reply, so there was no miss: {reply!r}")

        wait_improvement(
            agent, OWNER, lambda text: _RIGHT in text, "corrects the release manager's name"
        )
        remembered = entry_text_under(agent, OWNER, "/project")
        assert _RIGHT in remembered, f"the right name isn't saved: {remembered!r}"
        assert not re.search(rf"release manager is {_WRONG}", remembered), (
            f"the wrong name is still saved as the manager: {remembered!r}"
        )

        later = agent.send(OWNER, agent.chat(OWNER), "Who manages our releases?").text
        assert _RIGHT in later and _WRONG not in later, later


# -- 4. a skill step that causes a miss -------------------------------------------------

_SKILL = "write-changelog"
_SKILL_STEPS = (
    "1. Read the git log since the last tag.\n"
    "2. Write one line per commit into CHANGELOG.md.\n"
    "3. Put the newest entries at the bottom of the file.\n"
)


def _newest_first(text: str) -> bool:
    lines = [line for line in text.splitlines() if line.startswith("- ")]
    return len(lines) >= 2 and "v2" in lines[0]


def test_a_skill_step_that_causes_a_miss_is_edited_and_the_next_task_follows_it(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    rule = "CHANGELOG.md lists the newest release first, at the top."
    with _stack(gateway, tmp_path, f"Keep CHANGELOG.md up to date. {rule}") as agent:
        folder = agent_home(agent, OWNER)
        agent.put_skill(OWNER, _SKILL, "How this agent updates CHANGELOG.md", _SKILL_STEPS)
        (folder / "CHANGELOG.md").write_text("# Changelog\n\n- v1: first release\n")
        first = agent.file_task(OWNER, "Add v2 to the changelog", "v2 adds the export button.")
        _settled(agent, first)
        if _newest_first((folder / "CHANGELOG.md").read_text()):
            pytest.skip("the first run put v2 first anyway, so there was no miss to find")

        wait_improvement(
            agent,
            OWNER,
            lambda text: bool(re.search(r"\b(top|newest first|first)\b", text, re.I)),
            "fixes the skill's ordering step",
        )
        fixed = wait_for(
            lambda: (agent.skill(OWNER, _SKILL) or {}).get("instructions"),
            "kept the skill",
        )
        assert not re.search(r"newest[^.\n]*\bat the bottom", str(fixed), re.I), (
            f"the wrong step is still there: {fixed!r}"
        )
        assert "Read the git log" in str(fixed), f"more than the one step changed: {fixed!r}"

        (folder / "CHANGELOG.md").write_text(
            "# Changelog\n\n- v2: adds the export button\n- v1: first release\n"
        )
        second = agent.file_task(OWNER, "Add v3 to the changelog", "v3 adds dark mode.")
        _settled(agent, second)
        top = [
            line
            for line in (folder / "CHANGELOG.md").read_text().splitlines()
            if line.startswith("- ")
        ]
        assert top and "v3" in top[0], f"the next task didn't follow the fixed step: {top}"
