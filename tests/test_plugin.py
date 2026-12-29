"""The Claude Code plugin: its hooks point at real checkpoints, its scripts fail
open, and its commands work against a recorded run."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from adr import __version__
from adr.adapters.claude_code.adapter import _NATIVE_EVENTS, _OWN_COMMAND_PREFIX
from adr.cli import build_parser
from adr.core.events import DEFAULT_DEADLINE_MS
from tests.conftest import FIXTURES, TRAJECTORIES

PLUGIN = Path(__file__).parent.parent / "plugin"
HOOKS = FIXTURES / "hooks" / "claude_code"
RUN = json.loads((HOOKS / "user_prompt_submit.json").read_text())["session_id"]
# Python startup and the socket round trip, on top of the checkpoint's deadline.
HOOK_OVERHEAD_S = 3
_HOOK_CMD = re.compile(r'^"\$\{CLAUDE_PLUGIN_ROOT\}/scripts/hook\.sh" (\w+)$')


def _subcommands() -> dict[str, list[str]]:
    sub = next(a for a in build_parser()._actions if a.dest == "command")
    choices: dict[str, list[str]] = {}
    for name, parser in sub.choices.items():  # type: ignore[union-attr]
        checkpoint = next((a for a in parser._actions if a.dest == "checkpoint"), None)
        choices[name] = list(checkpoint.choices) if checkpoint and checkpoint.choices else []
    return choices


def _hooks() -> dict[str, list[dict[str, object]]]:
    data = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())
    return data["hooks"]  # type: ignore[no-any-return]


def test_manifest() -> None:
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == "runtime-verdict"
    assert manifest["version"] == __version__
    # Claude Code names the slash commands after the plugin; the adapter must skip them.
    assert f"/{manifest['name']}:" == _OWN_COMMAND_PREFIX


def test_marketplace_lists_the_plugin() -> None:
    marketplace = json.loads((PLUGIN.parent / ".claude-plugin" / "marketplace.json").read_text())
    (entry,) = marketplace["plugins"]
    assert entry["name"] == "runtime-verdict"
    assert (PLUGIN.parent / entry["source"]).resolve() == PLUGIN.resolve()


def test_hooks_point_at_real_checkpoints() -> None:
    checkpoints = _subcommands()["hook"]
    wired: dict[str, str] = {}
    for event, groups in _hooks().items():
        for group in groups:
            for h in group["hooks"]:  # type: ignore[attr-defined]
                assert h["type"] == "command"
                if event == "SessionStart":
                    assert h["command"] == '"${CLAUDE_PLUGIN_ROOT}/scripts/session-start.sh"'
                    continue
                match = _HOOK_CMD.match(h["command"])
                assert match, h["command"]
                checkpoint = match.group(1)
                assert checkpoint in checkpoints
                # The adapter can render a response for this native event.
                assert event in _NATIVE_EVENTS[checkpoint]  # type: ignore[index]
                # Claude Code must not kill the hook before adr fails open itself.
                assert h["timeout"] >= DEFAULT_DEADLINE_MS[checkpoint] / 1000 + HOOK_OVERHEAD_S
                wired[event] = checkpoint
    assert wired == {
        "UserPromptSubmit": "task_start",
        "PreToolUse": "pre_action",
        "PostToolUse": "post_action",
        "PostToolUseFailure": "post_action",
        "Stop": "pre_completion",
    }


def test_scripts_are_executable() -> None:
    for script in (PLUGIN / "scripts").iterdir():
        assert script.stat().st_mode & stat.S_IXUSR, script


def test_commands_call_real_subcommands() -> None:
    subcommands = _subcommands()
    names = sorted(p.stem for p in (PLUGIN / "commands").glob("*.md"))
    assert names == ["accept", "level", "report", "setup", "status", "why"]
    for path in (PLUGIN / "commands").glob("*.md"):
        for sub in re.findall(r"scripts/run\.sh\"? (\w+)", path.read_text()):
            # `report` comes from a parallel change; run.sh stubs it when missing.
            assert sub in subcommands or sub == "report", (path.name, sub)


def _run(script: str, *args: str, adr_bin: str, stdin: str = "", cwd: Path | None = None) -> str:
    env = {**os.environ, "ADR_BIN": adr_bin}
    proc = subprocess.run(
        [str(PLUGIN / "scripts" / script), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_scripts_without_adr_installed(tmp_path: Path) -> None:
    missing = str(tmp_path / "no-such-adr")
    stdin = (HOOKS / "stop.json").read_text()
    assert _run("hook.sh", "pre_completion", adr_bin=missing, stdin=stdin) == ""
    message = json.loads(_run("session-start.sh", adr_bin=missing))["systemMessage"]
    assert (
        "not on PATH" in message and "uv tool install 'runtime-verdict[anthropic] @ git+" in message
    )
    output = _run("run.sh", "claims", "s1", adr_bin=missing)
    assert (
        "not installed" in output and "uv tool install 'runtime-verdict[anthropic] @ git+" in output
    )


@pytest.fixture
def adr_bin(tmp_path: Path) -> Path:
    """An `adr` for the scripts that runs this checkout."""
    path = tmp_path / "adr"
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m adr.cli "$@"\n')
    path.chmod(0o755)
    return path


@pytest.fixture
def replayed(project: Path) -> Iterator[Path]:
    trajectory = next(p for p in TRAJECTORIES if p.stem == "push_without_verification")
    cmd = [sys.executable, "-m", "adr.cli", "replay", str(trajectory), "--project", str(project)]
    subprocess.run(cmd, check=True, capture_output=True)
    yield project


def test_status_and_why_on_a_replayed_run(replayed: Path, adr_bin: Path) -> None:
    status = _run("run.sh", "claims", "${CLAUDE_SESSION_ID}", adr_bin=str(adr_bin), cwd=replayed)
    lines = status.splitlines()
    assert lines[0].startswith("Run ") and lines[0].endswith("(level: observe)")
    assert re.fullmatch(r"\d+ of \d+ required claims supported", lines[1])
    assert all(line.startswith("- [") for line in lines[2:]) and len(lines) > 2

    why = _run("run.sh", "why", adr_bin=str(adr_bin), cwd=replayed)
    # Replay runs at observe level, so the push was a would-have-blocked.
    assert "last verdict was allow (would have been" in why
    assert "Claim: " in why and "Feedback:" in why and "Guardrails: " in why

    unknown = _run("run.sh", "claims", "nope", adr_bin=str(adr_bin), cwd=replayed)
    assert unknown.strip() == "ADR has recorded nothing for session nope yet."


def test_commands_before_any_run(project: Path, adr_bin: Path) -> None:
    for sub in ("claims", "why"):
        out = _run("run.sh", sub, adr_bin=str(adr_bin), cwd=project)
        assert out.strip() == "ADR has recorded no runs in this project yet."


def test_report_is_stubbed_or_runs(replayed: Path, adr_bin: Path) -> None:
    out = _run("run.sh", "report", "${CLAUDE_SESSION_ID}", adr_bin=str(adr_bin), cwd=replayed)
    assert out.strip()


def test_level_and_setup(project: Path, adr_bin: Path) -> None:
    bin_ = str(adr_bin)
    assert _run("run.sh", "level", adr_bin=bin_, cwd=project).strip() == "advise"
    out = _run("run.sh", "level", "gate", adr_bin=bin_, cwd=project)
    assert "gate" in out and "when it starts" in out  # no daemon running
    assert _run("run.sh", "level", adr_bin=bin_, cwd=project).strip() == "gate"
    out = _run(
        "run.sh",
        "setup",
        "--decomposer-model",
        "anthropic:claude-haiku-5-5",
        "--cost-cap",
        "2",
        adr_bin=bin_,
        cwd=project,
    )
    assert "claude_code: gate" in out and "anthropic:claude-haiku-5-5" in out
    shown = _run("run.sh", "setup", adr_bin=bin_, cwd=project)
    assert "cost_cap_usd: 2.0" in shown
    bad = _run("run.sh", "setup", "--decomposer-model", "gemini:x", adr_bin=bin_, cwd=project)
    assert "unsupported model spec" in bad


def test_level_change_reaches_a_running_session(project: Path, adr_bin: Path) -> None:
    """Advise only advises on a premature stop; after `/runtime-verdict:level gate` the same
    session's next stop is blocked, without restarting anything."""
    bin_ = str(adr_bin)
    os.environ["CLAUDE_PROJECT_DIR"] = str(project)
    try:
        started = json.loads(_run("session-start.sh", adr_bin=bin_))
        assert started["systemMessage"].startswith("ADR on (level: advise)")

        def hook(checkpoint: str, fixture: str) -> dict[str, object]:
            out = _run("hook.sh", checkpoint, adr_bin=bin_, stdin=(HOOKS / fixture).read_text())
            return json.loads(out) if out else {}

        hook("task_start", "user_prompt_submit.json")
        hook("post_action", "post_tool_use_edit.json")  # a change: the claims now apply
        advised = hook("pre_completion", "stop.json")
        assert list(advised) == ["systemMessage"]  # to the user; the stop goes ahead

        assert "from the next event" in _run("run.sh", "level", "gate", adr_bin=bin_, cwd=project)
        blocked = hook("pre_completion", "stop.json")
        assert blocked["decision"] == "block"
        assert "Claim: The original failure no longer happens." in str(blocked["reason"])

        why = _run("run.sh", "why", RUN, adr_bin=bin_, cwd=project)
        assert "last verdict was block" in why
        status = _run("run.sh", "claims", RUN, adr_bin=bin_, cwd=project)
        assert "(level: gate)" in status
    finally:
        os.environ.pop("CLAUDE_PROJECT_DIR")
        subprocess.run([bin_, "stop", "--project", str(project)], capture_output=True)


