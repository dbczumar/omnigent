"""How project_lead_report reads its note when an agent sends it as `message`."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnigent.omni_agents.project_leads import LeadReport


@pytest.mark.parametrize(
    ("fields", "note"),
    [
        ({"note": "Done."}, "Done."),
        ({"message": "Done."}, "Done."),
        ({"note": "Done.", "message": "Done."}, "Done."),
        # A blank field next to a real one is one note, not two.
        ({"note": "Done.", "message": ""}, "Done."),
        ({"note": "", "message": "Done."}, "Done."),
        ({}, ""),
    ],
)
def test_the_note_is_read_from_either_field(fields: dict[str, str], note: str) -> None:
    assert LeadReport(ticket_id="t1", **fields).note == note


def test_two_different_notes_are_refused() -> None:
    with pytest.raises(ValidationError, match="not two different texts"):
        LeadReport(ticket_id="t1", note="Done.", message="Blocked.")
