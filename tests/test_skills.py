from pathlib import Path

import pytest

from ru.kruasanich.pr_reviewer.skills import Skill, SkillError, load_skills


def write_skill(directory: Path, folder: str, content: str) -> Path:
    path = directory / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture
def skills_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "skills"
    write_skill(
        directory,
        "pr-review",
        "---\nname: pr-review\ndescription: >-\n  Apply when reviewing\n  a pull request.\n---\n\n# PR Review\n\nRead the diff.\n",
    )
    write_skill(
        directory, "kotlin-clean-code", "---\nname: kotlin-clean-code\ndescription: Idiomatic Kotlin.\n---\n# Kotlin\n"
    )
    write_skill(directory, "no-frontmatter", "# Plain skill\n")
    (directory / "empty-folder").mkdir()
    (directory / "README.md").write_text("not a skill", encoding="utf-8")
    return directory


def test_all_skills_are_loaded_in_name_order(skills_dir: Path) -> None:
    skills = load_skills(skills_dir)

    assert [skill.name for skill in skills] == ["kotlin-clean-code", "no-frontmatter", "pr-review"]


def test_frontmatter_is_parsed_and_removed_from_body(skills_dir: Path) -> None:
    skill = next(skill for skill in load_skills(skills_dir) if skill.name == "pr-review")

    assert skill == Skill(
        name="pr-review",
        description="Apply when reviewing a pull request.",
        body="# PR Review\n\nRead the diff.\n",
        path=skills_dir / "pr-review" / "SKILL.md",
    )


def test_skill_without_frontmatter_is_named_after_its_folder(skills_dir: Path) -> None:
    skill = next(skill for skill in load_skills(skills_dir) if skill.name == "no-frontmatter")

    assert (skill.description, skill.body) == ("", "# Plain skill\n")


def test_selected_skills_keep_the_requested_order_without_duplicates(skills_dir: Path) -> None:
    skills = load_skills(skills_dir, ["pr-review", "kotlin-clean-code", "pr-review"])

    assert [skill.name for skill in skills] == ["pr-review", "kotlin-clean-code"]


def test_unknown_selected_skill_lists_available_ones(skills_dir: Path) -> None:
    with pytest.raises(
        SkillError, match=r"not found in .*: missing-skill; available: kotlin-clean-code, no-frontmatter, pr-review"
    ):
        load_skills(skills_dir, ["pr-review", "missing-skill"])


def test_missing_directory_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(SkillError, match="Skills directory not found"):
        load_skills(tmp_path / "missing")


def test_invalid_frontmatter_is_an_error(tmp_path: Path) -> None:
    write_skill(tmp_path, "broken", "---\nname: [unclosed\n---\nbody\n")

    with pytest.raises(SkillError, match="Invalid YAML frontmatter"):
        load_skills(tmp_path)


def test_duplicate_skill_names_are_an_error(tmp_path: Path) -> None:
    write_skill(tmp_path, "first", "---\nname: same\n---\n")
    write_skill(tmp_path, "second", "---\nname: same\n---\n")

    with pytest.raises(SkillError, match="defined twice"):
        load_skills(tmp_path)