def test_the_first_session_asks_for_setup(project: Path, adr_bin: Path) -> None:
    """Without a config every model role is off; the user is told, once per session
    start, to run /runtime-verdict:setup. After setup the plain message returns."""
    bin_ = str(adr_bin)
    os.environ["CLAUDE_PROJECT_DIR"] = str(project)
    try:
        first = json.loads(_run("session-start.sh", adr_bin=bin_))["systemMessage"]
        assert first.startswith("ADR on (level: advise), deterministic checks only")
        assert "/runtime-verdict:setup" in first and "critic" in first and "keywords" in first
        # A config without a reconciler still says statements are matched by keywords.
        _run("run.sh", "setup", "--level", "advise", adr_bin=bin_, cwd=project)
        middle = json.loads(_run("session-start.sh", adr_bin=bin_))["systemMessage"]
        assert (
            middle.startswith("ADR on (level: advise).")
            and "matched to claims by keywords" in middle
        )
        _run(
            "run.sh", "setup", "--reconciler-model", "anthropic:claude-haiku-5-5",
            adr_bin=bin_, cwd=project,
        )  # fmt: skip
        later = json.loads(_run("session-start.sh", adr_bin=bin_))["systemMessage"]
        assert later.startswith("ADR on (level: advise).") and "/runtime-verdict:setup" not in later
    finally:
        os.environ.pop("CLAUDE_PROJECT_DIR")
        subprocess.run([bin_, "stop", "--project", str(project)], capture_output=True)
