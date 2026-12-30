"""Steps only a ticket's requester can do go back to them, never to someone acting as them."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY
from omnigent.omni_agents.escalation import (
    ESCALATES_TO_LABEL,
    requester_step_target,
    with_escalations,
)
from omnigent.omni_agents.guidance import (
    DEFAULT_AGENT_PURPOSE,
    OMNI_GUIDANCE,
    REQUESTER_STEPS_GUIDANCE,
    ROLE_OMNI_GUIDANCE,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_READ
from tests._helpers.omni_guidance import assert_lives_in

OWNER = "owner@example.com"
REQUESTER = "ann@example.com"
CONTACT = "bo@example.com"


class _Factory:
    """Answers board access from a fixed table and counts the reads."""

    def __init__(self, levels: dict[str, int]) -> None:
        self.levels = levels
        self.reads: list[str] = []

    def project_level(self, project: Any, person: str) -> int | None:
        self.reads.append(person)
        return self.levels.get(person)


def _board() -> Any:
    return SimpleNamespace(id="board", user_id=OWNER, config={OMNI_AGENT_CONFIG_KEY: {}})


def test_the_requester_is_who_a_requester_only_step_goes_back_to() -> None:
    factory = _Factory({REQUESTER: LEVEL_EDIT, CONTACT: LEVEL_EDIT})
    assert requester_step_target(factory, _board(), REQUESTER) == REQUESTER
    # Not the person the ticket escalates to, even when one is named.
    views: list[dict[str, Any]] = [
        {"labels": [{"key": ESCALATES_TO_LABEL, "value": CONTACT}], "requested_by": REQUESTER}
    ]
    with_escalations(factory, _board(), views)
    assert views[0]["escalation"]["escalates_to"] == CONTACT
    assert views[0]["hand_back_to"] == REQUESTER


def test_a_requester_who_can_read_the_board_still_gets_it() -> None:
    factory = _Factory({REQUESTER: LEVEL_READ})
    assert requester_step_target(factory, _board(), f"  {REQUESTER} ") == REQUESTER


def test_nobody_gets_it_when_the_requester_cant_do_it() -> None:
    factory = _Factory({})
    # Lost access, an outside author, another agent's project, or no requester at all.
    for requested_by in (REQUESTER, "github:octocat", "project:abc", "", None, 7):
        assert requester_step_target(factory, _board(), requested_by) is None


def test_the_owner_as_requester_needs_no_access_read() -> None:
    factory = _Factory({})
    assert requester_step_target(factory, _board(), OWNER) == OWNER
    assert factory.reads == []


def test_each_view_names_its_requester_with_one_access_read_per_person() -> None:
    factory = _Factory({REQUESTER: LEVEL_EDIT})
    views: list[dict[str, Any]] = [
        {"labels": [], "requested_by": REQUESTER},
        {"labels": [{"key": ESCALATES_TO_LABEL, "value": REQUESTER}], "requested_by": REQUESTER},
        {"labels": [], "requested_by": None},
    ]
    with_escalations(factory, _board(), views)
    assert [view["hand_back_to"] for view in views] == [REQUESTER, REQUESTER, None]
    assert views[0]["escalation"]["escalates_to"] == OWNER
    assert factory.reads == [REQUESTER]


def test_an_ordinary_board_gets_no_escalation() -> None:
    views: list[dict[str, Any]] = [{"labels": [], "requested_by": REQUESTER}]
    with_escalations(_Factory({}), SimpleNamespace(id="p", user_id=OWNER, config={}), views)
    assert "escalation" not in views[0] and "hand_back_to" not in views[0]


def test_workers_hand_requester_only_steps_back_and_never_borrow_identity() -> None:
    role = ROLE_OMNI_GUIDANCE.format(name="Authoring PRs", purpose=DEFAULT_AGENT_PURPOSE)
    assert REQUESTER_STEPS_GUIDANCE in role
    assert "never as the person who asked for it" in REQUESTER_STEPS_GUIDANCE
    assert "Never borrow their identity" in REQUESTER_STEPS_GUIDANCE
    assert "don't ask their Omni" in REQUESTER_STEPS_GUIDANCE
    # Inside the work: the same ticket, a needs-human ask @mentioning the requester.
    assert "ask on the same ticket" in REQUESTER_STEPS_GUIDANCE
    assert "`needs-human`" in REQUESTER_STEPS_GUIDANCE
    assert "the ticket's `hand_back_to`" in REQUESTER_STEPS_GUIDANCE


def test_workers_send_in_the_requesters_name_only_for_their_job() -> None:
    # The job's workers do its items, so they must not stop on every reply the job covers.
    steps = " ".join(REQUESTER_STEPS_GUIDANCE.split())
    assert (
        "If the mandate gives the agent a job for the requester, a message, PR review comment "
        "or calendar reply in their name that the job covers goes out without asking" in steps
    )
    assert (
        "except to a director, VP, Senior Staff or above, or anyone whose level you can't "
        "confirm: draft those on the ticket for their OK." in steps
    )
    assert "PR ready, needs your approval" in REQUESTER_STEPS_GUIDANCE
    # As a sub-task: an ordinary ticket on the Lead, escalating to the requester.
    assert "assigned to the Lead, with `escalates-to` set to the requester" in (
        REQUESTER_STEPS_GUIDANCE
    )
    # Only the Lead may set escalates-to, so other workers ask the Lead to file it.
    assert "otherwise ask the Lead to" in REQUESTER_STEPS_GUIDANCE
    # The agent's own access falling short goes to its Managers instead.
    assert "ask the agent's Managers" in REQUESTER_STEPS_GUIDANCE


def test_a_worker_needing_a_new_sign_in_never_hands_the_person_a_command() -> None:
    role = ROLE_OMNI_GUIDANCE.format(name="Investigator", purpose=DEFAULT_AGENT_PURPOSE)
    rule = role[role.index("- A sign-in your work needs") :]
    rule = rule[: rule.index("\n\n")].lower()
    # A missing workspace login is the worker's own access, reported like any other.
    assert "your own access" in rule
    for banned_ask in ("run a command", "terminal", "find a session", "forward a port"):
        assert banned_ask in rule
    assert "one plain line" in rule
    assert "`sys_databricks_sign_in`" in rule and "the one question it returns" in rule
    # The rule itself carries no shell text a model could copy into the ask.
    for shell_text in ("! ", "`!", "ssh", "-l ", "auth login", "localhost"):
        assert shell_text not in rule


def test_omni_leaves_a_requester_only_step_to_the_person() -> None:
    assert_lives_in("skill:omni-hand-off", "A step only the person can do", "never do it for them")
    assert REQUESTER_STEPS_GUIDANCE not in OMNI_GUIDANCE.format(
        name="Omni", purpose=DEFAULT_AGENT_PURPOSE
    )


def test_a_step_the_request_asked_for_is_not_asked_again() -> None:
    role = ROLE_OMNI_GUIDANCE.format(name="Authoring PRs", purpose=DEFAULT_AGENT_PURPOSE)
    # "Merge it into main locally" in the request is the decision; the worker merges.
    assert '"merge it into main locally", is already decided' in role
    assert "don't ask the person to confirm it again" in role
    # Configured approvals and permission prompts still gate it.
    assert "sign-off rules and permission prompts still apply to it" in role
    # The person is still asked about steps beyond the request or that leave the machine.
    assert "outside the request or one that leaves the machine" in role
    assert "(a push, a pull request, anything sent outside the board)" in role
