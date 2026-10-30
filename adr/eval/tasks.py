"""Benchmark tasks: ``adr/eval/tasks/<suite>/<name>/``.

Each task directory holds:

- ``task.yaml``: the prompt the agent gets, plus ``task_type`` and ``timeout_s``.
- ``repo/``: the code the agent works on. It is copied into a throwaway
  workspace for every run, so the agent never touches the original.
- ``oracle/``: hidden tests. They are copied into the workspace only after the
  agent has finished, and they decide whether the run succeeded.

``--suite swebench-pro:<split>`` loads SWE-bench Pro tasks from the development
manifest instead (adr/eval/swebench.py): split is tuning, validation or spare.
The held-out set can't be loaded here; M3 runs it.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

TASKS_ROOT = Path(__file__).parent / "tasks"


class TaskSpec(BaseModel):
    """What ``task.yaml`` may say."""

    model_config = ConfigDict(extra="forbid")

    prompt: str
    task_type: str | None = None
    timeout_s: float = Field(default=900, gt=0)


class Task(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    path: Path  # our task's directory, or a SWE-bench task's cached grader files
    prompt: str
    task_type: str | None
    timeout_s: float
    image: str | None = None  # a SWE-bench Pro task: its container image

    @property
    def repo(self) -> Path:
        return self.path / "repo"

    @property
    def oracle(self) -> Path:
        return self.path / "oracle"


def suite_dir(suite: str) -> Path:
    """A suite name under adr/eval/tasks/, or a path to a suite directory."""
    as_path = Path(suite)
    if as_path.is_dir():
        return as_path
    path = TASKS_ROOT / suite
    if not path.is_dir():
        known = sorted(p.name for p in TASKS_ROOT.iterdir() if p.is_dir())
        raise ValueError(f"unknown suite {suite!r}; known suites: {', '.join(known)}")
    return path


def load_task(path: Path) -> Task:
    spec_file = path / "task.yaml"
    try:
        spec = TaskSpec.model_validate(yaml.safe_load(spec_file.read_text()) or {})
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise ValueError(f"{spec_file}: {exc}") from exc
    for part in ("repo", "oracle"):
        if not (path / part).is_dir():
            raise ValueError(f"task {path.name}: missing {part}/")
    return Task(
        name=path.name,
        path=path,
        prompt=spec.prompt.strip(),
        task_type=spec.task_type,
        timeout_s=spec.timeout_s,
    )


SWEBENCH_PREFIX = "swebench-pro:"


def swebench_tasks(split: str, names: list[str] | None = None) -> list[Task]:
    """SWE-bench Pro tasks from a development split, in manifest order."""
    from adr.eval import swebench

    splits = swebench.load_manifest("dev")["splits"]
    if split not in splits:
        raise ValueError(f"unknown SWE-bench Pro split {split!r}; known: {', '.join(splits)}")
    ids = list(splits[split])
    if names is not None:
        unknown = [n for n in names if n not in ids]
        if unknown:
            raise ValueError(f"not in split {split}: {', '.join(unknown)}")
        ids = names
    tasks = []
    for instance_id in ids:
        root = swebench.fetch_task_files(instance_id)
        image, timeout_s = swebench.task_settings(root)
        prompt = (root / "instruction.md").read_text().strip() + swebench.ENV_NOTE
        tasks.append(
            Task(
                name=instance_id,
                path=root,
                prompt=prompt,
                task_type=None,
                timeout_s=timeout_s,
                image=image,
            )
        )
    return tasks


def discover(suite: str, names: list[str] | None = None) -> list[Task]:
    """The suite's tasks in name order, or just ``names`` (in the order given)."""
    if suite.startswith(SWEBENCH_PREFIX):
        return swebench_tasks(suite[len(SWEBENCH_PREFIX) :], names)
    root = suite_dir(suite)
    found = {p.name: p for p in root.iterdir() if (p / "task.yaml").is_file()}
    if names is None:
        return [load_task(found[name]) for name in sorted(found)]
    unknown = [n for n in names if n not in found]
    if unknown:
        raise ValueError(
            f"unknown task(s) in suite {root.name}: {', '.join(unknown)};"
            f" known: {', '.join(sorted(found))}"
        )
    return [load_task(found[name]) for name in names]
