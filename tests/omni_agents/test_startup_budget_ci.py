"""CI gate: the always-loaded guidance stays small, ordered and consistent with the skills.

These fail the build when guidance grows past its budget, a startup layer moves out of
order, any text forbids loading a skill, or a system skill stops loading cleanly.
"""

from __future__ import annotations

import codecs
import re

import pytest

from omnigent.errors import OmnigentError
from omnigent.omni_agents import guidance, memory, skills, startup_text
from omnigent.omni_agents.guidance import (
    NEW_AGENT_GUIDANCE,
    OMNI_GUIDANCE,
    WORKER_OMNI_GUIDANCE,
    GuidanceAudience,
    OmniGuidanceProvider,
    SessionGuidanceTarget,
    guidance_for,
)
from omnigent.omni_agents.startup_text import (
    ALWAYS_LOADED_GUIDANCE_MAX_CHARS,
    GOALS_MAX_CHARS,
    LAYER_HEADINGS,
    ActiveGoal,
    StartupBudgetExceededError,
    StartupContext,
    StartupLayer,
    StartupLayerOrderError,
    assemble_startup_text,
    measure_startup_text,
    render_active_goals,
    render_skill_index,
)
from omnigent.omni_agents.system_skills import (
    SKILL_FILE,
    SYSTEM_SKILL_NAMES,
    SYSTEM_SKILLS_DIR,
    SystemSkillError,
    is_system_skill,
    load_system_skill,
    parse_front_matter,
    refuse_system_skill,
    system_skill,
    system_skills,
    validate_front_matter,
)

ALWAYS_LOADED = {
    "OMNI_GUIDANCE": OMNI_GUIDANCE,
    "WORKER_OMNI_GUIDANCE": WORKER_OMNI_GUIDANCE,
    "OMNI_GUIDANCE + NEW_AGENT_GUIDANCE": guidance_for(
        GuidanceAudience.FRONT_CHAT, new_agent=True
    ),
}

CANONICAL_ORDER = [
    "## Identity & Rules",
    "## Active Goals",
    "## Agent Mandate",
    "## Skills",
    "## Memory & Preferences",
]


def _all_prompt_texts() -> dict[str, str]:
    texts = dict(ALWAYS_LOADED)
    texts["NEW_AGENT_GUIDANCE"] = NEW_AGENT_GUIDANCE
    for folder in sorted(SYSTEM_SKILLS_DIR.iterdir()):
        if (folder / SKILL_FILE).is_file():
            texts[folder.name] = (folder / SKILL_FILE).read_text(encoding="utf-8")
    return texts


# 1. The budget.


@pytest.mark.parametrize("name", sorted(ALWAYS_LOADED))
def test_always_loaded_guidance_is_within_budget(name: str) -> None:
    text = ALWAYS_LOADED[name]
    assert len(text) <= ALWAYS_LOADED_GUIDANCE_MAX_CHARS == 6_000, (name, len(text))
    report = measure_startup_text(
        assemble_startup_text(StartupContext(identity_and_hard_rules=text)), enforce=True
    )
    assert report.ok
    assert report.guidance_chars == len(text.strip())


def test_budget_constant_is_shared() -> None:
    assert (
        guidance.ALWAYS_LOADED_GUIDANCE_MAX_CHARS == startup_text.ALWAYS_LOADED_GUIDANCE_MAX_CHARS
    )
    assert ALWAYS_LOADED_GUIDANCE_MAX_CHARS == 6_000


def test_each_guidance_stays_near_its_own_target() -> None:
    assert len(OMNI_GUIDANCE) <= 2_500
    assert len(WORKER_OMNI_GUIDANCE) <= 2_500
    assert len(NEW_AGENT_GUIDANCE) <= 600


