"""Omnigent's system skills for Omni: well-formed folders, and refused by every write path."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.guidance import OMNI_GUIDANCE
from omnigent.omni_agents.memory import PERSONAL_ROOT, PREFERENCES_LEAF, personal_root
from omnigent.omni_agents.skills import (
    DESCRIPTION_MAX_CHARS,
    SKILL_FILE,
    SkillChange,
    ask_person,
    delete_skill,
    write_skill,
)
from omnigent.omni_agents.system_skills import (
    SYSTEM_SKILL_NAMES,
    SYSTEM_SKILL_REFUSAL,
    SYSTEM_SKILLS_DIR,
    is_system_skill,
    load_system_skill,
    refuse_system_skill,
    system_skill,
    system_skills,
)
from omnigent.spec.parser import _discover_skills
from tests._helpers.omni_guidance import flat

HAND_OFF = "omni-hand-off"


def test_every_folder_is_a_named_system_skill() -> None:
    folders = {path.name for path in SYSTEM_SKILLS_DIR.iterdir() if (path / SKILL_FILE).is_file()}
    assert folders == SYSTEM_SKILL_NAMES
    assert [skill.name for skill in system_skills()] == sorted(SYSTEM_SKILL_NAMES)


@pytest.mark.parametrize("name", sorted(SYSTEM_SKILL_NAMES))
def test_each_system_skill_has_valid_front_matter_and_a_body(name: str) -> None:
    skill = load_system_skill(SYSTEM_SKILLS_DIR / name)

    assert skill.name == name
    assert skill.description.startswith("Load ")
    assert len(skill.description) <= DESCRIPTION_MAX_CHARS
    assert skill.instructions.startswith("# ")
    assert len(skill.instructions) > 200
    assert set(skill.files) == {SKILL_FILE}


def test_harness_skill_discovery_reads_them_the_same_way() -> None:
    discovered = {skill.name: skill for skill in _discover_skills(SYSTEM_SKILLS_DIR)}

    assert set(discovered) == SYSTEM_SKILL_NAMES
    for skill in system_skills():
        assert " ".join(discovered[skill.name].description.split()) == skill.description


#: Claude Code fits every skill's name and description into a listing of about 2,000
#: characters and drops descriptions past that. Half is left for the person's own skills
#: and the plugins' skills, so a system skill's description is never the one dropped.
SYSTEM_SKILL_LISTING_MAX_CHARS = 1_000


def test_system_skill_listing_leaves_room_for_other_skills() -> None:
    listed = sum(len(f"{skill.name}: {skill.description}") for skill in system_skills())

    assert listed <= SYSTEM_SKILL_LISTING_MAX_CHARS, (
        f"System skills' names and descriptions take {listed:,} characters of the skill "
        f"listing, over {SYSTEM_SKILL_LISTING_MAX_CHARS:,}. Shorten a description to one "
        "line saying when to load it, or merge a skill."
    )


@pytest.mark.parametrize(
    ("skill_md", "problem"),
    [
        ("# No front matter\n", "front matter"),
        ("---\nname: other-name\ndescription: x\n---\nBody\n", "name the skill"),
        ("---\nname: broken\n---\nBody\n", "description"),
        (f"---\nname: broken\ndescription: {'x' * 1100}\n---\nBody\n", "over"),
    ],
)
def test_a_malformed_folder_is_refused(tmp_path: Path, skill_md: str, problem: str) -> None:
    folder = tmp_path / "broken"
    folder.mkdir()
    (folder / SKILL_FILE).write_text(skill_md, encoding="utf-8")

    with pytest.raises(ValueError, match=problem):
        load_system_skill(folder)


def test_a_system_skill_name_is_recognised_however_it_is_spelled() -> None:
    assert is_system_skill(HAND_OFF)
    assert is_system_skill(" Omni-Hand-Off ")
    assert not is_system_skill("hand-off")
    assert not is_system_skill(None)
    assert system_skill(" OMNI-HAND-OFF") is system_skill(HAND_OFF)
    assert system_skill("deploy") is None


def test_refusal_names_the_skill_and_is_forbidden() -> None:
    with pytest.raises(OmnigentError) as refused:
        refuse_system_skill("Omni-Budget")

    assert refused.value.code == ErrorCode.FORBIDDEN
    assert refused.value.message == SYSTEM_SKILL_REFUSAL.format(name="omni-budget")
    refuse_system_skill("deploy")


def _forbidden(call: object) -> None:
    assert callable(call)
    with pytest.raises(OmnigentError) as refused:
        call()
    assert refused.value.code == ErrorCode.FORBIDDEN, refused.value.message


def test_the_store_refuses_to_write_ask_about_or_delete_a_system_skill() -> None:
    # Refused before the store is read at all, so no factory is needed.
    change = SkillChange.parse(
        {"name": HAND_OFF, "description": "Mine now", "instructions": "Do it my way."}
    )

    _forbidden(lambda: write_skill(None, "project", change, by="alice@example.com"))  # type: ignore[arg-type]
    _forbidden(lambda: delete_skill(None, "project", HAND_OFF))  # type: ignore[arg-type]
    _forbidden(
        lambda: ask_person(
            None,  # type: ignore[arg-type]
            "project",
            change,
            person="alice@example.com",
            session_id="chat",
        )
    )


def test_every_skill_the_mode_lines_name_exists() -> None:
    named = set(re.findall(r"`(omni-[a-z0-9-]+)` skill", OMNI_GUIDANCE))

    assert named <= SYSTEM_SKILL_NAMES, f"Named but not shipped: {named - SYSTEM_SKILL_NAMES}"
    assert named == SYSTEM_SKILL_NAMES, f"Shipped but never named: {SYSTEM_SKILL_NAMES - named}"


def test_a_broken_shipped_folder_leaves_the_other_skills_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    import omnigent.omni_agents.system_skills as module

    shipped = tmp_path / "system_skills"
    shutil.copytree(SYSTEM_SKILLS_DIR, shipped)
    broken = sorted(SYSTEM_SKILL_NAMES)[0]
    (shipped / broken / SKILL_FILE).write_text("no front matter\n", encoding="utf-8")
    monkeypatch.setattr(module, "SYSTEM_SKILLS_DIR", shipped)
    system_skills.cache_clear()
    try:
        names = {skill.name for skill in system_skills()}
        assert names == set(SYSTEM_SKILL_NAMES) - {broken}
        assert system_skill(broken) is None
    finally:
        system_skills.cache_clear()


#: Job words a quick answer's listing must not carry: a job is handed off, never answered here.
QUICK_ANSWER_JOB_WORDS = ("draft", "write", "doc")


def test_the_quick_answer_description_names_no_job_words() -> None:
    description = load_system_skill(SYSTEM_SKILLS_DIR / "omni-quick-answers").description.lower()

    for word in QUICK_ANSWER_JOB_WORDS:
        assert not re.search(rf"\b{word}", description), word


def test_the_hand_off_description_names_the_job_trigger_words() -> None:
    description = load_system_skill(SYSTEM_SKILLS_DIR / HAND_OFF).description

    assert "hand this off" in description and "have someone write" in description


def test_the_memory_description_leads_with_the_remember_trigger_words() -> None:
    description = load_system_skill(SYSTEM_SKILLS_DIR / "omni-feedback-and-memory").description

    assert description.startswith("Load for 'remember this'")
    assert "from now on" in description and "forget that" in description


def test_the_memory_skill_names_the_paths_memory_really_uses() -> None:
    text = flat(load_system_skill(SYSTEM_SKILLS_DIR / "omni-feedback-and-memory").instructions)

    assert f"under `{PERSONAL_ROOT}/<agent>/`" in text
    assert f"one entry at `{PREFERENCES_LEAF}`" in text
    assert personal_root("<agent>") == f"{PERSONAL_ROOT}/<agent>"
