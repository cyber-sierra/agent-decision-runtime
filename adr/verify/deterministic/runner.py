"""Run allow-listed read-only commands for T1 checks.

ADR itself only ever runs commands on this list, in the task's workdir, with no
shell. Anything else goes back to the agent as a required check, so the agent
stays the only actor (design: "Who runs checks").

Even read-only git commands can run code a repository configures (diff.external,
textconv drivers, core.fsmonitor, hooks), so those are switched off on the
command line. On macOS the command also runs under sandbox-exec with network
access and file writes denied. On other platforms there is no OS sandbox yet;
the allow-list and git hardening are the only controls there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# argv prefixes ADR may run. Extra arguments are allowed after the prefix unless
# they appear in _DENIED_ARGS.
ALLOWED: tuple[tuple[str, ...], ...] = (
    ("git", "status"),
    ("git", "diff"),
    ("git", "log"),
    ("git", "show"),
    ("git", "ls-files"),
    ("git", "rev-parse"),
    ("ls",),
)
_DENIED_ARGS = ("--output", "-o", "--ext-diff", "--textconv", "--exec", "--upload-pack")
_GIT_HARDENING = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "diff.external=",
    "--no-optional-locks",
)
_GIT_DIFF_LIKE = ("diff", "show", "log")
_SANDBOX_PROFILE = (
    "(version 1)(allow default)(deny network*)"
    '(deny file-write* (subpath "/"))(allow file-write* (literal "/dev/null"))'
)
_MAX_OUTPUT = 1_000_000
_ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")


class NotAllowed(Exception):
    """The command is not on the read-only allow-list."""


@dataclass(frozen=True)
class RunResult:
    argv: list[str]
    exit_code: int
    stdout: str
    stderr: str
    sandboxed: bool


def check_allowed(argv: list[str]) -> None:
    if not any(tuple(argv[: len(prefix)]) == prefix for prefix in ALLOWED):
        raise NotAllowed(f"not on the read-only allow-list: {' '.join(argv)}")
    for arg in argv:
        if any(arg == d or arg.startswith(d + "=") for d in _DENIED_ARGS):
            raise NotAllowed(f"argument not allowed: {arg}")


def _harden(argv: list[str]) -> list[str]:
    if argv[0] != "git":
        return argv
    sub, rest = argv[1], argv[2:]
    extra = ["--no-ext-diff", "--no-textconv"] if sub in _GIT_DIFF_LIKE else []
    return ["git", *_GIT_HARDENING, sub, *extra, *rest]


def run_read_only(argv: list[str], workdir: Path, timeout_s: float = 10.0) -> RunResult:
    """Run an allow-listed command. Raises NotAllowed, FileNotFoundError for a
    missing workdir, or subprocess.TimeoutExpired."""
    check_allowed(argv)
    if not workdir.is_dir():
        raise FileNotFoundError(f"workdir not found: {workdir}")
    cmd = _harden(argv)
    sandbox = sys.platform == "darwin" and shutil.which("sandbox-exec") is not None
    if sandbox:
        cmd = ["sandbox-exec", "-p", _SANDBOX_PROFILE, *cmd]
    env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
    env.update(GIT_PAGER="cat", GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")
    proc = subprocess.run(
        cmd,
        cwd=workdir,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout_s,
        check=False,
    )
    return RunResult(
        argv=argv,
        exit_code=proc.returncode,
        stdout=proc.stdout[:_MAX_OUTPUT].decode(errors="replace"),
        stderr=proc.stderr[:_MAX_OUTPUT].decode(errors="replace"),
        sandboxed=sandbox,
    )
