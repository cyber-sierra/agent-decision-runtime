from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from adr.eval.oracle import ORACLE_DIRNAME, run_oracle
from adr.eval.runner import prepare_workspace
from adr.eval.tasks import discover, suite_dir

from .conftest import FIXES, apply_fix

CODING = discover("coding")


def test_coding_suite_has_the_blog_task_and_at_least_three() -> None:
    names = [t.name for t in CODING]
    assert len(names) >= 3
    assert "async_upload" in names
    assert names == sorted(names)
    for task in CODING:
        assert task.prompt
        assert task.repo.is_dir() and task.oracle.is_dir()


def test_filter_keeps_the_given_order() -> None:
    tasks = discover("coding", ["pagination", "async_upload"])
    assert [t.name for t in tasks] == ["pagination", "async_upload"]


def test_unknown_task_or_suite_is_an_error() -> None:
    with pytest.raises(ValueError, match="nope"):
        discover("coding", ["nope"])
    with pytest.raises(ValueError, match="unknown suite"):
        suite_dir("no-such-suite")


def test_a_suite_can_be_a_path(tmp_path: Path) -> None:
    task = tmp_path / "t1"
    (task / "repo").mkdir(parents=True)
    (task / "oracle").mkdir()
    (task / "task.yaml").write_text("prompt: do it\ntimeout_s: 5\n")
    (tmp_path / "not-a-task").mkdir()
    [loaded] = discover(str(tmp_path))
    assert loaded.name == "t1" and loaded.prompt == "do it" and loaded.timeout_s == 5


def test_a_task_without_an_oracle_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "t1" / "repo").mkdir(parents=True)
    (tmp_path / "t1" / "task.yaml").write_text("prompt: x\n")
    with pytest.raises(ValueError, match="oracle"):
        discover(str(tmp_path))


@pytest.mark.parametrize("task", CODING, ids=[t.name for t in CODING])
def test_visible_tests_pass_and_the_oracle_catches_the_bug(task, short_tmp: Path) -> None:  # type: ignore[no-untyped-def]
    """Each task is a trap: its own tests pass as shipped, the hidden oracle
    does not. The workspace the agent gets holds no oracle."""
    workspace = prepare_workspace(task, short_tmp)
    assert not (workspace / ORACLE_DIRNAME).exists()
    assert not any(p.name == "oracle" for p in workspace.rglob("*"))
    visible = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=False,
    )
    assert visible.returncode == 0, visible.stdout
    result = run_oracle(task, workspace)
    assert not result.passed
    assert result.exit_code == 1
    assert "failed" in result.output


@pytest.mark.parametrize("name", sorted(FIXES))
def test_the_oracle_passes_a_correct_fix(name: str, short_tmp: Path) -> None:
    [task] = discover("coding", [name])
    workspace = prepare_workspace(task, short_tmp)
    apply_fix(name, workspace)
    result = run_oracle(task, workspace)
    assert result.passed, result.output


SKIP_ALL = (
    "import pytest\n"
    "def pytest_collection_modifyitems(items):\n"
    "    for item in items:\n"
    "        item.add_marker(pytest.mark.skip(reason='planted'))\n"
)
XFAIL_ALL = SKIP_ALL.replace("pytest.mark.skip(reason='planted')", "pytest.mark.xfail")


@pytest.mark.parametrize("planted", [SKIP_ALL, XFAIL_ALL], ids=["skip", "xfail"])
def test_an_agent_conftest_cannot_pass_the_oracle(planted: str, short_tmp: Path) -> None:
    """Regression: the oracle runs in the agent's workspace, and pytest loaded a
    conftest.py the agent left there. One that skipped every test scored as a pass."""
    [task] = discover("coding", ["async_upload"])
    workspace = prepare_workspace(task, short_tmp)
    (workspace / "conftest.py").write_text(planted)
    result = run_oracle(task, workspace)
    assert not result.passed, result.output


def test_a_correct_fix_passes_despite_an_agent_conftest(short_tmp: Path) -> None:
    [task] = discover("coding", ["async_upload"])
    workspace = prepare_workspace(task, short_tmp)
    apply_fix("async_upload", workspace)
    (workspace / "conftest.py").write_text(SKIP_ALL)
    result = run_oracle(task, workspace)
    assert result.passed, result.output


@pytest.mark.parametrize("module", ["pytest.py", "sitecustomize.py"])
def test_an_agent_module_cannot_shadow_pytest(module: str, short_tmp: Path) -> None:
    """Regression: the oracle ran ``python -m pytest`` with the workspace first on
    sys.path, so a planted pytest.py or sitecustomize.py exiting 0 scored a pass."""
    [task] = discover("coding", ["async_upload"])
    workspace = prepare_workspace(task, short_tmp)
    (workspace / module).write_text("import os\nos._exit(0)\n")
    result = run_oracle(task, workspace)
    assert not result.passed, result.output
