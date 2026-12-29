from __future__ import annotations

import json

import pytest

from adr.verify.deterministic.parsers import detect_runner, output_text, parse_test_run

PYTEST_VERBOSE = """\
tests/test_dates.py::test_parse_z_suffix FAILED                       [ 50%]
tests/test_dates.py::test_parse_plain PASSED                          [100%]
=========================== short test summary info ============================
FAILED tests/test_dates.py::test_parse_z_suffix - ValueError: Invalid isoformat
========================= 1 failed, 1 passed in 0.12s ==========================
"""


def test_pytest_verbose() -> None:
    run = parse_test_run("pytest -v", PYTEST_VERBOSE, exit_code=1)
    assert run is not None
    assert run.cases == {
        "tests/test_dates.py::test_parse_z_suffix": "failed",
        "tests/test_dates.py::test_parse_plain": "passed",
    }
    assert (run.passed, run.failed, run.ok, run.scope) == (1, 1, False, "suite")


def test_pytest_quiet_with_named_test_uses_the_summary() -> None:
    run = parse_test_run("pytest tests/test_x.py::test_a -q", ".\n1 passed in 0.03s\n", None)
    assert run is not None
    assert run.cases == {"tests/test_x.py::test_a": "passed"}
    assert run.ok and run.scope == "targeted"


def test_pytest_quiet_failure_names_tests_from_short_summary() -> None:
    out = "F.\nFAILED tests/t.py::test_b - assert 1 == 2\n1 failed, 1 passed in 0.1s\n"
    run = parse_test_run("python -m pytest -q", out, None)
    assert run is not None
    assert run.cases == {"tests/t.py::test_b": "failed"}
    assert not run.ok


JEST = """\
 PASS  src/upload.test.ts
  upload
    ✓ accepts a file (5 ms)
    ✕ marks the upload completed (12 ms)
Tests:       1 failed, 1 passed, 2 total
"""


def test_jest() -> None:
    run = parse_test_run("npx jest src/upload.test.ts", JEST, exit_code=1)
    assert run is not None
    assert run.cases == {"accepts a file": "passed", "marks the upload completed": "failed"}
    assert (run.passed, run.failed, run.scope) == (1, 1, "targeted")


GO = """\
=== RUN   TestUpload
--- PASS: TestUpload (0.00s)
=== RUN   TestComplete
--- FAIL: TestComplete (0.01s)
FAIL
FAIL\texample.com/upload\t0.02s
"""


def test_go() -> None:
    run = parse_test_run("go test ./...", GO, exit_code=1)
    assert run is not None
    assert run.cases == {"TestUpload": "passed", "TestComplete": "failed"}
    assert run.scope == "suite" and not run.ok


@pytest.mark.parametrize(
    ("command", "output"),
    [
        ("go test ./...", "?   \texample.com/app\t[no test files]\n"),
        ("pytest --collect-only -q", "2 tests collected in 0.01s\n"),
        ("pytest -q 2>&1 | head -3", "..F\n"),  # the pipe exits 0, the summary is cut off
    ],
)
def test_a_run_that_passed_no_tests_is_not_ok(command: str, output: str) -> None:
    run = parse_test_run(command, output, 0)
    assert run is not None and not run.ok


def test_go_without_verbose_counts_ok_packages() -> None:
    run = parse_test_run("go test ./...", "ok  \texample.com/app\t0.01s\n", 0)
    assert run is not None and run.ok and run.passed == 1


@pytest.mark.parametrize(
    ("command", "runner", "scope"),
    [
        ("pytest -q", "pytest", "suite"),
        ("cd app && python3 -m pytest tests/test_x.py", "pytest", "targeted"),
        ("pytest -k upload", "pytest", "targeted"),
        ("CI=1 npm test", "jest", "suite"),
        ("yarn test -t 'uploads'", "jest", "targeted"),
        ("pnpm run test", "jest", "suite"),
        ("go test -run TestUpload ./...", "go", "targeted"),
        ("go test ./pkg/upload", "go", "targeted"),
        (".venv/bin/pytest", "pytest", "suite"),
        ("uv run pytest -q", "pytest", "suite"),
        ("timeout 300 poetry run pytest tests/test_a.py", "pytest", "targeted"),
        ("git stash && pytest -q; git stash pop", "pytest", "suite"),
        ("pytest tests/unit/payments/", "pytest", "targeted"),
        ("python3 -m pytest -q -W error::RuntimeWarning", "pytest", "suite"),
        ("python3 -I -m pytest -q tests 2>&1 | tail -5", "pytest", "suite"),  # a live run
        ("python -W error -X dev -Bm pytest tests/test_x.py", "pytest", "targeted"),
        ("python -Wignore -mpytest -q", "pytest", "suite"),
        ("pytest tests", "pytest", "suite"),
        ("npx jest src/payments", "jest", "targeted"),
        ("go test ./internal/payments/...", "go", "targeted"),
        ("git diff\npython3 -m pytest -q", "pytest", "suite"),
        ("python3 -m pytest -q 2>&1 | tail -5", "pytest", "suite"),
        ("pytest -q > out.txt", "pytest", "suite"),
        ("python3 -m pytest \\\n  tests/test_a.py", "pytest", "targeted"),
    ],
)
def test_detection_and_scope(command: str, runner: str, scope: str) -> None:
    detected = detect_runner(command)
    assert detected is not None and detected[0] == runner
    run = parse_test_run(command, "", 0)
    assert run is not None and run.scope == scope


@pytest.mark.parametrize(
    "command", ["ls -la", "git push", "echo pytest", "cat pytest.ini", "grep -r jest src"]
)
def test_non_test_commands(command: str) -> None:
    assert parse_test_run(command, "", 0) is None


def test_claude_code_json_output() -> None:
    raw = json.dumps({"stdout": "2 passed in 0.1s\n", "stderr": "", "interrupted": False})
    assert output_text(raw).startswith("2 passed")
    run = parse_test_run("pytest -q", raw, 0)
    assert run is not None and run.passed == 2 and run.ok


def test_task_env_and_mocha() -> None:
    """adr eval's SWE-bench tasks run tests through task-env; NodeBB uses mocha."""
    assert detect_runner("task-env go test ./...") == ("go", ["./..."])
    out = (
        "  translator\n    ✔ should translate\n    1) should escape\n\n"
        "  12 passing (3s)\n  1 failing\n"
    )
    run = parse_test_run("task-env npx mocha test/translator.js", out, 1)
    assert run is not None and (run.passed, run.failed, run.scope) == (12, 1, "targeted")
    assert not run.ok
    passing = parse_test_run("task-env npx mocha test/translator.js", "  3 passing (1s)\n", 0)
    assert passing is not None and passing.ok


def test_a_runner_inside_sh_c_is_found_and_quotes_stay_whole() -> None:
    """Agents wrap slow suites in `sh -c '... | filter'` (seen on SWE-bench Pro)."""
    assert detect_runner("task-env sh -c 'go test ./... 2>&1 | grep -v taglib'") == (
        "go",
        ["./...", "2>&1"],
    )
    assert detect_runner('bash -lc "pytest -q | tail -3"') == ("pytest", ["-q"])
    assert detect_runner("echo 'pytest; go test' && ls") is None  # quoted text isn't a command
