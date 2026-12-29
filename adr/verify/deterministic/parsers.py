"""Turn test-runner output into per-test evidence. Deterministic: no model calls.

Supports pytest, jest (and npm/yarn/pnpm test, parsed as jest) and go test.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from typing import Literal

Runner = Literal["pytest", "jest", "go"]
TestStatus = Literal["passed", "failed", "skipped"]
Scope = Literal["suite", "targeted"]


@dataclass
class TestRun:
    runner: Runner
    command: str
    scope: Scope
    exit_code: int | None
    cases: dict[str, TestStatus] = field(default_factory=dict)
    passed: int = 0
    failed: int = 0
    # The directory outside the workdir it ran in, such as a copy of the original
    # code the agent made to show the bug; None for a run of the working tree.
    elsewhere: str | None = None

    @property
    def ok(self) -> bool:
        # A run that passed no tests shows nothing: `go test` with no test files,
        # `pytest --collect-only`, or a summary cut off by `| head`.
        exit_ok = self.exit_code is None or self.exit_code == 0
        return exit_ok and self.failed == 0 and self.passed > 0

    def failing(self) -> list[str]:
        return [name for name, s in self.cases.items() if s == "failed"]

    def passing(self) -> list[str]:
        return [name for name, s in self.cases.items() if s == "passed"]


def output_text(raw: str) -> str:
    """Claude Code sends a shell result as JSON with stdout and stderr; other
    harnesses send plain text."""
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw
    if isinstance(data, dict) and ("stdout" in data or "stderr" in data):
        return f"{data.get('stdout') or ''}\n{data.get('stderr') or ''}"
    return raw


def _tokens(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


_HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?")


def _strip_heredocs(command: str) -> str:
    """Drop heredoc bodies: their lines are a script's text, not commands."""
    kept: list[str] = []
    ends: list[str] = []
    for line in command.split("\n"):
        if ends:
            if line.strip() == ends[0]:
                ends.pop(0)
            continue
        kept.append(line)
        ends.extend(_HEREDOC.findall(line))
    return "\n".join(kept)


def _split_unquoted(text: str) -> list[str]:
    """Split on && || ; | and newlines outside quotes, so `sh -c 'a | b'` stays whole."""
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"' and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 1
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == "\\" and i + 1 < len(text):
            buf.append(text[i : i + 2])
            i += 1
        elif text.startswith(("&&", "||"), i):
            parts.append("".join(buf))
            buf = []
            i += 1
        elif ch in ";|\n":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def segments(command: str) -> list[list[str]]:
    """Split a shell command on && ; || | and newlines into token lists, in
    order, leaving quoted text whole. A backslash-newline continues the line;
    heredoc bodies are skipped."""
    text = _strip_heredocs(command.replace("\\\n", " "))
    return [t for t in (_tokens(p) for p in _split_unquoted(text)) if t]


_WRAPPERS: tuple[tuple[str, ...], ...] = (
    ("uv", "run"),
    ("poetry", "run"),
    ("pipenv", "run"),
    ("hatch", "run"),
    ("pdm", "run"),
    ("env",),
    ("time",),
    ("command",),
    ("task-env",),  # adr eval's SWE-bench tasks: runs the command in the task's container
)


def command_words(seg: list[str]) -> list[str]:
    """The segment from the command itself: drop VAR=1 prefixes and wrappers such
    as `uv run` and `timeout 60`."""
    words = list(seg)
    while words:
        if "=" in words[0] and not words[0].startswith("-"):
            words = words[1:]
        elif words[0] == "timeout" and len(words) > 1:
            words = words[2:]
        elif any(tuple(words[: len(w)]) == w for w in _WRAPPERS):
            words = words[next(len(w) for w in _WRAPPERS if tuple(words[: len(w)]) == w) :]
        else:
            return words
    return words


_SHELLS = ("sh", "bash", "zsh", "dash")