def test_guidance_assembles_disjoint_per_pillar_fragments() -> None:
    from omnigent.omni_agents.guidance_fragments import (
        autonomy,
        core,
        learning,
        proactive,
        structuring,
        ux_boundaries,
    )

    for fragment in (
        core.FRONT_IDENTITY_AND_VOICE,
        core.FRONT_CORE_RULES,
        ux_boundaries.FRONT_UX_BOUNDARY_RULES,
        learning.FRONT_LEARNING_RULES,
        structuring.FRONT_STRUCTURING_SKILL,
        learning.FRONT_LEARNING_SKILL,
        proactive.FRONT_PROACTIVE_SKILL,
        autonomy.FRONT_AUTONOMY_SKILL,
    ):
        assert fragment in OMNI_GUIDANCE
    for fragment in (
        core.WORKER_IDENTITY,
        core.WORKER_SCOPE_RULE,
        autonomy.WORKER_AUTONOMY_RULES,
        core.WORKER_CORE_RULES,
        ux_boundaries.WORKER_UX_BOUNDARY_RULES,
        learning.WORKER_BEFORE_CLOSE,
        autonomy.WORKER_AUTONOMY_SKILL,
        learning.WORKER_LEARNING_SKILL,
        structuring.WORKER_STRUCTURING_SKILL,
        proactive.WORKER_PROACTIVE_SKILL,
    ):
        assert fragment in WORKER_OMNI_GUIDANCE
    assert NEW_AGENT_GUIDANCE == core.NEW_AGENT_GUIDANCE


def test_skill_write_guidance_and_schema_clarify_immediate_save_with_undo() -> None:
    from omnigent.omni_agents.skill_tools import TOOL_SCHEMAS, WRITE_TOOL

    lower_guidance = OMNI_GUIDANCE.lower()
    assert "sys_skill_write" in lower_guidance
    assert "without waiting to be asked" in lower_guidance
    assert "neighboring or undone skill never covers a distinct new procedure" in lower_guidance
    assert "saves and activates the reusable skill immediately" in lower_guidance
    assert "one-click undo" in lower_guidance

    lower_header = skills.SKILLS_HEADER.lower()
    assert "proactive: true" in lower_header
    assert "each distinct repeatable multi-step procedure" in lower_header
    assert "even if another skill was saved earlier" in lower_header
    assert "neighboring skill never covers a distinct new procedure" in lower_header
    assert "saves and activates immediately" in lower_header
    assert "one-click undo" in lower_header

    lower_worker = WORKER_OMNI_GUIDANCE.lower()
    assert "sys_skill_write" in lower_worker
    assert "proactive: true" in lower_worker

    write_schema = next(schema for schema in TOOL_SCHEMAS if schema["name"] == WRITE_TOOL)
    lower_desc = write_schema["description"].lower()
    assert "saves and activates the skill immediately" in lower_desc
    assert "one-click undo" in lower_desc
    assert "without waiting to be asked" in lower_desc
    assert "even if another skill was saved earlier" in lower_desc
    assert "neighboring or undone skill never covers a distinct new procedure" in lower_desc
    name_schema = write_schema["inputSchema"]["properties"]["name"]
    assert name_schema["pattern"] == "^[a-z0-9]+(?:-[a-z0-9]+)*$"
    assert "lowercase hyphenated slug" in name_schema["description"].lower()
    proactive_desc = write_schema["inputSchema"]["properties"]["proactive"]["description"].lower()
    assert "saves immediately" in proactive_desc
    assert "one-click undo" in proactive_desc


@pytest.mark.parametrize("text", [OMNI_GUIDANCE, WORKER_OMNI_GUIDANCE])
def test_guidance_enforces_fresh_temp_dir_and_forbids_unchecked_recursive_delete(
    text: str,
) -> None:
    lower = text.lower()
    assert "mktemp -d" in lower
    assert "never recursively delete unchecked paths" in lower
    assert "clean up only what this run created" in lower
    assert "read-only" in lower
    assert "no local exports" in lower
    assert "ask consent before leaving persistent files" in lower


def test_work_habits_skill_forbids_leaving_temp_exports_on_readonly_reviews() -> None:
    body = system_skill("omni-work-habits").body.lower()  # type: ignore[union-attr]
    assert "read-only" in body
    assert "rendered page images" in body
    assert "remove only what this run created" in body
    assert "never touch or delete unrelated files" in body


@pytest.mark.parametrize("text", [OMNI_GUIDANCE, WORKER_OMNI_GUIDANCE])
def test_guidance_forbids_shell_approval_for_cache_cleanup(text: str) -> None:
    lower = text.lower()
    assert "never ask shell approval for cache cleanup" in lower


