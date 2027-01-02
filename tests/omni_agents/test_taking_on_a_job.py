"""An ongoing job lives in the agent's mandate and automations; only a first piece is a task."""

from __future__ import annotations

from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    AUTOMATION_CREATE_TOOL_NAME,
    DESCRIBE_TOOL_NAME,
    MANDATE_TOOL_NAME,
    OMNI_GUIDANCE,
    TASK_TOOL_NAME,
)
from tests._helpers.omni_guidance import always_loaded, assert_lives_in, flat


def _modes() -> str:
    _, _, modes = OMNI_GUIDANCE.partition("### Pick a mode for every request")
    return modes.partition("\n### ")[0]


def _mode(name: str) -> str:
    """The text of one mode's bullet, flattened."""
    modes = _modes()
    start = modes.index(f"- **{name}:**")
    return flat(modes[start : modes.index("\n- ", start + 1)])


def test_taking_on_a_job_is_a_mode_of_its_own_before_hand_off() -> None:
    modes = _modes()
    job = modes.index("- **Taking on a job:**")
    assert modes.index("- **Automation:**") < job < modes.index("- **Hand off:**")
    assert job < modes.index("When unsure, hand it off")
    text = _mode("Taking on a job")
    assert "an ongoing responsibility with no finished state" in text
    assert '"automate my job"' in text
    assert "load the `omni-standing-jobs` skill" in text
    assert_lives_in(
        "skill:omni-standing-jobs", '"be my on-call bot"', 'even with no "every" or "whenever"'
    )


def test_the_job_mode_names_the_real_mandate_automation_and_task_tools() -> None:
    home = "skill:omni-standing-jobs"
    assert_lives_in(
        home,
        'take it on as "Standing jobs" says, below',
        f"`{AUTOMATION_CREATE_TOOL_NAME}`",
        # Real events need named or looked-up targets; a broad sweep is a schedule.
        "a `trigger_template` only for what the person names or the lookup found",
        "`posted` in #channels, `dm` from @sender or `group_dm` with @people, or the services",
        'set up its automations as "Automations for a job" says, below',
        "`FREQ=MINUTELY;INTERVAL=15`",
    )
    assert_lives_in(home, f"`{DESCRIBE_TOOL_NAME}`", f"`{MANDATE_TOOL_NAME}`")
    assert_lives_in(home, 'set up its automations as "Automations for a job" says')
    assert "mention" not in _mode("Taking on a job").lower()


def test_the_job_itself_is_never_a_task_and_a_clear_one_off_still_is() -> None:
    assert_lives_in(
        "skill:omni-standing-jobs",
        "Don't ask; if it might be a one-off, treat it as a job",
        'A clear one-off ("go through today\'s Slack once") is a single task: hand it off.',
        "lives only in your description, mandate and automations, never in a task",
        "Record no task for the job itself",
    )
    assert f"`{TASK_TOOL_NAME}`" not in _mode("Taking on a job")


def test_the_job_does_the_work_one_task_per_item_and_reports_only_when_asked() -> None:
    assert_lives_in(
        "skill:omni-standing-jobs",
        "the job does the work, and each new item gets its own task",
        "Each new item the job finds becomes its own task, titled as that item, "
        "and its workers do it",
        "Don't wait to be asked for each item.",
        "Report-only is for when the person asks for no tasks",
        "Then a short line as each step starts",
        "if the automations can't be set up, stop there and don't do the job by hand",
    )


def test_a_job_sends_as_the_person_within_only_the_limits_they_set() -> None:
    assert_lives_in(
        "skill:omni-standing-jobs",
        "Inside the job, send in the person's name on your own (a message, a PR review comment "
        "but not an approval, or a calendar reply).",
        "Only the person limits who you send to or what: their words when they gave the job, "
        "their preferences and the mandate.",
        "Where they set no limit, send it; don't add a draft-first step or ask them about one.",
        "Other outside writes, such as pushes, merges and approvals on a service, still wait",
        "unless they approved that write for this job when they gave it.",
    )


def test_automate_my_job_takes_the_whole_job_path() -> None:
    routing = flat(always_loaded())
    assert 'such as "automate my job": load the `omni-standing-jobs` skill' in routing
    assert_lives_in(
        "skill:omni-standing-jobs",
        '"automate my job and do all my work"',
        "Taking on someone's whole job means every automation below, the first pass now, and a "
        "task for each item found.",
        "No weekday or business-hours limit unless the person asks for one.",
        "run each new automation once with `sys_scheduled_task_run`",
    )


def test_a_job_keeps_an_existing_description_and_omnis_general_one() -> None:
    assert_lives_in(
        "skill:omni-standing-jobs",
        "only when your description is empty or you were made for this job",
        "Otherwise leave the description as it is and only add the job",
        "The built-in Omni always keeps its general description.",
    )


