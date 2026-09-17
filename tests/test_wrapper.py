import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

WRAPPER = Path(__file__).parents[1] / "bin" / "pr-reviewer"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")

FAKE_DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$FAKE_OUTPUT/args"
printf '%s' "${GITHUB_TOKEN-unset}" > "$FAKE_OUTPUT/github-token"
"""
FAKE_GH = """#!/usr/bin/env bash
echo host-gh-token
"""


@dataclass(frozen=True)
class DockerRun:
    args: list[str]
    github_token: str

    @property
    def image(self) -> str:
        return next(arg for arg in self.args if arg.startswith("pr-reviewer:"))

    def values(self, option: str) -> list[str]:
        return [self.args[index + 1] for index, arg in enumerate(self.args) if arg == option]

    def command(self) -> list[str]:
        return self.args[self.args.index(self.image) + 1 :]


def run_wrapper(tmp_path: Path, *args: str, env_file: str | None = None, **environment: str) -> DockerRun:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir(exist_ok=True)
    for name, script in (("docker", FAKE_DOCKER), ("gh", FAKE_GH)):
        (fake_bin / name).write_text(script, encoding="utf-8")
        (fake_bin / name).chmod(0o755)
    home = tmp_path / "reviewer-home"
    home.mkdir(exist_ok=True)
    if env_file is not None:
        (home / ".env").write_text(env_file, encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    subprocess.run(
        ["bash", str(WRAPPER), *args],
        cwd=workspace,
        check=True,
        env={
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "PR_REVIEWER_HOME": str(home),
            "FAKE_OUTPUT": str(tmp_path),
            **environment,
        },
    )
    return DockerRun(
        (tmp_path / "args").read_text(encoding="utf-8").splitlines(),
        (tmp_path / "github-token").read_text(encoding="utf-8"),
    )


def test_default_mounts_image_and_host_gh_token(tmp_path: Path) -> None:
    run = run_wrapper(tmp_path, "doctor")

    assert run.values("--volume") == [
        f"{tmp_path}/reviewer-home:/data",
        f"{tmp_path}/workspace:/workspace:ro",
        "pr-reviewer-cache:/cache",
    ]
    assert run.image == "pr-reviewer:latest"
    assert run.command() == ["doctor"]
    assert run.github_token == "host-gh-token"
    assert "SKILLS_DIR" not in " ".join(run.values("--env"))


def test_relative_skills_dir_option_is_mounted_and_made_absolute(tmp_path: Path) -> None:
    skills = tmp_path / "workspace" / "team" / "skills"
    skills.mkdir(parents=True)

    run = run_wrapper(tmp_path, "context", "7", "--skills-dir", "team/skills", "--skill", "pr-review")

    assert f"{skills}:{skills}:ro" in run.values("--volume")
    assert run.command() == ["context", "7", "--skills-dir", str(skills), "--skill", "pr-review"]
    assert f"SKILLS_DIR={skills}" in run.values("--env")


def test_skills_dir_option_with_equals_sign(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()

    run = run_wrapper(tmp_path, "doctor", f"--skills-dir={skills}")

    assert f"{skills}:{skills}:ro" in run.values("--volume")
    assert run.command() == ["doctor", f"--skills-dir={skills}"]


def test_skills_dir_from_env_file_with_tilde_and_quotes(tmp_path: Path) -> None:
    skills = tmp_path / "ventra" / ".claude" / "skills"
    skills.mkdir(parents=True)

    run = run_wrapper(tmp_path, "doctor", env_file='SKILLS_DIR="~/ventra/.claude/skills"  # team skills\n')

    assert f"{skills}:{skills}:ro" in run.values("--volume")
    assert f"SKILLS_DIR={skills}" in run.values("--env")


def test_missing_skills_dir_is_passed_but_not_mounted(tmp_path: Path) -> None:
    run = run_wrapper(tmp_path, "doctor", SKILLS_DIR=str(tmp_path / "missing"))

    assert len(run.values("--volume")) == 3
    assert f"SKILLS_DIR={tmp_path / 'missing'}" in run.values("--env")
    assert not (tmp_path / "missing").exists()


def test_github_token_from_env_file_is_not_replaced(tmp_path: Path) -> None:
    run = run_wrapper(tmp_path, "doctor", env_file="GITHUB_TOKEN=ghp_from_file\n")

    assert run.github_token == ""


def test_run_checks_uses_the_jdk_image_with_gradle_caches(tmp_path: Path) -> None:
    (tmp_path / ".gradle" / "caches" / "modules-2").mkdir(parents=True)

    run = run_wrapper(tmp_path, "review", "7", "--run-checks")

    assert run.image == "pr-reviewer:checks"
    assert "pr-reviewer-gradle:/gradle" in run.values("--volume")
    assert f"{tmp_path}/.gradle/caches:/gradle-host-cache:ro" in run.values("--volume")
    assert "GRADLE_RO_DEP_CACHE=/gradle-host-cache" in run.values("--env")
    assert "/var/run/docker.sock:/var/run/docker.sock" not in run.values("--volume")


def test_checks_from_env_file_with_docker_and_without_host_cache(tmp_path: Path) -> None:
    (tmp_path / ".gradle" / "caches" / "modules-2").mkdir(parents=True)

    run = run_wrapper(
        tmp_path, "review", "7", env_file="RUN_LOCAL_CHECKS=true\nCHECKS_DOCKER=true\nGRADLE_HOST_CACHE=false\n"
    )

    assert run.image == "pr-reviewer:checks"
    assert "/var/run/docker.sock:/var/run/docker.sock" in run.values("--volume")
    assert run.values("--group-add") == ["0"]
    assert "TESTCONTAINERS_HOST_OVERRIDE=host.docker.internal" in run.values("--env")
    assert not any("gradle-host-cache" in volume for volume in run.values("--volume"))
