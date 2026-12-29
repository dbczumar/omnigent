"""Stage documents preserve older readers, bounded storage and private activity snapshots."""

from __future__ import annotations

from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.stages import STAGES_MAX, project_stages, review_stage, validate_stages

END_STAGES: dict[str, Any] = {
    "stages": [
        {"id": "open", "name": "Open"},
        {"id": "review", "name": "Review"},
        {"id": "merged", "name": "Merged", "is_complete": True},
        {"id": "cancelled", "name": "Cancelled", "is_complete": True, "outcome": "cancelled"},
    ]
}


class _OlderStage(BaseModel):
    """A stage as the older server's format-1 reader parses it, frozen here."""

    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_-]*$")]
    name: str = Field(min_length=1, max_length=60)
    instructions: str = Field(default="", max_length=500)
    color: Literal["gray", "blue", "purple", "pink", "red", "orange", "amber", "green"] | None = (
        None
    )
    icon: (
        Literal[
            "circle-dashed",
            "circle",
            "circle-dot",
            "circle-check",
            "clipboard-list",
            "eye",
            "clock",
            "pause",
            "search",
            "flag",
            "wrench",
            "rocket",
        ]
        | None
    ) = None
    is_complete: bool = False


class _OlderStages(BaseModel):
    """The older server's stage document: only the last stage ends tickets."""

    model_config = ConfigDict(extra="forbid")

    stages: list[_OlderStage] = Field(min_length=1, max_length=20)
    initial_stage_id: str | None = None

    @model_validator(mode="after")
    def _derive(self) -> _OlderStages:
        last = len(self.stages) - 1
        self.stages = [
            stage.model_copy(update={"is_complete": index == last})
            for index, stage in enumerate(self.stages)
        ]
        return self


def test_stage_documents_round_trip_through_older_readers() -> None:
    """Stored stages remain readable by an older server while outcomes survive its edits."""
    stages = validate_stages(END_STAGES)
    older = _OlderStages.model_validate(stages.document())
    with pytest.raises(ValidationError):
        _OlderStages.model_validate(stages.view())
    assert (
        project_stages({"stages": stages.document(), "stage_outcomes": stages.outcomes()})
        == stages
    )
    restored = project_stages(
        {"stages": older.model_dump(mode="json"), "stage_outcomes": stages.outcomes()}
    )
    assert [(stage.id, stage.outcome) for stage in restored.end_stages] == [
        ("cancelled", "cancelled")
    ]


def test_legacy_documents_derive_their_initial_and_end_stages() -> None:
    """Legacy positional flags and stored initial IDs cannot change where tickets start or end."""
    stages = project_stages(
        {
            "stages": {
                "stages": [
                    {"id": "todo", "name": "To do", "is_complete": True},
                    {"id": "shipped", "name": "Shipped", "is_complete": False},
                ],
                "initial_stage_id": "shipped",
            }
        }
    )
    assert stages.initial_stage_id == "todo"
    assert [stage.is_complete for stage in stages.stages] == [False, True]


@pytest.mark.parametrize(
    ("instructions", "name_length", "case_collision", "fits"),
    [
        ("i" * 500, 60, False, True),
        ("漢" * 500, 60, False, False),
        ("i" * 501, 60, False, False),
        ("i" * 500, 61, False, False),
        ("i" * 500, 60, True, False),
    ],
    ids=[
        "maximum-plain",
        "escaped-overflow",
        "instructions-too-long",
        "name-too-long",
        "case-insensitive-names",
    ],
)
def test_stage_document_storage_capacity(
    instructions: str, name_length: int, case_collision: bool, fits: bool
) -> None:
    """Stage text and escaped storage stay bounded, with names unique regardless of case."""
    document = {
        "stages": [
            {
                "id": f"s{index:02d}" + "x" * 60,
                "name": f"{index:02d}" + "n" * (name_length - 2),
                "instructions": instructions,
                "color": "purple",
                "icon": "clipboard-list",
            }
            for index in range(STAGES_MAX)
        ]
    }
    if case_collision:
        document["stages"][1]["name"] = document["stages"][0]["name"].upper()
    if fits:
        assert len(validate_stages(document).stages) == STAGES_MAX
    else:
        with pytest.raises(OmnigentError) as refused:
            validate_stages(document)
        assert refused.value.code == ErrorCode.INVALID_INPUT


def test_activity_snapshots_exclude_stage_instructions() -> None:
    """Ticket activity snapshots omit a stage's working instructions."""
    stage = validate_stages(
        {"stages": [{"id": "done", "name": "Done", "instructions": "Private working notes."}]}
    ).initial
    assert stage.snapshot() == {
        "id": "done",
        "name": "Done",
        "is_complete": True,
        "outcome": "done",
    }


def test_a_new_project_starts_with_the_standard_lanes_each_with_instructions() -> None:
    stages = project_stages({})

    assert [(stage.id, stage.name) for stage in stages.stages] == [
        ("open", "To do"),
        ("in_progress", "In progress"),
        ("review", "In review"),
        ("done", "Done"),
        ("canceled", "Canceled"),
    ]
    assert all(stage.instructions for stage in stages.stages)
    # A requester can cancel on a board that keeps the defaults, and it doesn't count as done.
    assert [(stage.id, stage.outcome) for stage in stages.end_stages] == [
        ("done", "done"),
        ("canceled", "cancelled"),
    ]
    assert review_stage({}, stages) is not None
    assert review_stage({}, stages).id == "review"


@pytest.mark.parametrize("name", ["Review", "In review", "IN REVIEW"])
def test_a_custom_lane_named_review_or_in_review_gets_the_reviewer(name: str) -> None:
    stages = validate_stages(
        {
            "stages": [
                {"id": "todo", "name": "To do"},
                {"id": "checking", "name": name},
                {"id": "shipped", "name": "Shipped", "is_complete": True},
            ]
        }
    )

    chosen = review_stage({}, stages)
    assert chosen is not None
    assert chosen.id == "checking"
