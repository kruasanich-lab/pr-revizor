from pathlib import Path

from ru.kruasanich.pr_reviewer.config import Settings
from ru.kruasanich.pr_reviewer.github_env import github_environment


def test_token_is_passed_as_gh_token(tmp_path: Path) -> None:
    settings = Settings(home=tmp_path, GITHUB_TOKEN="ghp_token")

    environment = github_environment(settings, base={"PATH": "/usr/bin"})

    assert environment == {
        "PATH": "/usr/bin",
        "GH_PROMPT_DISABLED": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GH_TOKEN": "ghp_token",
    }


def test_stored_gh_login_is_used_without_token(tmp_path: Path) -> None:
    environment = github_environment(Settings(home=tmp_path), base={"PATH": "/usr/bin"})

    assert environment == {"PATH": "/usr/bin", "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0"}
