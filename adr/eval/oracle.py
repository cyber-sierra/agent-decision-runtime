"""Run a task's hidden oracle tests in a workspace the agent has finished with."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

from pydantic import BaseModel

from adr.eval.tasks import Task

ORACLE_DIRNAME = ".adr_eval_oracle"
OUTPUT_TAIL = 4000
# Oracle tests never skip or expect failure, so either outcome means something
# other than the oracle decided the result.
_NOT_RUN = re.compile(r"\b\d+ (skipped|xfailed|xpassed|deselected)\b")
_PASSED = re.compile(r"\b\d+ passed\b")


class OracleResult(BaseModel):
    passed: bool
    exit_code: int | None
    output: str  # the tail of pytest's output


def run_oracle(task: Task, workspace: Path, timeout_s: float = 300) -> OracleResult:
    """Copy the oracle into the workspace and run it with pytest. Only call this
    once the agent is done: from here on the hidden tests are on disk."""
    target = workspace / ORACLE_DIRNAME
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(task.oracle, target)
    cmd = [
        sys.executable,
        # Isolated: neither cwd nor PYTHONPATH is on sys.path, so a pytest.py or
        # sitecustomize.py the agent left in the workspace cannot run first. The
        # workspace becomes importable only once pytest itself has loaded.
        "-I",
        "-B",
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-o",
        "addopts=",
        "-o",
        f"pythonpath={workspace}",
        # The agent controls the workspace: a conftest.py it leaves there must
        # not be able to skip or rewrite the hidden tests. No task has its own.
        "--noconftest",
        ORACLE_DIRNAME,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return OracleResult(passed=False, exit_code=None, output=f"oracle timed out ({timeout_s}s)")
    output = (proc.stdout + proc.stderr)[-OUTPUT_TAIL:]
    passed = proc.returncode == 0 and bool(_PASSED.search(output)) and not _NOT_RUN.search(output)
    return OracleResult(passed=passed, exit_code=proc.returncode, output=output)
