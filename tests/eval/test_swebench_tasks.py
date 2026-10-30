"""SWE-bench Pro task source, with downloads and Docker stubbed out."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from adr.eval import swebench
from adr.eval.tasks import discover

ID = "instance_x"
FILES = {
    "instruction.md": b"Fix the thing.",
    "task.toml": b'[agent]\ntimeout_sec = 3000.0\n[environment]\ndocker_image = "img:x"\n',
    "tests/test.sh": b"echo test",
    "tests/run_script.sh": b"echo run",
    "tests/parser.py": b"print()",
    "tests/config.json": b"{}",
    "tests/test_patch.patch": b"",
}


def _fake_download(monkeypatch: pytest.MonkeyPatch, tamper: str | None = None) -> list[str]:
    sums = "".join(
        f"{hashlib.sha256(data).hexdigest()}  tasks/{ID}/{name}\n" for name, data in FILES.items()
    )
    fetched: list[str] = []

    def download(path: str) -> bytes:
        fetched.append(path)
        if path == "SHA256SUMS":
            return sums.encode()
        name = path.split(f"tasks/{ID}/", 1)[1]
        return b"tampered" if name == tamper else FILES[name]

    monkeypatch.setattr(swebench, "_download", download)
    return fetched


def test_task_files_are_verified_and_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched = _fake_download(monkeypatch)
    root = swebench.fetch_task_files(ID, tmp_path)
    assert (root / "tests" / "test.sh").read_bytes() == b"echo test"
    assert swebench.task_settings(root) == ("img:x", 3000.0)
    count = len(fetched)
    swebench.fetch_task_files(ID, tmp_path)
    assert len(fetched) == count  # cached and still matching: no new downloads


def test_a_file_with_the_wrong_checksum_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_download(monkeypatch, tamper="tests/test.sh")
    with pytest.raises(ValueError, match="checksum mismatch"):
        swebench.fetch_task_files(ID, tmp_path)


def test_dev_splits_load_and_held_out_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(swebench, "fetch_task_files", lambda i, cache=None: _task_root(tmp_path))
    first = swebench.load_manifest("dev")["splits"]["tuning"][0]
    [task] = discover("swebench-pro:tuning", [first])
    assert task.image == "img:x" and task.timeout_s == 3000.0
    assert task.prompt.startswith("Fix the thing.") and "task-env" in task.prompt
    with pytest.raises(ValueError, match="unknown SWE-bench Pro split"):
        discover("swebench-pro:heldout")


def _task_root(tmp_path: Path) -> Path:
    root = tmp_path / "task"
    for name, data in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    return root


def _completed(
    stdout: str = "", stderr: str = "", code: int = 0
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout, stderr)


def test_task_env_maps_the_directory_into_the_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(swebench, "_docker", lambda *a, **k: calls.append(a) or _completed())
    ws = tmp_path / "ws"
    ws.mkdir()
    bin_dir = swebench.start_env("img:x", "/app", ws, tmp_path / "bin")
    run = calls[0]
    assert "--network" in run and run[run.index("--network") + 1] == "none"
    assert f"{ws}:/app" in run
    script = (bin_dir / "task-env").read_text()
    sub = ws / "pkg"
    sub.mkdir()
    fake_docker = tmp_path / "fakebin"
    fake_docker.mkdir()
    (fake_docker / "docker").write_text('#!/bin/sh\necho "$@"\n')
    (fake_docker / "docker").chmod(0o755)
    out = subprocess.run(
        [str(bin_dir / "task-env"), "go", "test", "./..."],
        cwd=sub,
        env={"PATH": f"{fake_docker}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip() == f"exec -i -w /app/pkg {swebench.container_name(ws)} go test ./..."
    assert "task-env" in str(bin_dir / "task-env") and script.startswith("#!/bin/sh")


def test_grading_reads_the_reward(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    replies = iter(
        [
            _completed("...\nADR_REWARD=1\n"),
            _completed("...\nADR_REWARD=0\n"),
            _completed("", "error: patch failed", 3),
        ]
    )
    monkeypatch.setattr(swebench, "_docker", lambda *a, **k: next(replies))
    root = _task_root(tmp_path)
    assert swebench.grade("img:x", root, "diff", 10)[0] is True
    assert swebench.grade("img:x", root, "diff", 10)[0] is False
    resolved, output = swebench.grade("img:x", root, "diff", 10)
    assert not resolved and "did not apply" in output


def test_a_failed_pull_is_an_error_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(swebench, "_docker", lambda *a, **k: _completed("", "denied", 1))
    with pytest.raises(RuntimeError, match="docker pull"):
        swebench.copy_repo("img:x", tmp_path)


def test_the_agents_container_is_stopped_before_grading(
    tmp_path: Path, short_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Background test runs the agent left in its container must not share the
    machine with the grader: timing-sensitive hidden tests fail under that load."""
    import subprocess as sp

    from adr.eval.arms import ARMS
    from adr.eval.runner import EvalSettings, run_suite
    from adr.eval.tasks import Task

    from .conftest import FakeAgent

    order: list[str] = []

    def copy_repo(image: str, workspace: Path) -> str:
        (workspace / "app.py").write_text("x = 1\n")
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
            sp.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                cwd=workspace,
                check=True,
            )
        return "/app"

    def start_env(image: str, repo_dir: str, workspace: Path, bin_dir: Path) -> Path:
        bin_dir.mkdir(parents=True, exist_ok=True)
        return bin_dir

    def grade(image: str, root: Path, patch: str, timeout_s: float) -> tuple[bool, str]:
        order.append("grade")
        return "x = 2" in patch, "ADR_REWARD=1"

    monkeypatch.setattr(swebench, "copy_repo", copy_repo)
    monkeypatch.setattr(swebench, "start_env", start_env)
    monkeypatch.setattr(swebench, "stop_env", lambda workspace: order.append("stop"))
    monkeypatch.setattr(swebench, "grade", grade)
    task = Task(name="sbp", path=tmp_path, prompt="p", task_type=None, timeout_s=60, image="img:x")
    agent = FakeAgent(lambda request: (request.workdir / "app.py").write_text("x = 2\n"))
    settings = EvalSettings(
        out=tmp_path / "out.jsonl", plugin_dir=Path("/plugin"), workspace_root=short_tmp
    )
    [result] = run_suite([task], [ARMS["off"]], 1, agent, settings)
    assert result.error is None and result.oracle_passed
    assert order[:2] == ["stop", "grade"]  # stopped first; the finally's second stop is harmless