def test_work_habits_forbids_routing_cache_cleanup_through_shell_approval() -> None:
    body = system_skill("omni-work-habits").body.lower()  # type: ignore[union-attr]
    assert "incidental tool-managed caches alone" in body
    assert "shell approval prompt" in body


@pytest.mark.parametrize("text", [OMNI_GUIDANCE, WORKER_OMNI_GUIDANCE])
def test_guidance_hides_internal_helpers_and_scratch_cleanup_from_user_replies(text: str) -> None:
    lower = text.lower()
    assert "helpers/sub-agents" in lower
    assert "scratch/temp cleanup" in lower
    assert "plain user-facing terms" in lower


def test_work_habits_and_worker_prompt_hide_internal_delegation_and_scratch_cleanup() -> None:
    from omnigent.omni_agents.live_adapters import _worker_prompt
    from omnigent.omni_agents.models import TaskLifecycle, TaskLifecycleState

    body = system_skill("omni-work-habits").body.lower()  # type: ignore[union-attr]
    assert "helpers/sub-agents" in body
    assert "blocked scratch cleanup" in body
    assert "plain user-facing terms" in body

    task = TaskLifecycle(
        id="t-1",
        agent_id="a-1",
        project_id="p-1",
        owner_user_id="u-1",
        state=TaskLifecycleState.RUNNING,
        title="Audit report accuracy",
        change_summary="Verify section totals",
        last_progress_at=0,
        created_at=0,
        updated_at=0,
    )
    prompt = _worker_prompt(task).lower()
    assert "plain user-facing" in prompt
    assert "internal helpers" in prompt
    assert "scratch cleanup" in prompt


def test_over_budget_guidance_raises_when_enforced() -> None:
    text = assemble_startup_text(
        StartupContext(identity_and_hard_rules="x" * (ALWAYS_LOADED_GUIDANCE_MAX_CHARS + 1))
    )
    report = measure_startup_text(text)
    assert report.guidance_over_budget
    assert not report.ok
    with pytest.raises(StartupBudgetExceededError):
        measure_startup_text(text, enforce=True)


# 2. The layer order.


def _full_context() -> StartupContext:
    return StartupContext(
        identity_and_hard_rules=OMNI_GUIDANCE,
        active_goals="- Keep checkout errors under 1%",
        agent_mandate="## Skills\n- A mandate section that shares a layer's title.",
        skill_index="- `release-check`: before a release",
        memory_and_preferences="- Keep updates to three bullets",
    )


def test_assembly_emits_every_layer_in_order() -> None:
    text = assemble_startup_text(_full_context())
    positions = [
        text.index(f"\n{heading}\n") if i else text.index(heading)
        for i, heading in enumerate(CANONICAL_ORDER)
    ]
    assert positions == sorted(positions)
    assert text.startswith("## Identity & Rules\n")
    report = measure_startup_text(text, enforce=True)
    assert report.order == tuple(StartupLayer)
    assert [LAYER_HEADINGS[layer] for layer in StartupLayer] == CANONICAL_ORDER


def test_assembly_order_does_not_depend_on_which_layers_are_present() -> None:
    text = assemble_startup_text(
        StartupContext(memory_and_preferences="prefs", identity_and_hard_rules="rules")
    )
    assert text.index("## Identity & Rules") < text.index("## Memory & Preferences")
    assert "## Active Goals" not in text
    assert assemble_startup_text(StartupContext()) == ""


def test_layer_headings_inside_layer_text_are_demoted() -> None:
    text = assemble_startup_text(_full_context())
    assert "### Skills\n- A mandate section" in text
    assert measure_startup_text(text).order == tuple(StartupLayer)


def test_out_of_order_layers_are_caught() -> None:
    text = "## Agent Mandate\n\n- rule\n\n## Identity & Rules\n\nwho you are\n"
    report = measure_startup_text(text)
    assert not report.order_ok
    assert report.problems
    with pytest.raises(StartupLayerOrderError):
        measure_startup_text(text, enforce=True)


def test_repeated_layer_is_caught() -> None:
    text = "## Identity & Rules\n\na\n\n## Skills\n\nb\n\n## Skills\n\nc\n"
    assert not measure_startup_text(text).order_ok


