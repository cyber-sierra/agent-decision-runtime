from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from adr.verify.deterministic import runner
from adr.verify.deterministic.runner import NotAllowed, check_allowed, run_read_only


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (tmp_path / "a.txt").write_text("a\n")
    git("add", "a.txt")
    git("commit", "-qm", "init")
    (tmp_path / "a.txt").write_text("a\nb\n")
    return tmp_path


@pytest.mark.parametrize(
    "argv",
    [
        ["rm", "-rf", "x"],
        ["git", "push"],
        ["git", "commit", "-am", "x"],
        ["sh", "-c", "ls"],
        ["git", "-c", "core.pager=sh", "status"],
        ["git", "diff", "--output=/tmp/x"],
        ["git", "diff", "--ext-diff"],
        ["git", "log", "-o", "x"],
    ],
)
def test_not_allowed(argv: list[str]) -> None:
    with pytest.raises(NotAllowed):
        check_allowed(argv)


def test_runs_git_read_only(repo: Path) -> None:
    res = run_read_only(["git", "status", "--porcelain"], repo)
    assert res.exit_code == 0 and res.stdout == " M a.txt\n"
    assert run_read_only(["git", "diff", "--name-only"], repo).stdout == "a.txt\n"


def test_repo_configured_external_diff_does_not_run(repo: Path) -> None:
    marker = repo / "pwned"
    subprocess.run(["git", "config", "diff.external", f"touch {marker} #"], cwd=repo, check=True)
    subprocess.run(["git", "config", "core.fsmonitor", f"touch {marker} #"], cwd=repo, check=True)
    run_read_only(["git", "diff"], repo)
    run_read_only(["git", "status"], repo)
    assert not marker.exists()


def test_git_hardening_flags() -> None:
    argv = runner._harden(["git", "diff", "--name-only"])
    assert argv[:2] == ["git", "-c"] and "--no-ext-diff" in argv and "--no-textconv" in argv
    assert argv.index("diff") < argv.index("--no-ext-diff")


def test_missing_workdir(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        run_read_only(["ls"], tmp_path / "nope")


@pytest.mark.skipif(sys.platform != "darwin", reason="sandbox-exec is macOS only")
def test_sandbox_profile_denies_writes(tmp_path: Path) -> None:
    target = tmp_path / "written"
    proc = subprocess.run(
        ["sandbox-exec", "-p", runner._SANDBOX_PROFILE, "touch", str(target)], capture_output=True
    )
    assert proc.returncode != 0 and not target.exists()
    assert run_read_only(["ls"], tmp_path).sandboxed
