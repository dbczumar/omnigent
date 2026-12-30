"""The back office names the agent's fitting skills in the work tickets it files.

A worker reads a skill only when its description matches its work, so the back office,
which knows the work, names the skill in the ticket. The behavior that names it with a
real model is checked by the real-agent e2e, which needs a model to run.
"""

from __future__ import annotations

from omnigent.omni_agents.back_office import BACK_OFFICE_SECTION
from tests._helpers.omni_guidance import flat


def test_the_back_office_names_a_fitting_skill_in_the_ticket_it_files() -> None:
    section = flat(BACK_OFFICE_SECTION)
    assert "name it in that ticket's description" in section
    assert "`review-migrations` skill" in section
    # The skills it can name are the ones its startup text lists, not a copy kept here.
    assert "in your startup text" in section