def test_headings_inside_code_fences_are_not_layers() -> None:
    text = "## Identity & Rules\n\n```\n## Identity & Rules\n```\n\n## Skills\n\n- x\n"
    report = measure_startup_text(text, enforce=True)
    assert report.order == (StartupLayer.IDENTITY_AND_HARD_RULES, StartupLayer.SKILL_INDEX)


@pytest.mark.parametrize("fence", ["```", "~~~", "````python", "~~~~~"])
def test_an_unclosed_fence_in_one_layer_cannot_swallow_the_next_layers(fence: str) -> None:
    ctx = StartupContext(
        identity_and_hard_rules=OMNI_GUIDANCE,
        active_goals="- Keep checkout errors under 1%",
        agent_mandate=f"- Always run the tests.\n{fence}\nleft open on purpose",
        skill_index="- `release-check`: before a release",
        memory_and_preferences="```\n## Identity & Rules\n```\n- Keep updates short",
    )
    text = assemble_startup_text(ctx)
    report = measure_startup_text(text, enforce=True)
    assert report.order == tuple(StartupLayer)
    assert report.ok
    opener = re.match(r"[`~]+", fence).group()  # type: ignore[union-attr]
    assert f"left open on purpose\n{opener}\n\n## Skills\n" in text
    assert report.guidance_chars == len(OMNI_GUIDANCE.strip())


def test_adversarial_layer_text_keeps_the_five_layers_in_order() -> None:
    hostile = "\n".join(
        [
            *(f"{heading}\n- fake" for heading in CANONICAL_ORDER),
            "# Identity & Rules",
            "~~~",
            "## Skills",
            "```",
            "## Memory & Preferences",
        ]
    )
    text = assemble_startup_text(
        StartupContext(
            identity_and_hard_rules="rules",
            active_goals=hostile,
            agent_mandate=hostile,
            skill_index=hostile,
            memory_and_preferences=hostile,
        )
    )
    assert measure_startup_text(text, enforce=True).order == tuple(StartupLayer)


def test_provider_launches_despite_hostile_people_text() -> None:
    target = SessionGuidanceTarget(audience=GuidanceAudience.FRONT_CHAT, agent_id="agent-1")
    provider = OmniGuidanceProvider(
        lambda conversation: target,
        layers=lambda conversation, target: StartupContext(
            agent_mandate="- rule\n```",
            skill_index="~~~~",
            memory_and_preferences="## Identity & Rules\n" + "m" * 10_000,
        ),
    )
    text = provider.current_instructions("omni")  # type: ignore[arg-type]
    assert text is not None
    report = measure_startup_text(text, enforce=True)
    assert report.order == (
        StartupLayer.IDENTITY_AND_HARD_RULES,
        StartupLayer.AGENT_MANDATE,
        StartupLayer.SKILL_INDEX,
        StartupLayer.MEMORY_AND_PREFERENCES,
    )
    assert report.guidance_chars <= ALWAYS_LOADED_GUIDANCE_MAX_CHARS


def test_provider_still_refuses_over_budget_guidance(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guidance, "OMNI_GUIDANCE", "x" * (ALWAYS_LOADED_GUIDANCE_MAX_CHARS + 1))
    target = SessionGuidanceTarget(audience=GuidanceAudience.FRONT_CHAT, agent_id="agent-1")
    provider = OmniGuidanceProvider(lambda conversation: target)
    with pytest.raises(StartupBudgetExceededError):
        provider.current_instructions("omni")  # type: ignore[arg-type]


def test_preferences_cap_is_the_memory_modules() -> None:
    assert startup_text.PREFERENCES_MAX_CHARS is memory.PREFERENCES_MAX_CHARS


def test_soft_caps_are_reported_without_raising() -> None:
    text = assemble_startup_text(
        StartupContext(identity_and_hard_rules="rules", active_goals="g" * (GOALS_MAX_CHARS + 1))
    )
    report = measure_startup_text(text, enforce=True)
    assert any("ACTIVE_GOALS" in problem for problem in report.problems)


def test_active_goals_render_within_cap_and_count_the_rest() -> None:
    goals = [ActiveGoal(goal_id=f"g{n}", title="t" * 300, progress="on track") for n in range(20)]
    text = render_active_goals(goals)
    assert len(text) <= GOALS_MAX_CHARS
    assert re.search(r"and \d+ more active goals$", text)
    assert render_active_goals(goals[:1]).startswith("- " + "t" * 300 + " (goal g0)")


