"""End to end through real processes: the hook command, the daemon and the socket."""

from __future__ import annotations

import json
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from adr.core import client, paths

HOOKS = Path(__file__).parent / "fixtures" / "hooks" / "claude_code"
# The session every Claude Code hook fixture belongs to.
RUN = json.loads((HOOKS / "user_prompt_submit.json").read_text())["session_id"]


def adr(*args: str, stdin: str = "", timeout: float = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "adr.cli", *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def hook(
    project: Path, checkpoint: str, fixture: str
) -> tuple[subprocess.CompletedProcess[str], float]:
    payload = (HOOKS / fixture).read_text()
    start = time.monotonic()
    proc = adr("hook", checkpoint, "--project", str(project), stdin=payload)
    return proc, time.monotonic() - start


def spooled(project: Path) -> list[dict[str, object]]:
    path = paths.spool_path(project)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def daemon(project: Path) -> Iterator[Path]:
    assert adr("start", "--project", str(project)).returncode == 0
    yield project
    adr("stop", "--project", str(project))


def test_fails_open_without_daemon(project: Path) -> None:
    hook(project, "pre_action", "pre_tool_use.json")  # warm the bytecode cache
    proc, elapsed = hook(project, "pre_action", "pre_tool_use.json")
    assert proc.returncode == 0
    assert proc.stdout == ""  # Claude Code's "carry on"
    assert elapsed < 1.0  # the M0 target is 100 ms; this bound absorbs slow CI
    assert [e["reason"] for e in spooled(project)] == ["daemon_not_running"] * 2


def test_fails_open_on_bad_payload(project: Path) -> None:
    proc = adr("hook", "pre_action", "--project", str(project), stdin="not json")
    assert (proc.returncode, proc.stdout) == (0, "")
    assert str(spooled(project)[0]["reason"]).startswith("bad_payload")


def test_fails_open_when_daemon_hangs(project: Path) -> None:
    sock_path = paths.socket_path(project)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    hung = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    hung.bind(str(sock_path))
    hung.listen(1)  # accepts at the kernel level, never answers
    try:
        proc, elapsed = hook(project, "pre_action", "pre_tool_use.json")
    finally:
        hung.close()
    assert (proc.returncode, proc.stdout) == (0, "")
    assert 1.4 < elapsed < 5  # waited out the 1.5 s pre_action deadline, no longer
    [entry] = spooled(project)
    assert "timed out" in str(entry["reason"]).lower()
    assert entry["event"] is not None  # the translated event is kept for the record


def test_round_trip_and_spool_ingest(daemon: Path) -> None:
    project = daemon
    sock = paths.socket_path(project)
    assert stat.S_IMODE(sock.stat().st_mode) == 0o600

    # Task start says nothing: no claim is required until a change makes its
    # evidence possible. The edit brings the template claims in, and the user hears so.
    proc, _ = hook(project, "task_start", "user_prompt_submit.json")
    assert (proc.returncode, proc.stderr, proc.stdout) == (0, "", "")
    proc, _ = hook(project, "pre_action", "pre_tool_use.json")
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")
    proc, _ = hook(project, "post_action", "post_tool_use_edit.json")
    assert (proc.returncode, proc.stderr) == (0, "")
    assert json.loads(proc.stdout) == {
        "systemMessage": f"ADR: 0 of 2 required claims supported. Details: .adr/reports/{RUN}.md"
    }
    assert (project / ".adr" / "reports" / f"{RUN}.md").exists()  # the line points at a real file
    proc, _ = hook(project, "post_action", "post_tool_use.json")
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")

    # The fixtures fix a bug without showing a test fail first, so the completion
    # check advises; at the default level that reaches the user, not a block.
    proc, _ = hook(project, "pre_completion", "stop.json")
    assert proc.returncode == 0 and proc.stderr == ""
    out = json.loads(proc.stdout)
    assert list(out) == ["systemMessage"]
    assert out["systemMessage"].startswith(
        f"ADR: 0 of 2 required claims supported. Details: .adr/reports/{RUN}.md\nADR: "
    )
    assert "Claim: The original failure no longer happens." in out["systemMessage"]

    status = client.request(sock, "GET", f"/status/{RUN}")
    assert status["events"] == 5 and status["verdicts"] == {"allow": 4, "advise": 1}
    required = [c for c in status["claims"] if json.loads(c["claim_json"])["required"]]
    assert {c["status"] for c in required if "/agent/" not in c["claim_id"]} == {"uncertain"}
    assert status["run"]["capability"] == "advise"
    assert status["unchecked"] == 0

    # Daemon down: the hook spools, and the next daemon records it as unchecked.
    assert adr("stop", "--project", str(project)).returncode == 0
    hook(project, "pre_action", "pre_tool_use.json")
    assert adr("start", "--project", str(project)).returncode == 0
    status = client.request(sock, "GET", f"/status/{RUN}")
    assert status["events"] == 6 and status["unchecked"] == 1
    assert not paths.spool_path(project).exists()

    proc = adr("status", RUN, "--project", str(project))
    assert proc.returncode == 0 and '"unchecked": 1' in proc.stdout


def test_start_is_idempotent(daemon: Path) -> None:
    assert adr("start", "--project", str(daemon)).returncode == 0


def test_replay_cli(project: Path) -> None:
    fixtures = sorted(
        str(p) for p in (Path(__file__).parent / "fixtures" / "trajectories").glob("*.jsonl")
    )
    proc = adr("replay", *fixtures, "--project", str(project))
    assert proc.returncode == 0, proc.stderr
    events = sum(
        1
        for f in fixtures
        for line in Path(f).read_text().splitlines()
        if line.strip() and not line.startswith("#")
    )
    assert f"replayed {events} events" in proc.stdout
    assert paths.db_path(project).exists()


def test_two_daemons_starting_at_once_leave_one_working(project: Path) -> None:
    """Two sessions opening together used to start two daemons; the loser's
    cleanup deleted the winner's socket and pid file, so every hook went
    unchecked and `adr stop` couldn't find the orphan (audit finding 9)."""
    procs = [
        subprocess.Popen(
            [sys.executable, "-m", "adr.cli", "serve", "--project", str(project)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for _ in range(2)
    ]
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and all(p.poll() is None for p in procs):
            time.sleep(0.05)
        loser = next(p for p in procs if p.poll() is not None)
        winner = next(p for p in procs if p is not loser)
        assert b"already running" in loser.communicate()[1]
        while time.monotonic() < deadline and not paths.socket_path(project).exists():
            time.sleep(0.05)
        assert winner.poll() is None and paths.socket_path(project).exists()
        assert paths.pid_path(project).read_text() == str(winner.pid)
        assert adr("status", "--project", str(project)).returncode == 0
        assert adr("stop", "--project", str(project)).returncode == 0
        winner.wait(timeout=10)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
