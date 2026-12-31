"""Unit tests for scaling a task up into a project, one way only."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.errors import OmnigentError
from omnigent.omni_agents.guidance import DEFAULT_AGENT_PURPOSE, OMNI_GUIDANCE, SCALE_UP_TOOL_NAME
from omnigent.omni_agents.system_skills import system_skills
from omnigent.omni_agents.task_projects import (
    LABEL_SET_REFUSED,
    SCALE_DOWN_REFUSED,
    SCALE_UP_LINE,
    TASK_PROJECT_CONFIG_KEY,
    TASK_PROJECT_LABEL,
    check_label_change,
    check_label_edit,
    linked_task,
    scale_up_view,
)
from omnigent.omni_agents.tools import OmniTaskTools
from tests._helpers.omni_guidance import assert_lives_in, skill_text

LINK = {"key": TASK_PROJECT_LABEL, "value": "p1"}


def _project(config: dict[str, Any], project_id: str = "p1") -> Any:
    return SimpleNamespace(id=project_id, name="Offsite", user_id="ann", config=config)


class _Factory:
    def __init__(self, *projects: Any) -> None:
        self._projects = {project.id: project for project in projects}

    def project(self, project_id: str, *, refresh_gate: bool = True) -> Any:
        return self._projects.get(project_id)


def test_removing_or_changing_the_link_is_refused() -> None:
    with pytest.raises(OmnigentError, match="stays one"):
        check_label_change([LINK], [], {TASK_PROJECT_LABEL})
    with pytest.raises(OmnigentError) as raised:
        check_label_change([LINK], [{"key": TASK_PROJECT_LABEL, "value": "p2"}], set())
    assert raised.value.message == SCALE_DOWN_REFUSED


def test_other_edits_to_a_linked_task_go_through() -> None:
    check_label_change([LINK], [{"key": "priority", "value": "High"}], {"waiting"})
    check_label_change([LINK], [dict(LINK)], set())
    # Only a link checked to name this task back may replace one, and none may go.
    check_label_change([LINK], [{"key": TASK_PROJECT_LABEL, "value": "p2"}], set(), checked=True)
    with pytest.raises(OmnigentError, match="stays one"):
        check_label_change([LINK], [], {TASK_PROJECT_LABEL}, checked=True)
    # A task that isn't a project has nothing to protect.
    check_label_change([], [], {TASK_PROJECT_LABEL})


def test_the_link_is_set_only_to_the_project_that_names_the_task() -> None:
    linked = _project({TASK_PROJECT_CONFIG_KEY: {"board": "omni", "ticket_id": "t1"}})
    factory: Any = _Factory(linked)
    assert check_label_edit(factory, "omni", "t1", [LINK]) is True
    for board, ticket_id, value in (
        ("omni", "t2", "p1"),
        ("other", "t1", "p1"),
        ("omni", "t1", "nope"),
    ):
        with pytest.raises(OmnigentError) as raised:
            check_label_edit(
                factory, board, ticket_id, [{"key": TASK_PROJECT_LABEL, "value": value}]
            )
        assert raised.value.message == LABEL_SET_REFUSED
    # An edit without the label reads nothing.
    check_label_edit(_Factory(), "omni", "t1", [{"key": "priority", "value": "Low"}])  # type: ignore[arg-type]


def test_linked_task_reads_only_a_complete_link() -> None:
    assert linked_task(_project({TASK_PROJECT_CONFIG_KEY: {"board": "b", "ticket_id": "t"}})) == (
        "b",
        "t",
    )
    assert linked_task(_project({})) is None
    assert linked_task(_project({TASK_PROJECT_CONFIG_KEY: {"board": "b"}})) is None
    assert linked_task(_project({TASK_PROJECT_CONFIG_KEY: "b/t"})) is None


def test_only_a_new_project_is_announced() -> None:
    project = _project({})
    assert scale_up_view(project, True)["announcement"] == SCALE_UP_LINE
    assert scale_up_view(project, False)["announcement"] is None


def test_guidance_scales_up_without_asking_and_leaves_sharing_to_the_person() -> None:
    assert "load the `omni-tasks` skill" in OMNI_GUIDANCE.format(
        name="Omni", purpose=DEFAULT_AGENT_PURPOSE
    )
    assert_lives_in(
        "skill:omni-tasks",
        f"`{SCALE_UP_TOOL_NAME}` without asking",
        "`announcement`",
        "stays one until it's done or dropped",
        "only the person shares",
        "suggest sharing it once",
    )


def test_more_agents_on_a_task_splits_it_rather_than_scaling_it_up() -> None:
    # Projects are for large efforts; parallel work stays sub-tasks on the agent's board.
    assert_lives_in(
        "skill:omni-tasks",
        "large effort over weeks",
        "not a reason to make it a project",
        "parallel sub-tasks on your board",
        "in one line",
    )
    assert "other people or agents" not in skill_text("omni-tasks")
    assert_lives_in(f"tool:{SCALE_UP_TOOL_NAME}", "never because the person wants more agents")


def test_a_new_job_already_that_large_is_scaled_up_right_after_its_recorded() -> None:
    """A big multi-week ask the person scoped is a project from the start, not a plain task."""
    assert_lives_in(
        "tool:omni_task_record",
        "when the person says the job itself spans weeks with several people",
        "and you keep it (no `handed_to`), call `omni_task_scale_up` on it next",
        "send `reply`'s first sentence and the `announcement`, nothing more",
        "Never guess that scale yourself; agents or workers never count as people",
    )
    assert_lives_in(
        "skill:omni-tasks",
        "A new job the person says already spans weeks with several people",
        "then scale it up before replying",
        "Don't call that scaling it up.",
    )
    assert_lives_in(
        "skill:omni-hand-off",
        "The exceptions are a job the person says spans weeks with several people",
    )
    assert_lives_in(
        f"tool:{SCALE_UP_TOOL_NAME}", "or one just recorded that already is that large"
    )


def test_an_open_ended_ask_is_recorded_as_its_first_look_and_sized_after() -> None:
    """Find-and-fix work starts as an investigation step, and an unclear size is asked about."""
    assert_lives_in(
        "tool:omni_task_record",
        "is recorded as its first concrete look, never as the ask or your own job restated",
        "Its result says what was found and proposes a plan; load `omni-tasks`",
        "even when that is your whole job or it starts with setup",
        "their ask, and any setup as its first step, in `details`.",
        "When you can't tell from the ask whether a job you keep needs a project",
        "ask in one line with your guess",
    )
    assert_lives_in(
        "skill:omni-tasks",
        "Its first task is a concrete investigation step",
        "never a copy of the ask or of your own job",
        "done in the chat, one task with a few sub-tasks, or a project",
        "Decide clear cases yourself, without asking.",
        "ask in one line with your guess",
    )
    (tasks,) = [skill for skill in system_skills() if skill.name == "omni-tasks"]
    assert "open-ended work" in tasks.description


def test_the_tool_is_served() -> None:
    tools = OmniTaskTools(SimpleNamespace())  # type: ignore[arg-type]
    names = [tool["name"] for tool in tools.tools()]
    assert SCALE_UP_TOOL_NAME in names


def test_a_scaled_up_task_hands_its_lead_the_ask_and_later_asks() -> None:
    assert_lives_in(
        "skill:omni-tasks",
        "as `handoff` for its lead",
        "A later ask about a task that's a project goes to its lead",
    )
    assert_lives_in(
        f"tool:{SCALE_UP_TOOL_NAME}", "how a later ask about the task reaches the lead"
    )


def test_a_moved_copy_points_back_without_the_originals_comments() -> None:
    """The copy's description is its own text and a pointer; the comments stay on the original."""
    from omnigent.omni_agents.task_projects import _history

    board = SimpleNamespace(name="Ann")
    own = SimpleNamespace(number=12, description="Draft the plan.")
    assert _history(board, own) == "Draft the plan.\n\nMoved from Ann's board, where it was T-12."
    bare = SimpleNamespace(number=13, description="")
    assert _history(board, bare) == "Moved from Ann's board, where it was T-13."