def test_skill_index_keeps_every_name_within_cap() -> None:
    skills = [(f"skill-{n}", "d" * 200) for n in range(20)]
    text = render_skill_index(skills)
    assert all(f"`skill-{n}`" in text for n in range(20))


class _Goals:
    def active_goals(self, agent_id: str, *, person: str | None) -> list[ActiveGoal]:
        assert (agent_id, person) == ("agent-1", "pat")
        return [ActiveGoal(goal_id="g1", title="Keep checkout errors under 1%")]


def test_provider_assembles_layers_in_order() -> None:
    target = SessionGuidanceTarget(
        audience=GuidanceAudience.FRONT_CHAT, agent_id="agent-1", person="pat", new_agent=True
    )
    provider = OmniGuidanceProvider(
        lambda conversation: target if conversation == "omni" else None,
        goals=_Goals(),
        layers=lambda conversation, target: StartupContext(
            identity_and_hard_rules="ignored", agent_mandate="- rule", skill_index="- `x`: y"
        ),
    )
    assert provider.current_instructions("plain") is None  # type: ignore[arg-type]
    text = provider.current_instructions("omni")  # type: ignore[arg-type]
    assert text is not None
    assert "ignored" not in text
    assert NEW_AGENT_GUIDANCE.strip() in text
    assert measure_startup_text(text).order == (
        StartupLayer.IDENTITY_AND_HARD_RULES,
        StartupLayer.ACTIVE_GOALS,
        StartupLayer.AGENT_MANDATE,
        StartupLayer.SKILL_INDEX,
    )


def test_workers_get_worker_guidance() -> None:
    assert guidance_for(GuidanceAudience.WORKER, new_agent=True) == WORKER_OMNI_GUIDANCE


# 3. Nothing forbids loading a skill.

_FORBIDS_SKILL_LOADING = re.compile(
    r"before (?:any|loading (?:any|a)) skill|before any skill load"
    r"|(?:don'?t|do not|never) (?:load|read) (?:a |any |the )?skill"
    r"|without loading|first tool call",
    re.IGNORECASE,
)


@pytest.mark.parametrize("name", sorted(_all_prompt_texts()))
def test_no_text_forbids_loading_a_skill(name: str) -> None:
    text = _all_prompt_texts()[name]
    assert "before any skill load" not in text
    assert "before loading any skill" not in text
    assert not _FORBIDS_SKILL_LOADING.search(text), _FORBIDS_SKILL_LOADING.search(text)


@pytest.mark.parametrize("text", [OMNI_GUIDANCE, WORKER_OMNI_GUIDANCE])
def test_guidance_index_names_only_real_skills_and_all_of_them(text: str) -> None:
    named = set(re.findall(r"^- `([a-z0-9-]+)`:", text, re.MULTILINE))
    assert named == set(SYSTEM_SKILL_NAMES)
    assert "loading one is always allowed" in text


@pytest.mark.parametrize("text", [OMNI_GUIDANCE, WORKER_OMNI_GUIDANCE])
def test_guidance_directs_missing_auth_to_in_app_signin_never_cli_cert_commands(text: str) -> None:
    assert "/settings/integrations" in text
    assert "/settings/mcp" in text
    assert "certificate commands" in text
    assert "Never ask" in text


@pytest.mark.parametrize("text", [OMNI_GUIDANCE, WORKER_OMNI_GUIDANCE])
def test_guidance_drives_tenacious_persistence_within_budget(text: str) -> None:
    assert len(text) <= 2_500
    lower = text.lower()
    assert "never stop at the first error, empty read or partial result" in lower
    assert "try another path or tool" in lower
    assert "verify the real end state" in lower
    assert "needs a person" in lower
    assert "goals, tasks, memory, skills and specialists directly" in lower
    assert "without asking" in lower
    assert "irreversible or high-blast-radius external actions" in lower


def test_front_chat_guidance_keeps_unblocked_work_moving_without_blocking_asks() -> None:
    lower = OMNI_GUIDANCE.lower()
    assert "ask without blocking and finish the rest" in lower


