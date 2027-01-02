"""Tests for mission sizing and task metadata helpers."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnigent.omni_agents.mission_sizing import (
    MissionFormFactor,
    MissionProbeEvidence,
    ProposedSubtask,
    SizingOutcome,
    assess_mission_sizing,
    validate_distinct_subtasks,
    validate_task_title_not_copying_ask,
)
from omnigent.omni_agents.task_metadata import (
    ArtifactKind,
    CuratedDeliverable,
    DeliverableKind,
    TaskPriority,
    TaskSourceKind,
    TaskSourceLink,
    curate_task_deliverables,
    days_until_target_date,
    is_target_date_overdue,
    parse_target_date,
    priority_sort_key,
)

VAGUE_ASK = "Look into why our export job keeps getting slower and help us figure out what to do"
SHORT_ASK = "Rename the config key"


def _evidence(
    *,
    investigated: bool = True,
    workstream_count: int = 1,
    estimated_steps: int = 1,
    ongoing_horizon: bool = False,
    ambiguity_reason: str | None = None,
    default_guess: str | None = None,
) -> MissionProbeEvidence:
    return MissionProbeEvidence(
        investigated=investigated,
        sources_checked=("https://example.com/runbook",) if investigated else (),
        workstream_count=workstream_count,
        estimated_steps=estimated_steps,
        ongoing_horizon=ongoing_horizon,
        ambiguity_reason=ambiguity_reason,
        default_guess=default_guess,
    )


# --- Mission sizing: form factor selection -------------------------------------------


def test_small_bounded_work_is_inline() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK, proposed_title="Rename config key", evidence=_evidence()
    )
    assert decision.outcome is SizingOutcome.SIZED
    assert decision.form_factor is MissionFormFactor.INLINE
    assert decision.recommended_title == "Rename config key"
    assert decision.subtasks == ()
    assert decision.clarification_question is None


def test_three_estimated_steps_is_background_task() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(estimated_steps=3),
    )
    assert decision.form_factor is MissionFormFactor.BACKGROUND_TASK


def test_two_workstreams_is_background_task() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(workstream_count=2),
    )
    assert decision.form_factor is MissionFormFactor.BACKGROUND_TASK


def test_two_subtasks_is_background_task() -> None:
    subtasks = (
        ProposedSubtask(title="Update reader", scope="reader module"),
        ProposedSubtask(title="Update writer", scope="writer module"),
    )
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(),
        subtasks=subtasks,
    )
    assert decision.form_factor is MissionFormFactor.BACKGROUND_TASK
    assert decision.subtasks == subtasks


def test_three_workstreams_is_long_running_project() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(workstream_count=3),
    )
    assert decision.form_factor is MissionFormFactor.LONG_RUNNING_PROJECT


def test_ongoing_horizon_is_long_running_project_even_for_one_step() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(ongoing_horizon=True),
    )
    assert decision.form_factor is MissionFormFactor.LONG_RUNNING_PROJECT


def test_long_running_takes_precedence_over_background_signals() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(workstream_count=3, estimated_steps=10),
    )
    assert decision.form_factor is MissionFormFactor.LONG_RUNNING_PROJECT


# --- Dig-in-first rule ----------------------------------------------------------------


def test_vague_ask_without_investigation_is_rejected() -> None:
    with pytest.raises(ValueError, match="Investigate"):
        assess_mission_sizing(
            VAGUE_ASK,
            proposed_title="Speed up export job",
            evidence=_evidence(investigated=False),
        )


def test_long_ask_without_investigation_is_rejected() -> None:
    long_ask = "x" * 41
    with pytest.raises(ValueError, match="Investigate"):
        assess_mission_sizing(
            long_ask,
            proposed_title="Some outcome",
            evidence=_evidence(investigated=False),
        )


def test_short_ask_without_investigation_is_sized() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(investigated=False),
    )
    assert decision.outcome is SizingOutcome.SIZED


def test_ambiguity_before_investigation_is_rejected() -> None:
    with pytest.raises(ValueError, match="Investigate"):
        assess_mission_sizing(
            SHORT_ASK,
            proposed_title="Rename config key",
            evidence=_evidence(
                investigated=False,
                ambiguity_reason="two config keys match",
                default_guess="rename the newer key",
            ),
        )


def test_ambiguity_returns_one_line_clarification_with_default_guess() -> None:
    decision = assess_mission_sizing(
        VAGUE_ASK,
        proposed_title="Speed up export job",
        evidence=_evidence(
            ambiguity_reason="the export job has two retry paths",
            default_guess="tune the nightly retry path",
        ),
    )
    assert decision.outcome is SizingOutcome.NEEDS_CLARIFICATION
    question = decision.clarification_question
    assert question is not None
    assert "\n" not in question
    assert len(question) <= 200
    assert "tune the nightly retry path" in question
    assert "two retry paths" in decision.rationale
    assert decision.subtasks == ()


def test_ambiguity_question_is_one_line_even_with_multiline_inputs() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(
            ambiguity_reason="first line\nsecond line",
            default_guess="keep\nthe old key",
        ),
    )
    question = decision.clarification_question
    assert question is not None
    assert "\n" not in question
    assert "keep the old key" in question


def test_ambiguity_question_truncates_reason_but_keeps_guess() -> None:
    long_reason = "the scope is unclear " * 20
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(
            ambiguity_reason=long_reason,
            default_guess="rename only the staging key",
        ),
    )
    question = decision.clarification_question
    assert question is not None
    assert len(question) <= 200
    assert "rename only the staging key" in question


def test_overlong_default_guess_is_truncated_to_one_line_question() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(
            ambiguity_reason="unclear",
            default_guess="g" * 250,
        ),
    )
    question = decision.clarification_question
    assert question is not None
    assert len(question) <= 200
    assert "\n" not in question
    assert question.startswith("Clarify: unclear. Default if you don't answer: ggg")
    assert question.endswith("...")


def test_overlong_default_guess_keeps_reason_and_ends_cleanly() -> None:
    long_reason = "the scope is unclear " * 20
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(ambiguity_reason=long_reason, default_guess="h" * 250),
    )
    question = decision.clarification_question
    assert question is not None
    assert len(question) <= 200
    assert "the scope is unclear" in question
    assert "Default if you don't answer: " in question


def test_ambiguity_without_default_guess_still_one_line() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(ambiguity_reason="no target named"),
    )
    assert decision.outcome is SizingOutcome.NEEDS_CLARIFICATION
    assert decision.clarification_question is not None
    assert "\n" not in decision.clarification_question
    assert "Reply with the outcome you want." in decision.clarification_question


def test_blank_ambiguity_reason_is_ignored() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(ambiguity_reason="   "),
    )
    assert decision.outcome is SizingOutcome.SIZED


def test_evidence_rejects_negative_counts() -> None:
    with pytest.raises(ValueError, match="workstream_count"):
        _evidence(workstream_count=-1)
    with pytest.raises(ValueError, match="estimated_steps"):
        _evidence(estimated_steps=-1)


def test_evidence_rejects_sources_without_investigation() -> None:
    with pytest.raises(ValueError, match="sources_checked"):
        MissionProbeEvidence(
            investigated=False,
            sources_checked=("https://example.com/x",),
            workstream_count=1,
            estimated_steps=1,
            ongoing_horizon=False,
        )


# --- Title validation -----------------------------------------------------------------


def test_title_is_stripped() -> None:
    assert (
        validate_task_title_not_copying_ask("  Audit retry logic  ", VAGUE_ASK)
        == "Audit retry logic"
    )


@pytest.mark.parametrize("title", ["", "   ", "\t\n"])
def test_empty_title_is_rejected(title: str) -> None:
    with pytest.raises(ValueError, match="empty"):
        validate_task_title_not_copying_ask(title, SHORT_ASK)


def test_verbatim_copy_of_vague_ask_is_rejected() -> None:
    with pytest.raises(ValueError, match="verbatim"):
        validate_task_title_not_copying_ask(VAGUE_ASK, VAGUE_ASK)


def test_verbatim_copy_is_rejected_after_case_and_punctuation_normalization() -> None:
    mangled = VAGUE_ASK.upper().replace(" ", "  ").replace("OUR", "OUR,")
    with pytest.raises(ValueError, match="verbatim"):
        validate_task_title_not_copying_ask(mangled, VAGUE_ASK)


def test_long_ask_copied_verbatim_is_rejected() -> None:
    long_ask = "Migrate the billing exports from the legacy bucket layout to the new layout"
    assert len(long_ask) > 40
    with pytest.raises(ValueError, match="verbatim"):
        validate_task_title_not_copying_ask(long_ask, long_ask)


def test_short_concrete_ask_may_be_used_as_title() -> None:
    assert validate_task_title_not_copying_ask("Rename config key", SHORT_ASK) == (
        "Rename config key"
    )


@pytest.mark.parametrize(
    "title",
    [
        "You are a senior data engineer who owns the pipeline",
        "Act as a release manager for the team",
        "Your responsibilities include triaging alerts",
        "You are an SRE",
    ],
)
def test_job_description_boilerplate_is_rejected(title: str) -> None:
    with pytest.raises(ValueError, match="job description"):
        validate_task_title_not_copying_ask(title, SHORT_ASK)


def test_job_description_boilerplate_is_case_insensitive() -> None:
    with pytest.raises(ValueError, match="job description"):
        validate_task_title_not_copying_ask("ACT AS A reviewer", SHORT_ASK)


def test_sizing_rejects_title_copying_vague_ask() -> None:
    with pytest.raises(ValueError, match="verbatim"):
        assess_mission_sizing(
            VAGUE_ASK,
            proposed_title=VAGUE_ASK,
            evidence=_evidence(),
        )


# --- Subtask validation ---------------------------------------------------------------


def test_lone_subtask_restating_parent_is_rejected() -> None:
    with pytest.raises(ValueError, match="lone subtask"):
        validate_distinct_subtasks(
            "Audit the export job retries",
            (ProposedSubtask(title="Audit export job retries", scope="same"),),
        )


def test_lone_partial_subtask_is_accepted_when_it_covers_little_of_parent() -> None:
    subtask = ProposedSubtask(title="Write report", scope="the summary table only")
    result = validate_distinct_subtasks("Write the quarterly sales report", (subtask,))
    assert result == (subtask,)


def test_lone_subtask_covering_most_of_parent_is_rejected() -> None:
    with pytest.raises(ValueError, match="lone subtask"):
        validate_distinct_subtasks(
            "Audit the export job retries",
            (ProposedSubtask(title="Audit export job retries now", scope="same"),),
        )


def test_lone_subtask_with_distinct_title_is_accepted() -> None:
    subtask = ProposedSubtask(title="Check vendor rate card", scope="finance sheet")
    result = validate_distinct_subtasks("Audit the export job retries", (subtask,))
    assert result == (subtask,)


def test_restating_check_applies_only_to_lone_subtask() -> None:
    subtasks = (
        ProposedSubtask(title="Audit export job retries", scope="a"),
        ProposedSubtask(title="Document retry policy", scope="b"),
    )
    result = validate_distinct_subtasks("Audit the export job retries", subtasks)
    assert result == subtasks


def test_duplicate_subtask_titles_are_rejected() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        validate_distinct_subtasks(
            "Parent outcome",
            (
                ProposedSubtask(title="Update docs", scope="a"),
                ProposedSubtask(title="update   DOCS!", scope="b"),
            ),
        )


def test_empty_subtask_title_is_rejected() -> None:
    with pytest.raises(ValueError, match="empty"):
        validate_distinct_subtasks(
            "Parent outcome",
            (
                ProposedSubtask(title="First thing", scope="a"),
                ProposedSubtask(title="  ", scope="b"),
            ),
        )


def test_sizing_rejects_restated_lone_subtask() -> None:
    with pytest.raises(ValueError, match="lone subtask"):
        assess_mission_sizing(
            SHORT_ASK,
            proposed_title="Rename config key",
            evidence=_evidence(),
            subtasks=(ProposedSubtask(title="Rename config key", scope="same"),),
        )


# --- Source attribution ---------------------------------------------------------------


def test_source_link_accepts_https_and_strips_label() -> None:
    link = TaskSourceLink(
        kind=TaskSourceKind.GITHUB_PR,
        label="  Example PR  ",
        url="https://example.com/org/repo/pull/1",
        external_id="1",
    )
    assert link.label == "Example PR"
    assert link.url == "https://example.com/org/repo/pull/1"


def test_source_link_accepts_http_without_url() -> None:
    link = TaskSourceLink(kind=TaskSourceKind.CHAT, label="Chat thread")
    assert link.url is None
    assert link.external_id is None


def test_blank_external_id_becomes_none() -> None:
    link = TaskSourceLink(kind=TaskSourceKind.OTHER, label="Note", external_id="   ")
    assert link.external_id is None


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "file:///etc/passwd",
        "data:text/html,<script>alert(1)</script>",
        "ftp://example.com/file",
        "https://",
        "https:///path-only",
        "//example.com/no-scheme",
        "https://example.com/with space",
        "https://example.com/new\nline",
    ],
)
def test_source_link_rejects_unsafe_or_malformed_urls(url: str) -> None:
    with pytest.raises(ValueError):
        TaskSourceLink(kind=TaskSourceKind.DOC, label="Doc", url=url)


def test_source_link_rejects_empty_and_overlong_labels() -> None:
    with pytest.raises(ValueError, match="label"):
        TaskSourceLink(kind=TaskSourceKind.DOC, label="   ")
    with pytest.raises(ValueError, match="label"):
        TaskSourceLink(kind=TaskSourceKind.DOC, label="x" * 201)
    TaskSourceLink(kind=TaskSourceKind.DOC, label="x" * 200)


def test_source_link_round_trips_through_dict() -> None:
    link = TaskSourceLink(
        kind=TaskSourceKind.PAGERDUTY,
        label="Incident 42",
        url="https://example.com/incidents/42",
        external_id="PD42",
    )
    data = link.to_dict()
    assert data == {
        "kind": "pagerduty",
        "label": "Incident 42",
        "url": "https://example.com/incidents/42",
        "external_id": "PD42",
    }
    assert TaskSourceLink.from_dict(data) == link


def test_source_link_from_dict_rejects_unknown_kind_and_bad_types() -> None:
    with pytest.raises(ValueError):
        TaskSourceLink.from_dict({"kind": "not-a-kind", "label": "x"})
    with pytest.raises(ValueError, match="label"):
        TaskSourceLink.from_dict({"kind": "chat", "label": 5})
    with pytest.raises(ValueError, match="url"):
        TaskSourceLink.from_dict({"kind": "chat", "label": "x", "url": 5})


def test_source_link_from_dict_still_validates_url() -> None:
    with pytest.raises(ValueError, match="scheme"):
        TaskSourceLink.from_dict({"kind": "doc", "label": "x", "url": "javascript:alert(1)"})


# --- Scratch artifacts and curation ---------------------------------------------------


def test_curation_filters_on_the_declared_artifact_kind_not_the_path() -> None:
    items = [
        CuratedDeliverable(
            title="Design doc",
            path_or_url="docs/design.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.SCRATCH,
        ),
        CuratedDeliverable(
            title="Run log the user asked for",
            path_or_url="/tmp/scratch/run.log",
            kind=DeliverableKind.REPORT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        ),
        CuratedDeliverable(
            title="Latency dashboard",
            path_or_url="https://example.com/dash/latency",
            kind=DeliverableKind.DASHBOARD,
            artifact_kind=ArtifactKind.DELIVERABLE,
            summary="p99 by region",
        ),
    ]
    curated = curate_task_deliverables(items)
    assert [item.title for item in curated] == ["Run log the user asked for", "Latency dashboard"]
    assert curated[1].summary == "p99 by region"


def test_curation_deduplicates_by_normalized_path_preserving_order() -> None:
    items = [
        CuratedDeliverable(
            title="Doc A",
            path_or_url="docs/a.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        ),
        CuratedDeliverable(
            title="Doc B",
            path_or_url="docs/b.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        ),
        CuratedDeliverable(
            title="Doc A again",
            path_or_url="  docs\\a.md  ",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        ),
        CuratedDeliverable(
            title="Doc B again",
            path_or_url="docs/b.md/",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        ),
    ]
    curated = curate_task_deliverables(items)
    assert [item.title for item in curated] == ["Doc A", "Doc B"]


def test_curation_caps_at_max_items() -> None:
    items = [
        CuratedDeliverable(
            title=f"Doc {i}",
            path_or_url=f"docs/{i}.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        )
        for i in range(5)
    ]
    curated = curate_task_deliverables(items, max_items=2)
    assert [item.title for item in curated] == ["Doc 0", "Doc 1"]
    assert curate_task_deliverables(items, max_items=0) == ()


def test_curation_cap_counts_only_kept_items() -> None:
    items = [
        CuratedDeliverable(
            title="Scratch",
            path_or_url="docs/a.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.SCRATCH,
        ),
        CuratedDeliverable(
            title="Real",
            path_or_url="docs/real.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        ),
    ]
    curated = curate_task_deliverables(items, max_items=1)
    assert [item.title for item in curated] == ["Real"]


def test_curation_rejects_negative_cap() -> None:
    with pytest.raises(ValueError, match="max_items"):
        curate_task_deliverables((), max_items=-1)


def test_deliverable_rejects_blank_fields_and_round_trips() -> None:
    with pytest.raises(ValueError, match="title"):
        CuratedDeliverable(
            title=" ",
            path_or_url="docs/a.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        )
    with pytest.raises(ValueError, match="path_or_url"):
        CuratedDeliverable(
            title="A",
            path_or_url=" ",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        )
    deliverable = CuratedDeliverable(
        title="A",
        path_or_url="docs/a.md",
        kind=DeliverableKind.REPORT,
        artifact_kind=ArtifactKind.DELIVERABLE,
        summary="  ",
    )
    assert deliverable.to_dict() == {
        "title": "A",
        "path_or_url": "docs/a.md",
        "kind": "report",
        "artifact_kind": "deliverable",
        "summary": None,
    }


# --- Priority -------------------------------------------------------------------------


def test_priority_sort_puts_urgent_first() -> None:
    shuffled = [TaskPriority.LOW, TaskPriority.NORMAL, TaskPriority.URGENT, TaskPriority.HIGH]
    assert sorted(shuffled, key=priority_sort_key) == [
        TaskPriority.URGENT,
        TaskPriority.HIGH,
        TaskPriority.NORMAL,
        TaskPriority.LOW,
    ]


def test_priority_sort_keys_are_fixed() -> None:
    assert priority_sort_key(TaskPriority.URGENT) == 0
    assert priority_sort_key(TaskPriority.HIGH) == 1
    assert priority_sort_key(TaskPriority.NORMAL) == 2
    assert priority_sort_key(TaskPriority.LOW) == 3


# --- Target dates ---------------------------------------------------------------------


def test_parse_target_date_none_and_blank_are_unset() -> None:
    assert parse_target_date(None) is None
    assert parse_target_date("") is None
    assert parse_target_date("   ") is None


def test_parse_target_date_accepts_epoch_seconds() -> None:
    assert parse_target_date(0) == 0
    assert parse_target_date(1_700_000_000) == 1_700_000_000


@pytest.mark.parametrize("value", [True, False])
def test_parse_target_date_rejects_bool(value: bool) -> None:
    with pytest.raises(ValueError, match="boolean"):
        parse_target_date(value)  # type: ignore[arg-type]


def test_parse_target_date_rejects_negative_epoch() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        parse_target_date(-1)


def test_parse_target_date_date_only_is_end_of_utc_day() -> None:
    expected = int(datetime(2026, 3, 15, 23, 59, 59, tzinfo=UTC).timestamp())
    assert parse_target_date("2026-03-15") == expected


def test_parse_target_date_aware_datetime_is_converted_to_epoch() -> None:
    expected = int(datetime(2026, 3, 15, 12, 0, tzinfo=UTC).timestamp())
    assert parse_target_date("2026-03-15T12:00:00+00:00") == expected
    assert parse_target_date("2026-03-15T14:00:00+02:00") == expected
    assert parse_target_date("2026-03-15T12:00:00Z") == expected


def test_parse_target_date_strips_whitespace() -> None:
    assert parse_target_date("  2026-03-15  ") == parse_target_date("2026-03-15")


@pytest.mark.parametrize(
    "value",
    [
        "2026-02-30",
        "2026/03/15",
        "15-03-2026",
        "tomorrow",
        "2026-03-15T12:00:00",
        "1969-12-31",
    ],
)
def test_parse_target_date_rejects_invalid_strings(value: str) -> None:
    with pytest.raises(ValueError):
        parse_target_date(value)


def test_parse_target_date_rejects_other_types() -> None:
    with pytest.raises(ValueError, match="Unsupported"):
        parse_target_date(1.5)  # type: ignore[arg-type]


def test_overdue_is_strict_and_none_is_never_overdue() -> None:
    assert is_target_date_overdue(None, now=100) is False
    assert is_target_date_overdue(100, now=100) is False
    assert is_target_date_overdue(99, now=100) is True
    assert is_target_date_overdue(101, now=100) is False


def test_days_until_target_date_counts_whole_days() -> None:
    day = 86_400
    assert days_until_target_date(None, now=0) is None
    assert days_until_target_date(0, now=0) == 0
    assert days_until_target_date(2 * day, now=0) == 2
    assert days_until_target_date(2 * day - 1, now=0) == 1
    assert days_until_target_date(day // 2, now=0) == 0


def test_days_until_target_date_is_negative_when_overdue() -> None:
    day = 86_400
    assert days_until_target_date(0, now=day) == -1
    assert days_until_target_date(0, now=day + 1) == -2
    assert days_until_target_date(0, now=2 * day) == -2


def test_time_defaults_use_current_clock() -> None:
    far_future = parse_target_date("2999-01-01")
    assert far_future is not None
    assert is_target_date_overdue(far_future) is False
    assert days_until_target_date(far_future) is not None
    assert days_until_target_date(far_future) > 0
    assert is_target_date_overdue(parse_target_date("1970-01-02")) is True


def test_date_only_target_is_not_overdue_on_its_due_day() -> None:
    due = parse_target_date("2026-03-15")
    assert due is not None
    midday = int(datetime(2026, 3, 15, 12, 0, tzinfo=UTC).timestamp())
    assert is_target_date_overdue(due, now=midday) is False
    assert days_until_target_date(due, now=midday) == 0


def test_date_only_target_is_overdue_once_its_day_has_ended() -> None:
    due = parse_target_date("2026-03-15")
    assert due is not None
    next_midnight = int(datetime(2026, 3, 16, tzinfo=UTC).timestamp())
    assert is_target_date_overdue(due, now=next_midnight) is True
    assert days_until_target_date(due, now=next_midnight) == -1


@pytest.mark.parametrize(
    "value",
    [
        "\uff12\uff10\uff12\uff16-03-15",  # fullwidth digits
        "\u0662\u0660\u0662\u0666-03-15",  # Arabic-Indic digits
        "2026-03-\uff11\uff15",
    ],
)
def test_parse_target_date_rejects_non_ascii_digits(value: str) -> None:
    with pytest.raises(ValueError, match="ASCII"):
        parse_target_date(value)


def test_epoch_upper_bound_is_9999_12_31_end_of_day() -> None:
    assert parse_target_date(253_402_300_799) == 253_402_300_799
    with pytest.raises(ValueError, match="9999"):
        parse_target_date(253_402_300_800)


def test_date_only_max_date_is_within_epoch_bound() -> None:
    assert parse_target_date("9999-12-31") == 253_402_300_799


def test_datetime_beyond_epoch_bound_is_rejected() -> None:
    with pytest.raises(ValueError, match="9999"):
        parse_target_date("9999-12-31T23:59:59-01:00")


def test_pre_1970_subsecond_datetime_is_rejected() -> None:
    with pytest.raises(ValueError, match="1970"):
        parse_target_date("1969-12-31T23:59:59.999+00:00")
    assert parse_target_date("1970-01-01T00:00:00+00:00") == 0


# --- Mission sizing: evidence validation and clarification ----------------------------


@pytest.mark.parametrize("field", ["workstream_count", "estimated_steps"])
def test_evidence_rejects_bool_counts(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        _evidence(**{field: True})


def test_evidence_coerces_list_of_sources_to_tuple() -> None:
    evidence = MissionProbeEvidence(
        investigated=True,
        sources_checked=["https://example.com/runbook"],  # type: ignore[arg-type]
        workstream_count=1,
        estimated_steps=1,
        ongoing_horizon=False,
    )
    assert evidence.sources_checked == ("https://example.com/runbook",)


def test_evidence_rejects_bare_string_sources() -> None:
    with pytest.raises(ValueError, match="tuple of strings"):
        MissionProbeEvidence(
            investigated=True,
            sources_checked="https://example.com/runbook",  # type: ignore[arg-type]
            workstream_count=1,
            estimated_steps=1,
            ongoing_horizon=False,
        )


def test_investigated_requires_at_least_one_source() -> None:
    with pytest.raises(ValueError, match="sources_checked"):
        MissionProbeEvidence(
            investigated=True,
            sources_checked=(),
            workstream_count=1,
            estimated_steps=1,
            ongoing_horizon=False,
        )


def test_blank_default_guess_is_treated_as_unset() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(ambiguity_reason="unclear", default_guess="   "),
    )
    assert decision.clarification_question == (
        "Clarify: unclear. Reply with the outcome you want."
    )


def test_default_guess_trailing_period_is_not_doubled() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(ambiguity_reason="unclear", default_guess="Tune the retry path."),
    )
    assert decision.clarification_question == (
        "Clarify: unclear. Default if you don't answer: Tune the retry path."
    )
    assert ".." not in decision.clarification_question


def test_clarification_rejects_empty_title() -> None:
    with pytest.raises(ValueError, match="empty"):
        assess_mission_sizing(
            SHORT_ASK,
            proposed_title="   ",
            evidence=_evidence(ambiguity_reason="unclear"),
        )


def test_clarification_rejects_job_description_title() -> None:
    with pytest.raises(ValueError, match="job description"):
        assess_mission_sizing(
            SHORT_ASK,
            proposed_title="You are an SRE",
            evidence=_evidence(ambiguity_reason="unclear"),
        )


def test_clarification_rejects_title_copying_vague_ask() -> None:
    with pytest.raises(ValueError, match="verbatim"):
        assess_mission_sizing(
            VAGUE_ASK,
            proposed_title=VAGUE_ASK,
            evidence=_evidence(ambiguity_reason="unclear"),
        )


@pytest.mark.parametrize(
    "ask",
    [
        "Please help me figure out the export",
        "Could you look into the export",
        "Can you sort out the export",
    ],
)
def test_politeness_prefix_does_not_hide_vague_opener(ask: str) -> None:
    with pytest.raises(ValueError, match="Investigate"):
        assess_mission_sizing(
            ask,
            proposed_title="Fix export",
            evidence=_evidence(investigated=False),
        )


def test_politeness_prefix_on_concrete_short_ask_still_sizes_inline() -> None:
    decision = assess_mission_sizing(
        "Please rename the key",
        proposed_title="Rename config key",
        evidence=_evidence(investigated=False),
    )
    assert decision.outcome is SizingOutcome.SIZED


def test_ongoing_horizon_rationale_does_not_mention_workstreams() -> None:
    decision = assess_mission_sizing(
        SHORT_ASK,
        proposed_title="Rename config key",
        evidence=_evidence(ongoing_horizon=True),
    )
    assert "Ongoing mission horizon" in decision.rationale
    assert "workstreams" not in decision.rationale


# --- Source URL hardening -------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@example.com/x",
        "https://user@example.com/x",
        "https://@example.com/x",
        "https://example.com/\x7f",
        "https://exa\u200bmple.com/",
        "https://exa\u00a0mple.com/",
        "https://example.com:99999/x",
        "https://example.com:abc/x",
        "https://%00/",
        "https://example.com%00/",
        "https://" + "a" * 2050 + ".com/",
    ],
)
def test_source_link_rejects_credentials_invisible_and_bad_parts(url: str) -> None:
    with pytest.raises(ValueError):
        TaskSourceLink(kind=TaskSourceKind.DOC, label="Doc", url=url)


def test_source_link_accepts_url_at_length_limit() -> None:
    url = "https://example.com/" + "a" * (2048 - len("https://example.com/"))
    assert len(url) == 2048
    assert TaskSourceLink(kind=TaskSourceKind.DOC, label="Doc", url=url).url == url


def test_source_link_rejects_invalid_kind() -> None:
    with pytest.raises(ValueError):
        TaskSourceLink(kind="not-a-kind", label="Doc")  # type: ignore[arg-type]


# --- Curated deliverable validation ---------------------------------------------------


@pytest.mark.parametrize(
    "path_or_url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "file:///etc/passwd",
        "vbscript:msgbox(1)",
        "https://user:pass@example.com/doc",
        "docs/a\x7fb.md",
        "docs/a\u200bb.md",
        "docs/a\nb.md",
    ],
)
def test_deliverable_rejects_unsafe_urls_and_paths(path_or_url: str) -> None:
    with pytest.raises(ValueError):
        CuratedDeliverable(
            title="Doc",
            path_or_url=path_or_url,
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        )


def test_deliverable_keeps_windows_drive_path_as_path() -> None:
    deliverable = CuratedDeliverable(
        title="Report",
        path_or_url="C:\\Users\\me\\report.md",
        kind=DeliverableKind.REPORT,
        artifact_kind=ArtifactKind.DELIVERABLE,
    )
    assert deliverable.path_or_url == "C:\\Users\\me\\report.md"


def test_deliverable_accepts_https_url() -> None:
    deliverable = CuratedDeliverable(
        title="PR",
        path_or_url="https://example.com/org/repo/pull/7",
        kind=DeliverableKind.PULL_REQUEST,
        artifact_kind=ArtifactKind.DELIVERABLE,
    )
    assert deliverable.path_or_url == "https://example.com/org/repo/pull/7"


@pytest.mark.parametrize("title", [None, 5])
def test_deliverable_rejects_non_string_title(title: object) -> None:
    with pytest.raises(ValueError, match="title"):
        CuratedDeliverable(
            title=title,  # type: ignore[arg-type]
            path_or_url="docs/a.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        )


def test_deliverable_rejects_invalid_kind() -> None:
    with pytest.raises(ValueError):
        CuratedDeliverable(
            title="A",
            path_or_url="docs/a.md",
            kind="bogus",
            artifact_kind=ArtifactKind.DELIVERABLE,  # type: ignore[arg-type]
        )


def test_deliverable_from_dict_round_trips() -> None:
    with_summary = CuratedDeliverable(
        title="Spec",
        path_or_url="https://example.com/spec",
        kind=DeliverableKind.DOCUMENT,
        artifact_kind=ArtifactKind.DELIVERABLE,
        summary="Final version",
    )
    without_summary = CuratedDeliverable(
        title="Notes",
        path_or_url="docs/notes.md",
        kind=DeliverableKind.OTHER,
        artifact_kind=ArtifactKind.DELIVERABLE,
    )
    assert CuratedDeliverable.from_dict(with_summary.to_dict()) == with_summary
    assert CuratedDeliverable.from_dict(without_summary.to_dict()) == without_summary


def test_deliverable_from_dict_rejects_bad_fields() -> None:
    with pytest.raises(ValueError, match="title"):
        CuratedDeliverable.from_dict(
            {"title": None, "path_or_url": "a", "kind": "document", "artifact_kind": "deliverable"}
        )
    with pytest.raises(ValueError):
        CuratedDeliverable.from_dict(
            {
                "title": "A",
                "path_or_url": "docs/a.md",
                "kind": "bogus",
                "artifact_kind": "deliverable",
            }
        )
    with pytest.raises(ValueError, match="summary"):
        CuratedDeliverable.from_dict(
            {
                "title": "A",
                "path_or_url": "docs/a.md",
                "kind": "report",
                "artifact_kind": "deliverable",
                "summary": 3,
            }
        )


def test_deliverable_requires_a_declared_artifact_kind() -> None:
    with pytest.raises(ValueError, match="artifact_kind"):
        CuratedDeliverable.from_dict({"title": "A", "path_or_url": "docs/a.md", "kind": "report"})
    with pytest.raises(ValueError):
        CuratedDeliverable.from_dict(
            {"title": "A", "path_or_url": "docs/a.md", "kind": "report", "artifact_kind": "junk"}
        )


def test_deliverable_from_dict_still_rejects_unsafe_url() -> None:
    with pytest.raises(ValueError, match="scheme"):
        CuratedDeliverable.from_dict(
            {
                "title": "A",
                "path_or_url": "javascript:alert(1)",
                "kind": "document",
                "artifact_kind": "deliverable",
            }
        )


def test_curation_deduplicates_leading_dot_slash_paths() -> None:
    items = [
        CuratedDeliverable(
            title="A",
            path_or_url="./docs/a.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        ),
        CuratedDeliverable(
            title="A2",
            path_or_url="docs/a.md",
            kind=DeliverableKind.DOCUMENT,
            artifact_kind=ArtifactKind.DELIVERABLE,
        ),
    ]
    assert [item.title for item in curate_task_deliverables(items)] == ["A"]