def test_the_persons_own_job_is_not_routed_to_a_new_agent_or_a_hand_off() -> None:
    automation = _mode("Automation")
    assert "Recurring work that needs a process of its own" not in _mode("Taking on a job")
    assert_lives_in(
        "skill:omni-automations",
        "Recurring work that needs a process of its own",
        '"keep my PRs moving"',
    )
    assert "load the `omni-standing-jobs` skill" not in automation
    assert_lives_in(
        "skill:omni-hand-off",
        "When unsure, hand it off. The exception is a request that might be an ongoing job: "
        "take it on (load the `omni-standing-jobs` skill).",
    )


def test_an_editors_job_goes_to_their_preferences() -> None:
    assert_lives_in(
        "skill:omni-standing-jobs",
        "save the job in their preferences with `memory_write` instead",
        "the mandate part waits for a Manager and offer to ask one",
    )


def test_a_new_agent_for_a_job_gets_the_job_in_its_instructions_not_a_task() -> None:
    assert_lives_in(
        "skill:omni-new-agent",
        "A job you made it for is never a task on either board",
        f"`description` and `instructions` you pass `{AGENT_CREATE_TOOL_NAME}`",
        "Hand off only a concrete first piece the request names",
        "titled as that piece",
    )


def test_a_job_for_an_existing_agent_is_an_instruction_not_a_hand_off() -> None:
    assert_lives_in(
        "skill:omni-hand-off",
        "is an instruction, not a hand-off",
        "pass it on as a remark about its work",
        "record no task for it",
    )
    # The receiving agent's side of that path also sets the job's automation up.
    assert_lives_in(
        "skill:omni-agent-chats",
        "a job also gets its automation, as the `omni-standing-jobs` skill says",
    )


def test_a_handed_off_job_goes_in_the_receivers_mandate_and_only_a_piece_is_filed() -> None:
    # Imported here so the other tests here still run against a tree without it.
    from omnigent.omni_agents.hand_offs import _numbers, _their_number
    from omnigent.omni_agents.tools import hand_off_ask

    ask = flat(hand_off_ask(7))
    assert "File it on your board as one task" in ask
    assert (
        f"If it's an ongoing job rather than a piece of work, add the job to your mandate "
        f"with `{MANDATE_TOOL_NAME}` instead and file only its first concrete piece" in ask
    )
    assert "each new item it finds then becomes its own task, which its workers do" in ask
    assert "Report-only only when the person asks." in ask
    assert (
        "In a job, send in the person's name yourself, unless their words, preferences or "
        "your mandate limit it." in ask
    )
    assert "Outside a job, nothing is sent as the person." in ask
    assert "Other outside writes wait for their OK" in ask
    assert (
        'If it has no concrete first piece, file nothing and reply "T-7: taken on as a job' in ask
    )
    # A question for the person goes on the receiver's task, where their Tasks page shows it.
    assert "ask on it with `needs-human`, not only here" in ask
    # That reply names only the chat's own number, which its waiting record reads as an
    # acknowledgement with no task of the receiver's.
    reply = ask.split('reply "')[-1].split('"')[0]
    assert reply == "T-7: taken on as a job, no task"
    assert _numbers(reply) == [7] and _their_number(reply, 7, {7}) is None
    assert_lives_in(
        "skill:omni-hand-off",
        "if it hands you an ongoing job, take the job on (load the `omni-standing-jobs` skill) "
        "and record only its first concrete piece",
    )


def test_a_job_looks_the_person_up_in_its_source_before_asking_or_scoping() -> None:
    """A job whose source has tools, such as on-call with PagerDuty, starts from who the
    person is there instead of asking what the source already shows."""
    home = "skill:omni-standing-jobs"
    assert_lives_in(
        home,
        "First, look the person up in the job's own source when you have tools for it",
        "not their items: open items come from the first pass",
        "Look for that source's tools before deciding it isn't connected",
        "Aim that source's watch at what you found; the other automations below stay as they are",
        "set up the rest anyway and ask at most one question",
        "never ask what the lookup shows",
        "leading with what the lookup found when there was one",
        "(`pagerduty` `triggered` with those services as `scope`)",
    )
    # A new agent made for incidents scopes its watch the same way.
    assert_lives_in(
        "skill:omni-new-agent", "scoped to the services a lookup of the owner there finds"
    )


def test_an_asked_for_check_of_connected_sources_is_the_sweep_and_still_files_tasks() -> None:
    assert_lives_in(
        "skill:omni-automations",
        "A schedule that checks the person's connected sources for new work that needs them "
        "is the sweep, not a digest",
        'named "Find work from connected sources"',
        "no other automation for it",
        "even when they ask only to read and report back",
        'A summary of a source ("every morning, summarize my calendar") stays a digest.',
    )
    assert_lives_in(
        "skill:omni-standing-jobs",
        "An asked-for check of the person's connected sources is this sweep too, named "
        "exactly that, at the interval they gave.",
        "Call `omni_sources_check` first unless you already have this turn, and pass as "
        "`mcp_services` each MCP service id in the `via` of a source it lists as connected, "
        "so its runs can read them.",
        "limit only writes outside the app, never tasks on your own board",
    )