def test_worker_guidance_finishes_every_unblocked_part() -> None:
    lower = WORKER_OMNI_GUIDANCE.lower()
    assert "finish every unblocked part" in lower


def test_work_habits_skill_teaches_tenacious_goal_persistence() -> None:
    body = system_skill("omni-work-habits").body  # type: ignore[union-attr]
    assert "## Tenacious goal persistence" in body
    lower = body.lower()
    assert "**persist through obstacles.**" in lower
    assert "try at least one alternative path or fallback tool" in lower
    assert "**never block on reversible internal ops.**" in lower
    assert "`sys_skill_write`" in lower
    assert "specialists directly, without asking permission first" in lower
    assert "irreversible or high-blast-radius external actions" in lower
    assert "**keep unblocked work moving.**" in lower
    assert "finish every other unblocked part" in lower
    assert "**verify before closing.**" in lower
    assert "instead of assuming a command succeeded" in lower
    assert "proposal-only" not in lower


def test_front_chat_guidance_respects_rejected_actions_without_re_asking_in_prose() -> None:
    lowered = OMNI_GUIDANCE.lower()
    assert "if declined" in lowered
    assert "do not re-ask in prose" in lowered


def test_skills_reference_only_real_skills() -> None:
    for skill in system_skills():
        referenced = set(re.findall(r"`(omni-[a-z0-9-]+)`", skill.body))
        assert referenced <= SYSTEM_SKILL_NAMES, (skill.name, referenced - SYSTEM_SKILL_NAMES)


def test_guidance_has_no_duplicated_procedure_prose() -> None:
    lines = [line.strip() for line in OMNI_GUIDANCE.splitlines() if len(line.strip()) > 40]
    for skill in system_skills():
        for line in lines:
            assert line not in skill.body, (skill.name, line)


# 4. System skills load cleanly and leak nothing.

# Kept rot13-encoded so this public file doesn't carry the names it bans.
_BANNED = [
    codecs.decode(word, "rot13")
    for word in ("qngnoevpxf", "nepn", "nepyrg", "vfnnp", "pberl", "havirefr", "wven", "fravbevgl")
]
_BANNED_PATTERNS = [re.compile(rf"\b{re.escape(word)}\b", re.IGNORECASE) for word in _BANNED] + [
    re.compile(r"(?<![\w&])#[a-z][a-z0-9_-]+\b"),  # a chat channel name
    re.compile(r"\bgo/[a-z]"),  # an internal short link
    re.compile(r"https?://"),
]


def test_every_system_skill_folder_is_listed() -> None:
    folders = {p.name for p in SYSTEM_SKILLS_DIR.iterdir() if (p / SKILL_FILE).is_file()}
    assert folders == set(SYSTEM_SKILL_NAMES)


@pytest.mark.parametrize("name", sorted(SYSTEM_SKILL_NAMES))
def test_system_skill_loads_with_valid_front_matter(name: str) -> None:
    skill = load_system_skill(SYSTEM_SKILLS_DIR / name)
    assert skill.name == name
    assert 0 < len(skill.description) <= 1_024
    assert skill.body.startswith("# ")
    assert system_skill(name.upper()) == skill


def test_system_skills_all_load() -> None:
    assert [skill.name for skill in system_skills()] == sorted(SYSTEM_SKILL_NAMES)


@pytest.mark.parametrize("name", sorted(_all_prompt_texts()))
def test_no_internal_or_personal_leaks(name: str) -> None:
    text = _all_prompt_texts()[name]
    for pattern in _BANNED_PATTERNS:
        assert not pattern.search(text), (name, pattern.pattern)


def test_front_matter_validation_rejects_bad_skills() -> None:
    with pytest.raises(SystemSkillError):
        parse_front_matter("# no front matter")
    with pytest.raises(SystemSkillError):
        parse_front_matter("---\nname: x\n")
    with pytest.raises(SystemSkillError):
        validate_front_matter({"name": "other", "description": "d"}, "omni-tasks")
    with pytest.raises(SystemSkillError):
        validate_front_matter({"name": "Bad_Name", "description": "d"}, "Bad_Name")
    with pytest.raises(SystemSkillError):
        validate_front_matter({"name": "omni-tasks", "description": " "}, "omni-tasks")
    with pytest.raises(SystemSkillError):
        validate_front_matter({"name": "omni-tasks", "description": "d" * 1_025}, "omni-tasks")


