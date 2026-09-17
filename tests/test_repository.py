import pytest

from ru.kruasanich.pr_reviewer.repository import is_valid_repository, repository_from_remote


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:ventrago/dap-pay.git",
        "git@github.com:ventrago/dap-pay",
        "ssh://git@github.com/ventrago/dap-pay.git",
        "ssh://git@github.com:22/ventrago/dap-pay",
        "https://github.com/ventrago/dap-pay.git",
        "https://github.com/ventrago/dap-pay/",
        "https://user:token@github.com/ventrago/dap-pay.git",
        "  https://GitHub.com/ventrago/dap-pay\n",
    ],
)
def test_github_remote_is_parsed(url: str) -> None:
    assert repository_from_remote(url, "github.com") == "ventrago/dap-pay"


@pytest.mark.parametrize(
    "url",
    [
        "git@gitlab.com:ventrago/dap-pay.git",
        "https://github.com.evil.example/ventrago/dap-pay",
        "https://github.com/ventrago",
        "https://github.com/ventrago/dap-pay/pull/1",
        "/local/path/to/repository",
        "",
    ],
)
def test_other_remotes_are_rejected(url: str) -> None:
    assert repository_from_remote(url, "github.com") is None


@pytest.mark.parametrize("name", ["ventrago/dap-pay", "Kruasanich/web.crauler", "a/b_c"])
def test_valid_repository_names(name: str) -> None:
    assert is_valid_repository(name)


@pytest.mark.parametrize("name", ["ventrago", "-owner/repo", "owner/repo/extra", "owner/re po", "owner/repo;rm"])
def test_invalid_repository_names(name: str) -> None:
    assert not is_valid_repository(name)
