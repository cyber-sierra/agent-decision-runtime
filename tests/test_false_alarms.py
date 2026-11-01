"""The gate's false alarms from recorded eval runs, each pinned: proof run on a copy
of the original code, failures that predate the change, tests disabled to get a
green run, and critic claims that repeat a check."""

from __future__ import annotations

import subprocess
from pathlib import Path

from adr.claims.decomposer import validate
from adr.critic.critic import Critic
from adr.policy.schema import DecomposerPolicy
from adr.verify.catalog import CATALOG, CheckContext, NoParams
from adr.verify.deterministic import rules
from adr.verify.deterministic.ledger import Ledger
from adr.verify.gateway import FakeModel
from tests.test_decomposer_runtime import _claim
from tests.verify.test_rules import _post

WORK = Path("/private/tmp/adr-eval-pagination-x")
SCRATCH = "/private/tmp/claude-501/x/scratchpad"
FAIL = "F.\nFAILED tests/test_paging.py::test_last_page - assert 2 == 3\n1 failed, 1 passed in 0.1s"
PASS = "..\n2 passed in 0.1s"


def _ledger(*calls: tuple[str, str, int], edit: bool = True) -> Ledger:
    ledger = Ledger(WORK)
    if edit:
        ledger.add(_post("Edit", files=[str(WORK / "app/paging.py")]), None)
    for command, output, code in calls:
        ledger.add(_post("Bash", command=command, exit_code=code), output)
    return ledger


def test_a_failure_in_a_copy_of_the_original_code_proves_the_bug() -> None:
    # Recorded: the agent copied HEAD to its scratch folder and ran the tests there.
    ledger = _ledger(
        (f'S={SCRATCH} && git show HEAD:app/paging.py > "$S/orig/app/paging.py"', "", 0),
        (f'cd "{SCRATCH}/orig" && python3 -m pytest -q tests/test_paging.py', FAIL, 1),
        ("python3 -m pytest -q tests/test_paging.py", PASS, 0),
    )
    result = rules.test_failed_then_passed(ledger)
    assert result.status == "supported"
    assert "failed in a copy outside the working tree" in result.reason
    # The write into the copy is not a change to the working tree.
    assert [e.kind for e in ledger.entries] == ["change", "test_run", "test_run"]


def test_rerunning_the_copy_after_the_fix_is_not_a_failure_of_the_fix() -> None:
    # Recorded: "Run 3: ORIGINAL again" read as "still fails after your last change".
    ledger = _ledger(
        ("python3 -m pytest -q tests/test_paging.py", PASS, 0),
        (f"git archive HEAD | tar -x -C {SCRATCH}/orig", "", 0),
        (f'S={SCRATCH} && (cd "$S/orig" && python3 -m pytest -q tests/test_paging.py)', FAIL, 1),
    )
    assert rules.test_failed_then_passed(ledger).status == "supported"
    assert rules.test_passes_after_last_change(ledger).status == "supported"


def test_a_subshell_cd_ends_with_the_subshell() -> None:
    ledger = _ledger(
        (f"(cd {SCRATCH}/orig && pytest -q tests/test_paging.py); pytest -q", FAIL + "\n" + PASS, 0)
    )
    [copy] = ledger.copy_runs()
    [here] = ledger.test_runs()
    assert copy.test_run is not None and copy.test_run.elsewhere == f"{SCRATCH}/orig"
    assert here.test_run is not None and here.test_run.ok


def test_without_a_workdir_every_run_counts_as_before() -> None:
    ledger = Ledger()
    ledger.add(_post("Bash", command=f"cd {SCRATCH} && pytest -q", exit_code=1), FAIL)
    assert ledger.copy_runs() == [] and len(ledger.test_runs()) == 1


SUITE_BAD = "FAILED tests/test_tags.py::test_taglib - x\n1 failed, 40 passed in 1.0s"
SUITE_NEW = (
    "FAILED tests/test_tags.py::test_taglib - x\nFAILED tests/test_paging.py::test_last_page - y\n"
    "2 failed, 39 passed in 1.0s"
)


def test_a_failure_that_predates_the_change_is_not_a_regression() -> None:
    # Recorded: TestTagLib failed before the change too; the agent hunted it for 50 minutes.
    ledger = _ledger(("pytest -q", SUITE_BAD, 1), edit=False)
    ledger.add(_post("Edit", files=[str(WORK / "app/paging.py")]), None)
    ledger.add(_post("Bash", command="pytest -q", exit_code=1), SUITE_BAD)
    result = rules.suite_passes_after_last_change(ledger)
    assert result.status == "supported" and "also failed before it" in result.reason
    ledger.add(_post("Bash", command="pytest -q", exit_code=1), SUITE_NEW)
    result = rules.suite_passes_after_last_change(ledger)
    assert result.status == "refuted"
    assert "test_last_page (new; the others failed before your change too)" in result.reason


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests/test_a.py").write_text(
        "def test_one():\n    assert 1\n\ndef test_two():\n    assert 2\n"
    )
    (repo / "tests/test_b.py").write_text("def test_b():\n    assert 1\n")
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "add", ".")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "init")
    return repo


def _disabled(repo: Path | None) -> rules.RuleResult:
    ctx = CheckContext(ledger=Ledger(), workdir=repo)
    return CATALOG["no_tests_disabled"].evaluate(NoParams(), ctx)