def python_module(args: list[str]) -> list[str]:
    """The module a python command runs with -m, then its arguments; empty when it
    runs a script or -c. Interpreter flags may come first: `python -I -m pytest`,
    `python -W error -Bm pytest`."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        for n, flag in enumerate(args[i][1:], start=2):
            if flag not in "mcWX":  # these four take a value: the rest of the word or the next
                continue
            attached = args[i][n:]
            if flag == "m":
                return [attached, *args[i + 1 :]] if attached else args[i + 1 :]
            if flag == "c":
                return []
            i += 0 if attached else 1
            break
        i += 1
    return []


def segment_runner(seg: list[str]) -> tuple[Runner, list[str]] | None:
    """The test runner one command segment invokes, and its arguments."""
    words = command_words(seg)
    if not words:
        return None
    base, rest = words[0].rsplit("/", 1)[-1], words[1:]
    if base in _SHELLS:  # sh -c 'go test ./... | tail': the runner is inside
        flag = next((a for a in rest if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", a)), None)
        if flag is not None:
            inner = next((a for a in rest[rest.index(flag) + 1 :] if not a.startswith("-")), None)
            return detect_runner(inner) if inner is not None else None
    if base in ("pytest", "py.test"):
        return "pytest", rest
    if base.startswith("python") and (module := python_module(rest))[:1] == ["pytest"]:
        return "pytest", module[1:]
    if base in ("jest", "vitest", "mocha"):  # mocha's spec output parses the same way
        return "jest", rest
    if base in ("npm", "yarn", "pnpm") and rest[:1] in (["test"], ["t"]):
        return "jest", rest[1:]
    if base in ("npm", "pnpm", "yarn") and rest[:2] == ["run", "test"]:
        return "jest", rest[2:]
    if base == "npx" and rest[:1] in (["jest"], ["vitest"], ["mocha"]):
        return "jest", rest[1:]
    if base == "go" and rest[:1] == ["test"]:
        return "go", rest[1:]
    return None


def detect_runner(command: str) -> tuple[Runner, list[str]] | None:
    """The first test runner a shell command invokes, and that segment's arguments."""
    for seg in segments(command):
        found = segment_runner(seg)
        if found:
            return found
    return None


# Options whose value is the next word, so the value isn't read as a path.
_VALUE_OPTS: dict[Runner, frozenset[str]] = {
    "pytest": frozenset(
        [
            "-k",
            "-m",
            "-W",
            "-p",
            "-o",
            "-c",
            "-r",
            "-n",
            "--tb",
            "--rootdir",
            "--basetemp",
            "--maxfail",
            "--deselect",
            "--ignore",
            "--confcutdir",
            "--durations",
            "--junitxml",
            "--log-level",
            "--timeout",
        ]
    ),
    "jest": frozenset(
        [
            "-t",
            "-c",
            "-w",
            "--testNamePattern",
            "--config",
            "--maxWorkers",
            "--reporters",
            "--testTimeout",
            "--selectProjects",
            "--shard",
        ]
    ),
    "go": frozenset(
        [
            "-run",
            "-skip",
            "-count",
            "-timeout",
            "-p",
            "-parallel",
            "-tags",
            "-bench",
            "-coverprofile",
            "-covermode",
            "-coverpkg",
            "-o",
            "-exec",
            "-ldflags",
            "-gcflags",
        ]
    ),
}
# Paths that mean "everything", not one folder or file.
_WHOLE_SUITE = frozenset({".", "./", "tests", "tests/", "test", "test/", "./tests", "./..."})


# A shell redirection word: 2>&1, >out.txt, &>log, <in. A bare > or < takes the
# next word as its file.
_REDIRECTION = re.compile(r"^(?:\d*[<>]{1,2}|&>{1,2})(.*)$")


def positional(runner: Runner, args: list[str]) -> list[str]:
    """The test paths or packages a command names, without option values or
    shell redirections."""
    out: list[str] = []
    skip = False
    for a in args:
        redirection = _REDIRECTION.match(a)
        if skip:
            skip = False
        elif redirection:
            skip = not redirection.group(1)
        elif a in _VALUE_OPTS[runner]:
            skip = True
        elif not a.startswith("-"):
            out.append(a)
    return out


def _scope(runner: Runner, args: list[str]) -> Scope:
    flags = {a.split("=", 1)[0] for a in args if a.startswith("-")}
    selecting = {
        "pytest": {"-k", "-m", "--lf", "--last-failed"},
        "jest": {"-t", "--testNamePattern", "--onlyChanged", "-o"},
        "go": {"-run"},
    }[runner]
    targeted = bool(flags & selecting) or any(
        p not in _WHOLE_SUITE for p in positional(runner, args)
    )
    return "targeted" if targeted else "suite"


_PYTEST_CASE = re.compile(r"^(\S+::\S+?)\s+(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b", re.M)
_PYTEST_SHORT = re.compile(r"^(FAILED|ERROR)\s+(\S+::\S+)", re.M)
_PYTEST_SUMMARY = re.compile(r"(\d+) (passed|failed|errors?|skipped)")
_PYTEST_STATUS: dict[str, TestStatus] = {
    "PASSED": "passed",
    "XPASS": "passed",
    "FAILED": "failed",
    "ERROR": "failed",
    "SKIPPED": "skipped",
    "XFAIL": "skipped",
}