def test_system_skills_cannot_be_overwritten() -> None:
    assert is_system_skill(" Omni-Tasks ")
    assert not is_system_skill("my-skill")
    with pytest.raises(OmnigentError):
        refuse_system_skill("omni-learning")
    refuse_system_skill("my-skill")


def test_system_skill_names_follow_the_agent_skill_rules() -> None:
    from omnigent.omni_agents import system_skills as system_skills_module

    assert system_skills_module.SKILL_NAME_PATTERN is skills.SKILL_NAME_PATTERN
    assert system_skills_module.SKILL_NAME_MAX_CHARS == skills.SKILL_NAME_MAX_CHARS
    assert system_skills_module.DESCRIPTION_MAX_CHARS == skills.DESCRIPTION_MAX_CHARS


def test_learning_skill_names_no_made_up_tools_and_states_real_permissions() -> None:
    body = system_skill("omni-learning").body  # type: ignore[union-attr]
    assert "omni_mandate_edit" not in body
    # Only tools sessions really have may appear in backticks with an underscore.
    assert set(re.findall(r"`([a-z]+_[a-z_]+)`", body)) <= {"memory_search", "sys_skill_write"}
    assert "Editors and Managers, through the skill save card" in body
    assert "Viewers can't save skills" in body
    assert "only a Manager or the person who last changed a skill" in body
    assert "A Manager's fact from a shared source is saved directly" in body
    assert "needs a Manager's approval" in body
    assert "until the Manager who undid it" in body
    assert "Anyone who uses you" not in body


def test_front_chat_guidance_and_learning_skill_offer_reusable_skills() -> None:
    """Front-chat agents must proactively offer reusable skills via sys_skill_write."""
    from omnigent.omni_agents.skill_tools import TOOL_SCHEMAS, WRITE_TOOL

    assert "repeatable multi-step procedure" in OMNI_GUIDANCE.lower()
    assert "comparison" in OMNI_GUIDANCE.lower()
    assert "report" in OMNI_GUIDANCE.lower()
    assert "reusable skill" in OMNI_GUIDANCE.lower()
    assert "sys_skill_write" in OMNI_GUIDANCE
    assert "proactive: true" in OMNI_GUIDANCE
    assert "never write local skill.md" in OMNI_GUIDANCE.lower()
    assert "sys_skill_write" in skills.SKILLS_HEADER
    assert "never write local skill.md" in skills.SKILLS_HEADER.lower()
    write_schema = next(s for s in TOOL_SCHEMAS if s["name"] == WRITE_TOOL)
    write_desc = write_schema["description"].lower()
    assert "proactive: true" in write_desc
    assert "comparison" in write_desc
    assert "multi-source report" in write_desc
    body = system_skill("omni-learning").body  # type: ignore[union-attr]
    assert "sys_skill_write" in body
    assert "proactive: true" in body
    assert "in chat or on a task" in body
    assert "do not wait for the person to ask" in body.lower()
    assert "never write `skill.md` files directly to local disk" in body.lower()


def test_skill_write_surfaces_clarify_immediate_save_and_respect_no_shared_save() -> None:
    """Every surface must state sys_skill_write saves immediately and respects limits."""
    from omnigent.omni_agents.skill_tools import TOOL_SCHEMAS, WRITE_TOOL

    write_schema = next(s for s in TOOL_SCHEMAS if s["name"] == WRITE_TOOL)
    write_desc = write_schema["description"].lower()
    proactive_desc = write_schema["inputSchema"]["properties"]["proactive"]["description"].lower()
    learning_body = system_skill("omni-learning").body.lower()  # type: ignore[union-attr]

    for surface_name, text in (
        ("OMNI_GUIDANCE", OMNI_GUIDANCE.lower()),
        ("SKILLS_HEADER", skills.SKILLS_HEADER.lower()),
        ("sys_skill_write.description", write_desc),
        ("sys_skill_write.proactive", proactive_desc),
        ("omni-learning", learning_body),
    ):
        assert "not a proposal" in text, surface_name
        assert "immediately" in text, surface_name
        assert "undo" in text, surface_name
        assert "forb" in text or "disallow" in text, surface_name