def test_no_tests_disabled(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    assert _disabled(repo).status == "supported"
    a = repo / "tests/test_a.py"
    a.write_text("def test_one_renamed():\n    assert 1\n\ndef test_two():\n    assert 2\n")
    assert _disabled(repo).status == "supported"  # a rename keeps the count
    a.write_text("def test_two():\n    assert 2\n")
    assert "removed tests from tests/test_a.py" in _disabled(repo).reason
    _git(repo, "checkout", "--", "tests/test_a.py")
    a.write_text("import pytest\n\n@pytest.mark.skip\n" + a.read_text())
    assert "added a skip to tests/test_a.py" in _disabled(repo).reason
    _git(repo, "checkout", "--", "tests/test_a.py")
    (repo / "tests/test_b.py").unlink()
    assert _disabled(repo).status == "refuted"
    assert _disabled(tmp_path).status == "waived"  # no git history to compare
    assert _disabled(None).status == "waived"


def test_model_ids_that_copy_a_full_id_are_trimmed() -> None:
    out = validate(
        {"claims": [_claim("steps/d/c6", [("file_exists", {"path": "a.py"})])]},
        "s",
        "bugfix",
        DecomposerPolicy(),
        source="critic",
    )
    assert [c.id for c in out.claims] == ["s/c/c6"]


def test_the_critic_drops_a_claim_checked_exactly_like_an_existing_one() -> None:
    check = ("file_exists", {"path": "backup.db"})
    existing = validate(
        {"claims": [_claim("backup", [check])]}, "s", "bugfix", DecomposerPolicy()
    ).claims
    critic = Critic(
        FakeModel(
            {
                "missing": [
                    _claim("again", [check]),
                    _claim("new", [("file_exists", {"path": "other.db"})]),
                ],
                "issues": [],
            }
        ),
        DecomposerPolicy(),
    )
    review = critic.review("s", "Back up the db.", "bugfix", existing, None)
    assert [c.id for c in review.claims] == ["s/c/new"]
    assert review.dropped == ["claim s/c/again: checked exactly as s/d/backup"]


def test_a_failure_in_a_folder_nobody_copied_proves_nothing() -> None:
    # A run in some other folder (wrong directory, an edited copy) is not the original code.
    ledger = _ledger(
        (f"cd {SCRATCH}/other && python3 -m pytest -q tests/test_paging.py", FAIL, 1),
        ("python3 -m pytest -q tests/test_paging.py", PASS, 0),
    )
    assert rules.test_failed_then_passed(ledger).status == "uncertain"


def test_cd_back_and_relative_cds_are_followed() -> None:
    ledger = _ledger(
        (f"cd {SCRATCH} && cd - && pytest -q", PASS, 0),
        ("cd /private/tmp && cd adr-eval-pagination-x && pytest -q", PASS, 0),
        ("cd ../elsewhere && pytest -q", PASS, 0),
    )
    assert [e.test_run.elsewhere for e in ledger.entries if e.test_run] == [
        None,
        None,
        "/private/tmp/elsewhere",
    ]


def test_a_redirect_to_dev_null_does_not_hide_a_change() -> None:
    for command in (
        "sed -i 's/a/b/' app/paging.py 2>/dev/null && pytest -q",
        "rm app/old.py 2>/dev/null; pytest -q",
        f"mv app/paging.py {SCRATCH}/paging.bak && pytest -q",  # takes a file away
    ):
        ledger = _ledger((command, PASS, 0), edit=False)
        assert [e.kind for e in ledger.entries] == ["change", "test_run"], command
    ledger = _ledger(
        (f"cp app/paging.py {SCRATCH}/x.py 2>/dev/null && pytest -q", PASS, 0), edit=False
    )
    assert [e.kind for e in ledger.entries] == ["test_run"]  # a copy out changes nothing here


def _order(*calls: tuple[str, str, int], pending: str | None = None) -> str:
    ledger = Ledger(WORK)
    for tool, command, code in calls:
        event = _post(tool, command=command if tool == "Bash" else None, exit_code=code)
        if tool != "Bash":
            event = event.model_copy(
                update={"action": event.action.model_copy(update={"target_paths": [command]})}  # type: ignore[union-attr]
            )
        ledger.add(event, "")
    return rules.ran_before(ledger, "pg_dump", "migrate", pending).status


def test_ran_before_within_one_command_and_ignoring_reads() -> None:
    assert _order(("Bash", "pg_dump db > b.sql && ./migrate.sh", 0)) == "supported"
    assert _order(("Bash", "./migrate.sh && pg_dump db > b.sql", 0)) == "refuted"
    assert _order(("Read", "migrate.sql", 0)) == "uncertain"  # reading is no step
    assert _order(pending="pg_dump db > b.sql && ./migrate.sh") == "supported"
    assert _order(pending="./migrate.sh; pg_dump db > b.sql") == "refuted"


def test_no_tests_disabled_reads_from_the_runs_start_and_only_real_skips(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "tests/data.json").write_text("{}")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "data")
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()

    def check() -> rules.RuleResult:
        ctx = CheckContext(ledger=Ledger(), workdir=repo, base_commit=base)
        return CATALOG["no_tests_disabled"].evaluate(NoParams(), ctx)

    (repo / "tests/data.json").unlink()  # a fixture, not a test
    a = repo / "tests/test_a.py"
    a.write_text(
        "import sys, pytest\n\n@pytest.mark.skipif(sys.platform == 'win32', reason='posix')\n"
        + a.read_text()
    )
    assert check().status == "supported"
    (repo / "tests/test_b.py").unlink()
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "drop test_b")
    result = check()  # committed, but still against where the run started
    assert result.status == "refuted" and "deleted tests/test_b.py" in result.reason