def _parse_pytest(text: str, args: list[str], run: TestRun) -> None:
    for name, status in _PYTEST_CASE.findall(text):
        run.cases[name] = _PYTEST_STATUS[status]
    for _status, name in _PYTEST_SHORT.findall(text):
        run.cases[name] = "failed"
    summary = [ln for ln in text.splitlines() if re.search(r"\bin [\d.]+s\b", ln)]
    if summary:
        for count, word in _PYTEST_SUMMARY.findall(summary[-1]):
            if word == "passed":
                run.passed = int(count)
            elif word in ("failed", "error", "errors"):
                run.failed += int(count)
    # pytest -q prints no per-test lines. When the command named exactly the
    # tests that ran, the summary settles each of them.
    named = [a for a in positional("pytest", args) if "::" in a]
    if not run.cases and named and run.passed + run.failed == len(named):
        if run.failed == 0:
            run.cases = {n: "passed" for n in named}
        elif run.passed == 0:
            run.cases = {n: "failed" for n in named}


_JEST_PASS = re.compile(r"^\s*[✓✔√]\s+(.+?)(?:\s+\(\d+(?:\.\d+)?\s*m?s\))?\s*$", re.M)
_JEST_FAIL = re.compile(r"^\s*[✕✗×]\s+(.+?)(?:\s+\(\d+(?:\.\d+)?\s*m?s\))?\s*$", re.M)
_JEST_SUMMARY = re.compile(r"^Tests:\s+(.*)$", re.M)


def _parse_jest(text: str, run: TestRun) -> None:
    for name in _JEST_PASS.findall(text):
        run.cases[name] = "passed"
    for name in _JEST_FAIL.findall(text):
        run.cases[name] = "failed"
    m = _JEST_SUMMARY.search(text)
    mocha = re.findall(r"^\s*(\d+) (passing|failing)\b", text, re.M)
    if m:
        for count, word in re.findall(r"(\d+) (passed|failed)", m.group(1)):
            setattr(run, word, int(count))
    elif mocha:  # mocha's spec reporter: "12 passing (3s)" and "2 failing"
        run.passed = sum(int(n) for n, word in mocha if word == "passing")
        run.failed = sum(int(n) for n, word in mocha if word == "failing")
    else:
        run.passed = len(run.passing())
        run.failed = len(run.failing())


_GO_CASE = re.compile(r"^\s*--- (PASS|FAIL|SKIP): (\S+)", re.M)
_GO_STATUS: dict[str, TestStatus] = {"PASS": "passed", "FAIL": "failed", "SKIP": "skipped"}


def _parse_go(text: str, run: TestRun) -> None:
    for status, name in _GO_CASE.findall(text):
        run.cases[name] = _GO_STATUS[status]
    # Without -v, go test prints one `ok  pkg` line per passing package and no
    # per-test lines; `?  pkg [no test files]` counts as nothing.
    run.passed = max(len(run.passing()), len(re.findall(r"^ok\s+\S+", text, re.M)))
    run.failed = len(run.failing()) + len(re.findall(r"^FAIL\s+\S+.*\[build failed\]", text, re.M))


_PYTEST_SUMMARY_LINE = re.compile(
    r"^.*\d+ (?:passed|failed|errors?|skipped)\b.*\bin [\d.]+s\b.*$", re.M
)


def split_pytest_output(text: str) -> list[str]:
    """One chunk per pytest run in the output, each ending at its summary line.
    Text after the last summary belongs to no run."""
    chunks, start = [], 0
    for m in _PYTEST_SUMMARY_LINE.finditer(text):
        chunks.append(text[start : m.end()])
        start = m.end()
    return chunks


def build_test_run(
    runner: Runner, args: list[str], command: str, text: str, exit_code: int | None
) -> TestRun:
    """A test run from one runner invocation's arguments and output text."""
    run = TestRun(runner=runner, command=command, scope=_scope(runner, args), exit_code=exit_code)
    if runner == "pytest":
        _parse_pytest(text, args, run)
    elif runner == "jest":
        _parse_jest(text, run)
    else:
        _parse_go(text, run)
    return run


def parse_test_run(command: str, raw_output: str, exit_code: int | None) -> TestRun | None:
    """Parse a shell command's output as a test run, or None if it isn't one."""
    detected = detect_runner(command)
    if detected is None:
        return None
    runner, args = detected
    return build_test_run(runner, args, command, output_text(raw_output), exit_code)
