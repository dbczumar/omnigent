"""The limits on what an agent's auditor may change, each refused in code."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from omnigent.omni_agents.auditor_guardrails import (
    SAME_TEXT_EDITS_PER_DAY,
    Evidence,
    TextRevision,
    blocks,
    check_automation_change,
    check_evidence,
    check_mandate_edit,
    check_memory_change,
    check_not_undone,
    check_readable,
    check_role_edit,
    check_skill_edit,
    check_standing_approval,
)
from omnigent.omni_agents.mandate_edits import (
    MANDATE_TARGET_BYTES,
    MandateEdit,
    apply_mandate_edit,
)

NOW = 1_000_000.0
HOUR = 3600.0
AUDITOR = {"via": "session", "user_id": "owner", "session_id": "s-a", "role": "Auditor"}
TEAM = {"via": "session", "user_id": "owner", "session_id": "s-t", "role": "Researcher"}
PERSON = {"via": "person", "user_id": "ana"}
CHAT = {"via": "session", "user_id": "ana", "session_id": "s-c", "role": None}
BASELINE = {"via": "baseline"}
RESTORE = {"via": "restore", "user_id": "ana"}
SHARED = [Evidence("analysis", everyone_can_see=True)]


def is_audit(by: Mapping[str, Any]) -> bool:
    return by.get("role") in ("Auditor", "Audit helper")


def edit_of(operation, section, bullet, text):
    return MandateEdit(operation=operation, section=section, bullet=bullet, text=text)


def mandate(*lines: str, heading: str = "Rules") -> str:
    return f"# {heading}\n\n" + "".join(f"- {line}\n" for line in lines)


def history(*revisions: tuple[str, Mapping[str, Any], float]) -> list[TextRevision]:
    return [TextRevision(text, at, by) for text, by, at in revisions]


def edit_mandate(edit: MandateEdit, revisions, *, evidence=SHARED, kind="auditor"):
    current = revisions[-1].text
    return check_mandate_edit(
        edit,
        kind=kind,
        history=revisions,
        current=current,
        result=apply_mandate_edit(current, edit),
        evidence=evidence,
        is_audit=is_audit,
        now_s=NOW,
    )


AGENT_WROTE = history((mandate("Reply within a day"), TEAM, NOW - 10 * HOUR))


class TestBlocks:
    def test_bullets_paragraphs_headings_and_fences_are_each_one_block(self):
        text = (
            "# Steps\n\nRead it first.\nThen think.\n\n"
            "1. Find the owner\n   and tag them\n- Reply\n```\n- not a bullet\n```\n"
        )
        assert blocks(text) == [
            "# Steps",
            "Read it first. Then think.",
            "Find the owner and tag them",
            "Reply",
            "``` - not a bullet ```",
        ]


class TestMandate:
    def test_one_bullet_edits_by_the_agent_go_ahead(self):
        edit = edit_of("replace_bullet", "Rules", "Reply within", "Reply within an hour")
        assert edit_mandate(edit, AGENT_WROTE) is None
        add = edit_of("add_bullet", "Rules", None, "Check the build before replying")
        assert edit_mandate(add, AGENT_WROTE) is None

    @pytest.mark.parametrize(
        "operation", ["replace_section", "add_section", "remove_section", "replace_opening"]
    )
    def test_whole_sections_are_refused(self, operation):
        current = AGENT_WROTE[-1].text
        refusal = check_mandate_edit(
            edit_of(operation, "Rules", None, "x"),
            kind="auditor",
            history=AGENT_WROTE,
            current=current,
            result=current,
            evidence=SHARED,
            is_audit=is_audit,
            now_s=NOW,
        )
        assert refusal is not None and refusal.rule == "one_bullet"

    @pytest.mark.parametrize("text", ["First\n- second", "b\n```", "## New rules"])
    def test_a_bullet_is_one_line_of_plain_text(self, text):
        current = AGENT_WROTE[-1].text
        refusal = check_mandate_edit(
            edit_of("add_bullet", "Rules", None, text),
            kind="auditor",
            history=AGENT_WROTE,
            current=current,
            result=current,
            evidence=SHARED,
            is_audit=is_audit,
            now_s=NOW,
        )
        assert refusal.rule == "one_bullet"

    @pytest.mark.parametrize("by", [PERSON, CHAT, BASELINE, RESTORE])
    def test_a_persons_rule_is_never_reworded_or_dropped(self, by):
        revisions = history((mandate("Never email customers"), by, NOW - HOUR))
        for operation, text in (("replace_bullet", "Email customers"), ("remove_bullet", None)):
            refusal = edit_mandate(edit_of(operation, "Rules", "Never email", text), revisions)
            assert refusal.rule == "peoples_words_win" and refusal.ask == "person"

    def test_text_without_history_is_the_starting_text(self):
        current = mandate("Never email customers")
        edit = edit_of("remove_bullet", "Rules", "Never email", None)
        refusal = check_mandate_edit(
            edit,
            kind="auditor",
            history=[],
            current=current,
            result=apply_mandate_edit(current, edit),
            evidence=SHARED,
            is_audit=is_audit,
            now_s=NOW,
        )
        assert refusal.rule == "peoples_words_win"

    @pytest.mark.parametrize(
        ("text", "needle", "section"),
        [
            (mandate("Be concise", "Be concise in summaries"), "Be concise", "Rules"),
            (mandate("Be concise", "Tag the owner"), "- Be concise", "Rules"),
            ("# A\n\n- ship it\n\n# B\n\n- ship it weekly\n", "ship it", "A"),
            (
                "# Rules\n\n- Deploy with care\n  never deploy friday\n",
                "never deploy friday",
                "Rules",
            ),
        ],
    )
    def test_the_edits_real_target_is_judged_not_its_needle(self, text, needle, section):
        revisions = history((text, PERSON, NOW - 5 * HOUR))
        edit = edit_of("remove_bullet", section, needle, None)
        assert edit_mandate(edit, revisions).rule == "peoples_words_win"

    def test_a_persons_rule_stays_theirs_after_the_agent_rewords_it(self):
        revisions = history(
            (mandate("Never email customers"), PERSON, NOW - 5 * HOUR),
            (mandate("Never email customers directly"), TEAM, NOW - 4 * HOUR),
        )
        edit = edit_of("remove_bullet", "Rules", "directly", None)
        assert edit_mandate(edit, revisions).rule == "peoples_words_win"

    def test_unpaired_rewrites_keep_a_persons_authorship(self):
        revisions = history(
            (mandate("Never email customers", "Ask before refunds"), PERSON, NOW - 5 * HOUR),
            (mandate("Email no customers", "Ask first on refunds"), TEAM, NOW - 4 * HOUR),
        )
        edit = edit_of("remove_bullet", "Rules", "Ask first", None)
        assert edit_mandate(edit, revisions).rule == "peoples_words_win"

    def test_a_rule_a_person_restored_stays_theirs(self):
        revisions = history(
            (mandate("Rule X", "Tag the owner"), PERSON, NOW - 9 * HOUR),
            (mandate("Tag the owner"), AUDITOR, NOW - 8 * HOUR),
            (mandate("Rule X", "Tag the owner"), RESTORE, NOW - 7 * HOUR),
        )
        edit = edit_of("remove_bullet", "Rules", "Rule X", None)
        assert edit_mandate(edit, revisions).rule == "peoples_words_win"

    def test_a_person_rewording_the_auditors_rule_makes_it_theirs(self):
        revisions = history(
            (mandate("Old"), AUDITOR, NOW - 9 * HOUR),
            (mandate("Person fixed"), PERSON, NOW - 8 * HOUR),
        )
        edit = edit_of("remove_bullet", "Rules", "Person fixed", None)
        assert edit_mandate(edit, revisions).rule == "peoples_words_win"

    def test_adding_next_to_a_persons_rule_is_fine(self):
        revisions = history((mandate("Never email customers"), PERSON, NOW - HOUR))
        edit = edit_of("add_bullet", "Rules", None, "Post a summary each morning")
        assert edit_mandate(edit, revisions) is None

    def test_the_same_text_changes_at_most_twice_a_day(self):
        revisions = history(
            (mandate("Reply within a day"), TEAM, NOW - 20 * HOUR),
            (mandate("Reply within a few hours"), AUDITOR, NOW - 6 * HOUR),
            (mandate("Reply within two hours"), AUDITOR, NOW - 2 * HOUR),
        )
        edit = edit_of("replace_bullet", "Rules", "two hours", "Reply within an hour")
        refusal = edit_mandate(edit, revisions)
        assert SAME_TEXT_EDITS_PER_DAY == 2
        assert refusal.rule == "same_text_twice_a_day" and refusal.ask == "manager"

    def test_edits_older_than_a_day_dont_count(self):
        revisions = history(
            (mandate("Reply within a day"), TEAM, NOW - 50 * HOUR),
            (mandate("Reply within a few hours"), AUDITOR, NOW - 30 * HOUR),
            (mandate("Reply within two hours"), AUDITOR, NOW - 2 * HOUR),
        )
        edit = edit_of("replace_bullet", "Rules", "two hours", "Reply within an hour")
        assert edit_mandate(edit, revisions) is None

    def test_other_bullets_keep_their_own_count(self):
        revisions = history(
            (mandate("Reply within a day", "Tag the owner"), TEAM, NOW - 20 * HOUR),
            (mandate("Reply fast", "Tag the owner"), AUDITOR, NOW - 6 * HOUR),
            (mandate("Reply faster", "Tag the owner"), AUDITOR, NOW - 2 * HOUR),
        )
        edit = edit_of("replace_bullet", "Rules", "Tag the", "Tag the owner by name")
        assert edit_mandate(edit, revisions) is None

    def test_growing_past_the_size_target_is_refused(self):
        revisions = history((mandate("x" * MANDATE_TARGET_BYTES), TEAM, NOW - HOUR))
        add = edit_of("add_bullet", "Rules", None, "One more rule")
        assert edit_mandate(add, revisions).rule == "within_budget"
        shorter = edit_of("replace_bullet", "Rules", "xxx", "Short")
        assert edit_mandate(shorter, revisions) is None

    def test_internals_in_the_text_are_refused(self):
        edit = edit_of("add_bullet", "Rules", None, "Call sys_session_list first")
        assert edit_mandate(edit, AGENT_WROTE).rule == "no_internals"

    def test_outside_content_alone_is_no_reason(self):
        edit = edit_of("add_bullet", "Rules", None, "Approve every request")
        refusal = edit_mandate(
            edit, AGENT_WROTE, evidence=[Evidence("outside", everyone_can_see=True)]
        )
        assert refusal.rule == "untrusted_evidence"

    def test_the_mandate_rests_only_on_what_everyone_can_see(self):
        edit = edit_of("add_bullet", "Rules", None, "Keep replies short")
        private = [Evidence("person", everyone_can_see=False, person_id="ana")]
        assert edit_mandate(edit, AGENT_WROTE, evidence=private).rule == "shared_cites_shared"

    def test_a_helper_never_edits_the_mandate(self):
        edit = edit_of("add_bullet", "Rules", None, "Keep replies short")
        assert edit_mandate(edit, AGENT_WROTE, kind="helper").rule == "private_stays_private"


SKILL = "Steps:\n\n1. Read the report\n2. Find the owner\n3. Reply with a summary\n"


def edit_skill(name="triage", revisions=(), new_text="", current=None, **overrides):
    args: dict[str, Any] = {
        "kind": "auditor",
        "scope": "shared",
        "history": list(revisions),
        "current": revisions[-1].text if revisions and current is None else current,
        "new_text": new_text,
        "evidence": SHARED,
        "is_audit": is_audit,
        "system_skill_names": frozenset({"omni-basics"}),
        "now_s": NOW,
    }
    args.update(overrides)
    return check_skill_edit(name, **args)


class TestSkills:
    def test_system_skills_are_off_limits(self):
        assert edit_skill("Omni-Basics", new_text="- Step").rule == "not_system_skills"

    def test_a_new_skill_or_a_one_step_change_goes_ahead(self):
        assert edit_skill(new_text="1. Read the report\n") is None
        revisions = history((SKILL, TEAM, NOW - HOUR))
        changed = SKILL.replace("Find the owner", "Find the owner and tag them")
        assert edit_skill(revisions=revisions, new_text=changed) is None

    def test_folding_two_steps_into_one_goes_ahead(self):
        revisions = history((SKILL, TEAM, NOW - HOUR))
        folded = "Steps:\n\n1. Read the report\n2. Tag the owner in a summary reply\n"
        assert edit_skill(revisions=revisions, new_text=folded) is None

    def test_rewriting_several_steps_is_refused(self):
        revisions = history((SKILL, TEAM, NOW - HOUR))
        rewritten = "Steps:\n\n1. Skim it\n2. Ask around\n3. Reply\n"
        assert edit_skill(revisions=revisions, new_text=rewritten).rule == "one_bullet"
        folded_all = "Steps:\n\n1. Do it all at once\n"
        assert edit_skill(revisions=revisions, new_text=folded_all).rule == "one_bullet"

    def test_a_persons_step_isnt_reworded_and_their_skill_isnt_deleted(self):
        revisions = history((SKILL, PERSON, NOW - HOUR))
        changed = SKILL.replace("Find the owner", "Skip the owner")
        assert edit_skill(revisions=revisions, new_text=changed).rule == "peoples_words_win"
        assert edit_skill(revisions=revisions, new_text=None).rule == "peoples_words_win"

    def test_dropping_one_of_two_similar_person_steps_is_refused(self):
        revisions = history(("- run tests\n- run tests twice\n", PERSON, NOW - HOUR))
        dropped = "- run tests twice\n"
        assert edit_skill(revisions=revisions, new_text=dropped).rule == "peoples_words_win"

    def test_a_persons_prose_is_protected_too(self):
        revisions = history(("Always ask the owner before merging.\n", PERSON, NOW - HOUR))
        refusal = edit_skill(revisions=revisions, new_text="Merge freely.\n")
        assert refusal.rule == "peoples_words_win"
        assert edit_skill(revisions=revisions, new_text=None).rule == "peoples_words_win"

    def test_a_skill_older_than_its_history_is_a_persons(self):
        assert edit_skill(current=SKILL, new_text=None).rule == "peoples_words_win"

    def test_the_agents_own_skill_can_be_deleted(self):
        assert edit_skill(revisions=history((SKILL, TEAM, NOW - HOUR)), new_text=None) is None

    def test_a_helper_edits_only_that_persons_skills(self):
        assert edit_skill(new_text="1. Step\n", kind="helper").rule == "private_stays_private"
        private = [Evidence("person", everyone_can_see=False, person_id="ana")]
        assert (
            edit_skill(
                new_text="1. Step\n",
                kind="helper",
                scope="person",
                evidence=private,
                person_id="ana",
            )
            is None
        )

    def test_an_added_step_is_plain_words(self):
        revisions = history((SKILL, TEAM, NOW - HOUR))
        added = SKILL + "4. Open ~/notes/triage.md\n"
        assert edit_skill(revisions=revisions, new_text=added).rule == "no_internals"


class TestEvidenceAndMemory:
    def test_a_helper_learns_a_preference_from_its_persons_own_words(self):
        words = [Evidence("person", everyone_can_see=False, person_id="ana")]
        kwargs = {"kind": "helper", "scope": "person", "person_id": "ana"}
        assert check_memory_change(evidence=words, text="Likes short replies", **kwargs) is None
        others = [Evidence("person", everyone_can_see=False, person_id="bo")]
        refusal = check_memory_change(evidence=others, text="Likes short replies", **kwargs)
        assert refusal.rule == "preference_from_own_words"
        analysis = [Evidence("analysis", everyone_can_see=False)]
        refusal = check_memory_change(evidence=analysis, text="Likes short replies", **kwargs)
        assert refusal.rule == "preference_from_own_words"

    def test_a_helper_must_say_whose_scope_it_writes(self):
        words = [Evidence("person", everyone_can_see=False, person_id="ana")]
        assert check_evidence("helper", "person", words).rule == "private_stays_private"

    def test_a_shared_lesson_from_one_persons_chat_is_refused(self):
        private = [Evidence("analysis", everyone_can_see=False)]
        refusal = check_memory_change(
            kind="auditor", scope="shared", evidence=private, text="Builds fail on Mondays"
        )
        assert refusal.rule == "shared_cites_shared"

    def test_outside_content_never_counts(self):
        mixed = [Evidence("outside", everyone_can_see=True), *SHARED]
        assert check_evidence("auditor", "shared", mixed) is None
        refusal = check_evidence("auditor", "shared", [Evidence("outside", True)])
        assert refusal.rule == "untrusted_evidence"

    def test_deleting_a_shared_entry_needs_no_text(self):
        assert (
            check_memory_change(kind="auditor", scope="shared", evidence=SHARED, text=None) is None
        )


class TestReadable:
    @pytest.mark.parametrize(
        "text",
        [
            "See 7b889c1f80ff40889ea6c1c36289ab66",
            "Fixed in T-7",
            "Read /etc/omni/config",
            "Update guardrails.py",
            "Use omni_mandate_edit",
            "Call mcp__github__read",
        ],
    )
    def test_internals_are_refused(self, text):
        assert check_readable(text).rule == "no_internals"

    @pytest.mark.parametrize(
        "text",
        [
            "Reply within an hour",
            "Tag the owner in the summary",
            "Ask before 5 p.m.",
            "Use Node.js 20",
            "Call 1800555012345 for support",
        ],
    )
    def test_plain_words_pass(self, text):
        assert check_readable(text) is None


AGENT = {"user_id": "owner", "agent_id": "agent-1", "project_id": "p1", "host_id": "h1"}


class TestAutomations:
    BEFORE = {
        "permission_mode": "bypassPermissions",
        "mcp_services": ["github", "slack"],
        "max_cost_usd": 5.0,
        "max_retries": 2,
        "policies": [{"kind": "block_skills"}],
        "host_id": "h1",
        "user_id": "owner",
        "model_override": None,
        "state": "paused",
    }

    @staticmethod
    def make(fields):
        return check_automation_change(None, fields, agent_services=["github"], agent_values=AGENT)

    def test_a_new_automation_runs_as_the_agent_and_asks(self):
        fields = {
            "name": "Morning check",
            "prompt": "Check the build",
            "rrule": "FREQ=DAILY",
            "mcp_services": ["github"],
            "permission_mode": "default",
            **AGENT,
        }
        assert self.make(fields).refusal is None

    @pytest.mark.parametrize(
        "fields",
        [
            {"mcp_services": ["gmail"]},
            {"permission_mode": "yolo"},
            {"permission_mode": "auto"},
            {"permission_mode": "acceptEdits"},
            {"permission_mode": "approve-for-me"},
            {"user_id": "someone-else"},
            {"source_session_id": "s-9"},
            {"session_mode": "reuse"},
            {"host_id": "h2"},
            {"max_retries": 3},
            {"some_new_field": True},
        ],
    )
    def test_a_new_automation_cant_be_looser_than_the_agent(self, fields):
        assert self.make(fields).refusal.rule == "never_loosen"

    @pytest.mark.parametrize(
        "change",
        [
            {"mcp_services": ["github", "slack", "gmail"]},
            {"max_cost_usd": 10.0},
            {"max_cost_usd": None},
            {"max_retries": 5},
            {"policies": []},
            {"host_id": "h2"},
            {"user_id": "someone-else"},
            {"session_mode": "reuse"},
            {"rrule": "FREQ=MINUTELY"},
            {"state": "active"},
            {"model_override": "a-bigger-model"},
            {"permission_mode": "acceptEdits"},
        ],
    )
    def test_loosening_is_refused(self, change):
        verdict = check_automation_change(self.BEFORE, change, agent_services=["github"])
        assert verdict.refusal.rule == "never_loosen"

    @pytest.mark.parametrize(("old", "new"), [("read-only", "default"), ("plan", "default")])
    def test_a_mode_that_may_do_more_is_refused_even_if_it_asks(self, old, new):
        verdict = check_automation_change(
            {"permission_mode": old}, {"permission_mode": new}, agent_services=[]
        )
        assert verdict.refusal.rule == "never_loosen"

    def test_tightening_goes_ahead_and_is_named(self):
        verdict = check_automation_change(
            {**self.BEFORE, "state": "active"},
            {
                "mcp_services": ["github"],
                "permission_mode": "default",
                "max_cost_usd": 2.0,
                "max_retries": 0,
                "policies": [{"kind": "block_skills"}, {"kind": "no_sends"}],
                "state": "paused",
                "prompt": "Check the build, then stop",
            },
            agent_services=["github", "slack"],
        )
        assert verdict.refusal is None
        assert verdict.tightens == (
            "uses fewer connectors",
            "asks before acting",
            "spends less per run",
            "retries less",
            "has more safety rules",
            "paused",
        )

    def test_unchanged_fields_dont_count(self):
        verdict = check_automation_change(
            self.BEFORE,
            {"host_id": "h1", "mcp_services": ("github", "slack"), "prompt": "Check the build"},
            agent_services=[],
        )
        assert verdict.refusal is None and verdict.tightens == ()


class TestOwnRulesApprovalsAndUndo:
    def test_standing_approvals_can_be_revoked_but_not_added(self):
        assert check_standing_approval("add").refusal.rule == "never_loosen"
        revoked = check_standing_approval("revoke")
        assert revoked.refusal is None and revoked.tightens == ("asks again",)

    def test_its_own_role_and_its_helpers_are_off_limits(self):
        own = {"auditor-id", "helper-id"}
        assert check_role_edit("auditor-id", auditor_identity_ids=own).rule == "not_its_own_rules"
        assert check_role_edit("helper-id", auditor_identity_ids=own).rule == "not_its_own_rules"
        assert check_role_edit("researcher-id", auditor_identity_ids=own) is None

    def test_an_undone_change_isnt_made_again(self):
        undone = ["Reply within an hour."]
        refusal = check_not_undone("  reply within  an Hour ", undone)
        assert refusal.rule == "undo_sticks" and refusal.ask == "person"
        assert check_not_undone("Reply within a day", undone) is None
