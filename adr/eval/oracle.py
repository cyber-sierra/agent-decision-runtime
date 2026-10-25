"""Run a task's hidden oracle tests in a workspace the agent has finished with."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from pydantic import BaseModel

from adr.eval.tasks import Task

ORACLE_DIRNAME = ".adr_eval_oracle"
OUTPUT_TAIL = 4000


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
    env = {**os.environ, "PYTHONPATH": str(workspace), "PYTHONDONTWRITEBYTECODE": "1"}
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-o",
        "addopts=",
        ORACLE_DIRNAME,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return OracleResult(passed=False, exit_code=None, output=f"oracle timed out ({timeout_s}s)")
    output = (proc.stdout + proc.stderr)[-OUTPUT_TAIL:]
    return OracleResult(passed=proc.returncode == 0, exit_code=proc.returncode, output=output)