class _Tickets:
    def __init__(self, tickets: dict[str, dict[str, Any]]) -> None:
        self._tickets = tickets

    def get_tickets(self, project_id: str, ticket_ids: list[str]) -> dict[str, Any]:
        board = self._tickets.get(project_id, {})
        return {ticket_id: board[ticket_id] for ticket_id in ticket_ids if ticket_id in board}

    def card_asks(self, project_id: str, ticket_ids: list[str]) -> dict[str, Any]:
        return {}


def _moved_step(task_labels: list[dict[str, str]], linked: Any, owner: str = "ann") -> Any:
    from omnigent.factory.sub_tasks import read_sub_tasks
    from omnigent.factory.ticket_store import Ticket, TicketFamily, TicketRef

    def ticket(ticket_id: str, title: str, labels: list[dict[str, str]]) -> Ticket:
        return Ticket(
            project_id="",
            id=ticket_id,
            title=title,
            description="",
            stage_id="open",
            labels=labels,
            related_ids=[],
            latest_update="",
            requested_by="ann",
            comment_count=0,
            next_event_position=0,
            created_at=0,
            updated_at=0,
        )

    board = SimpleNamespace(id="board", name="Desk", user_id="ann", config={})
    project = SimpleNamespace(
        id="p1",
        name="Offsite",
        user_id=owner,
        config={TASK_PROJECT_CONFIG_KEY: linked},
    )
    factory = _Factory(board, project)
    factory.tickets = _Tickets(
        {
            "board": {"task": ticket("task", "Offsite", task_labels)},
            "p1": {"step": ticket("step", "Book the venue", [])},
        }
    )
    family = TicketFamily(None, [TicketRef("p1", "step")])
    (step,) = read_sub_tasks(factory, board, {"task": family})["task"]
    return step


def test_a_moved_step_is_realized_only_when_both_ends_link_and_one_person_owns_both() -> None:
    link = {"board": "board", "ticket_id": "task"}
    assert _moved_step([LINK], link).realized
    # The project's config alone, the task naming another project, or another owner's
    # project isn't the project the task scaled up into.
    assert not _moved_step([], link).realized
    assert not _moved_step([{"key": TASK_PROJECT_LABEL, "value": "p2"}], link).realized
    assert not _moved_step([LINK], link, owner="bob").realized
    assert not _moved_step([LINK], {"board": "board", "ticket_id": "other"}).realized


def test_a_moved_step_is_named_on_its_owners_boards_but_not_another_persons() -> None:
    link = {"board": "board", "ticket_id": "task"}
    # Another of the task owner's boards shows the step's title, linked or not.
    assert _moved_step([LINK], link).named
    assert _moved_step([], link).named
    # Another person's board hides it, even when both ends link.
    assert not _moved_step([LINK], link, owner="bob").named
    assert not _moved_step([], link, owner="bob").named
