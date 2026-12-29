"""An ongoing job lives in the agent's mandate and automations; only a first piece is a task."""

from __future__ import annotations

from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    AUTOMATION_CREATE_TOOL_NAME,
    DESCRIBE_TOOL_NAME,
    MANDATE_TOOL_NAME,
    OMNI_GUIDANCE,
    STANDING_JOB_GUIDANCE,
    TASK_TOOL_NAME,
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _modes() -> str:
    _, _, modes = OMNI_GUIDANCE.partition("### Pick a mode for every request")
    return modes.partition("\n### ")[0]


def _mode(name: str) -> str:
    """The text of one mode's bullet, flattened."""
    modes = _modes()
    start = modes.index(f"- **{name}:**")
    return _flat(modes[start : modes.index("\n- ", start + 1)])


def _section(heading: str, text: str = OMNI_GUIDANCE) -> str:
    _, _, body = text.partition(f"### {heading}\n")
    return _flat(body.partition("\n### ")[0])


def test_taking_on_a_job_is_a_mode_of_its_own_before_hand_off() -> None:
    modes = _modes()
    job = modes.index("- **Taking on a job:**")
    assert modes.index("- **Automations, here:**") < job < modes.index("- **Hand off:**")
    assert job < modes.index("When unsure, hand it off.")
    text = _mode("Taking on a job")
    assert "an ongoing responsibility with no finished state" in text
    assert '"keep my PRs moving"' in text and '"be my on-call bot"' in text
    assert 'even with no "every" or "whenever"' in text


def test_the_job_mode_names_the_real_mandate_automation_and_task_tools() -> None:
    text = _mode("Taking on a job")
    assert 'take it on as "Standing jobs" says' in text
    assert f"`{AUTOMATION_CREATE_TOOL_NAME}`" in text
    # Slack's real events need named channels or senders; a broad sweep is a schedule.
    assert "a `trigger_template` only when the person names the channels or senders" in text
    assert "`posted` in #channels, `dm` from @sender or `group_dm` with @people" in text
    assert "mention" not in text.lower()
    assert (
        'otherwise a weekday `rrule` whose run sweeps the source for new items, as for "look '
        'at my Slack and get done what I need to do"' in text
    )
    assert "start a first pass now through a helper, over about the last week" in text
    standing = _flat(STANDING_JOB_GUIDANCE)
    assert f"`{DESCRIBE_TOOL_NAME}`" in standing and f"`{MANDATE_TOOL_NAME}`" in standing
    assert 'automation and first pass, as "Taking on a job" says' in standing


def test_the_job_itself_is_never_a_task_and_a_clear_one_off_still_is() -> None:
    text = _mode("Taking on a job")
    assert (
        "Record no task for the job itself: each thing a pass finds becomes its own task "
        f"with `{TASK_TOOL_NAME}`." in text
    )
    assert "Don't ask; if it might be a one-off, treat it as a job" in text
    assert "I'm doing a first pass over the last week now." in text
    assert (
        'A clear one-off ("go through today\'s Slack once") is a single task: hand it off.' in text
    )
    standing = _flat(STANDING_JOB_GUIDANCE)
    assert "lives only in your description, mandate and automations, never in a task" in standing
    assert "never sub-tasks of the job" in standing


def test_a_job_keeps_an_existing_description_and_omnis_general_one() -> None:
    standing = _flat(STANDING_JOB_GUIDANCE)
    assert "only when your description is empty or you were made for this job" in standing
    assert "Otherwise leave the description as it is and only add the job" in standing
    assert "The built-in Omni always keeps its general description." in standing


def test_the_persons_own_job_is_not_routed_to_a_new_agent_or_a_hand_off() -> None:
    automations = _mode("Automations, here")
    own_job = automations.index('is "Taking on a job", below, not this.')
    assert own_job < automations.index("Recurring work that needs a process of its own")
    assert '"keep my PRs moving"' in automations[:own_job]
    modes = _flat(_modes())
    assert (
        "When unsure, hand it off. The exception is a request that might be an ongoing job: "
        'take it on as "Taking on a job" says.' in modes
    )


def test_an_editors_job_goes_to_their_preferences() -> None:
    standing = _flat(STANDING_JOB_GUIDANCE)
    assert "save the job in their preferences with `memory_write` instead" in standing
    assert "the mandate part waits for a Manager" in standing


def test_a_new_agent_for_a_job_gets_the_job_in_its_instructions_not_a_task() -> None:
    different = _section("A different kind of work")
    assert "A job you made it for is never a task on either board" in different
    assert f"`description` and `instructions` you pass `{AGENT_CREATE_TOOL_NAME}`" in different
    assert "Hand off only a concrete first piece the request names" in different
    assert "titled as that piece" in different


def test_a_job_for_an_existing_agent_is_an_instruction_not_a_hand_off() -> None:
    others = _section("Other agents")
    assert "is an instruction, not a hand-off" in others
    assert "pass it on as a remark about its work" in others
    assert "record no task for it" in others
    # The receiving agent's side of that path also sets the job's automation up.
    specialist = _section("Another agent's own chat")
    assert 'a job also gets its automation, as "Taking on a job" says' in specialist


def test_a_handed_off_job_goes_in_the_receivers_mandate_and_only_a_piece_is_filed() -> None:
    # Imported here so the other tests here still run against a tree without it.
    from omnigent.omni_agents.hand_offs import _numbers, _their_number
    from omnigent.omni_agents.tools import hand_off_ask

    ask = _flat(hand_off_ask(7))
    assert "File it on your board as one task" in ask
    assert (
        f"If it's an ongoing job rather than a piece of work, add the job to your mandate "
        f"with `{MANDATE_TOOL_NAME}` instead and file only its first concrete piece" in ask
    )
    assert "what later passes find are tasks of their own" in ask
    assert (
        'If it has no concrete first piece, file nothing and reply "T-7: taken on as a job' in ask
    )
    # That reply names only the chat's own number, which its waiting record reads as an
    # acknowledgement with no task of the receiver's.
    reply = ask.split('reply "')[-1].split('"')[0]
    assert reply == "T-7: taken on as a job, no task"
    assert _numbers(reply) == [7] and _their_number(reply, 7, {7}) is None
    others = _section("Other agents")
    assert (
        'if it hands you an ongoing job, take the job on as "Standing jobs" says and record '
        "only its first concrete piece" in others
    )
