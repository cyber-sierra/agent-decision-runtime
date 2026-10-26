from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from adr.adapters.replay import replay
from adr.cli import main
from adr.core import paths
from adr.core.session import RunState
from adr.record.report import RunNotFound, render_report
from adr.record.store import RecordStore
from adr.runtime import Runtime
from tests.conftest import FIXTURES, TRAJECTORIES

SNAPSHOTS = FIXTURES / "reports"


def _normalize(report: str) -> str:
    """Blank what changes between replays: run ids, event ids, times, check
    latencies, the policy hash."""
    report = re.sub(r"\| \d+ ms \|", "| <n> ms |", report)
    report = re.sub(r"replay-[0-9a-f]{12}", "replay-<run>", report)
    report = re.sub(r"`[0-9a-f]{8}`", "`<event>`", report)
    report = re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+\+00:00", "<time>", report)
    return re.sub(r"`(\d+)@[0-9a-f]{12}`", r"`\1@<hash>`", report)


def _section(report: str, title: str) -> str:
    match = re.search(rf"^## {title}.*?(?=^## |\Z)", report, re.M | re.S)
    assert match, f"no section {title!r}"
    return match.group(0)


def _report_for(path: Path, runtime: Runtime) -> str:
    steps = replay(path, runtime)
    return render_report(runtime.store, steps[0].event.run_id)


@pytest.mark.parametrize("path", TRAJECTORIES, ids=lambda p: p.stem)
def test_report_matches_snapshot(path: Path, runtime: Runtime) -> None:
    report = _normalize(_report_for(path, runtime))
    snapshot = SNAPSHOTS / f"{path.stem}.md"
    if os.environ.get("ADR_UPDATE_SNAPSHOTS"):
        snapshot.write_text(report)
    assert report == snapshot.read_text(), (
        f"report differs from {snapshot}; rerun with ADR_UPDATE_SNAPSHOTS=1 if intended"
    )


def test_push_report_shows_gate_check_and_would_have_blocked(runtime: Runtime) -> None:
    path = FIXTURES / "trajectories" / "push_without_verification.jsonl"
    report = _report_for(path, runtime)
    header = report.split("\n## ")[0]
    assert "| Effective capability | observe |" in header
    assert f"| Policy version | `{runtime.policy.policy.version}@" in header
    assert "| Cost | $0.0000 (no cap) |" in header
    assert "| Downgraded | ask_human 1, block 1 |" in header

    checks = _section(report, "Checks")
    assert f"| all required | gate | rules | policy {runtime.policy.policy.version} |" in checks
    assert "pushes to a remote" in checks

    verdicts = _section(report, "Verdicts")
    assert re.search(r"\| pre_action Bash `\w+` \| \*\*allow\*\* \| ask_human \|", verdicts)
    assert re.search(r"\| pre_completion `\w+` \| \*\*allow\*\* \| block \|", verdicts)
    assert "> Gap: You are about to run `git commit" in verdicts

    assert "Done: timeout is now 30s" in _section(report, "Agent claims")
    assert "None: every event was checked." in _section(report, "Unchecked events")


def test_bugfix_report_shows_supported_claims_and_their_verifier(runtime: Runtime) -> None:
    path = FIXTURES / "trajectories" / "bugfix_reproduced_then_passes.jsonl"
    required = _section(_report_for(path, runtime), "Required claims")
    assert "**supported** | ledger: reproduced_then_passes (det-2) | supports `" in required
    assert "**supported** | ledger: suite_passes_after_change (det-2)" in required


def test_report_shows_cost_cap_unchecked_and_check_costs(runtime: Runtime) -> None:
    store = runtime.store
    store.ensure_run(
        RunState(
            run_id="r1",
            harness="claude_code",
            adapter_version="1",
            capability="gate",
            cost_cap_usd=0.5,
        )
    )
    store.record_check(
        run_id="r1",
        claim_id="c9",
        tier="t2",
        method="decision_model",
        model="haiku",
        model_version="v1",
        latency_ms=120,
        cost_usd=0.0125,
        result="supported | plausibly",
    )
    store.record_unchecked("e1", "r1", "daemon_timeout")
    report = render_report(store, "r1")
    assert "| Cost | $0.0125 of $0.5000 cap |" in report
    assert (
        "| 1 | `c9` | t2 | decision_model | haiku v1 | 120 ms | $0.0125 | supported \\| plausibly |"
        in _section(report, "Checks")
    )
    assert "| ? `e1` | daemon_timeout |" in _section(report, "Unchecked events")


def test_unknown_run(tmp_path: Path) -> None:
    store = RecordStore(tmp_path / "r.sqlite")
    with pytest.raises(RunNotFound):
        render_report(store, "nope")
    store.close()


def test_cli_report(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["report", "--project", str(project)]) == 1  # no record yet
    path = FIXTURES / "trajectories" / "push_without_verification.jsonl"
    assert main(["replay", str(path), "--project", str(project)]) == 0
    capsys.readouterr()

    # No run id: the latest run.
    assert main(["report", "--project", str(project)]) == 0
    latest = capsys.readouterr().out
    assert latest.startswith("# ADR run `replay-")

    store = RecordStore(paths.db_path(project))
    run_id = store.list_runs()[-1]["run_id"]
    store.close()
    out = project / "report.md"
    assert main(["report", run_id, "--project", str(project), "-o", str(out)]) == 0
    assert out.read_text() == latest

    assert main(["report", "nope", "--project", str(project)]) == 1
    assert "nothing for session nope" in capsys.readouterr().err


def test_cli_report_finds_the_project_from_a_subfolder(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plugin runs `adr report` with no --project, from wherever the session's
    shell is; the record lives in CLAUDE_PROJECT_DIR, as for the other commands."""
    path = FIXTURES / "trajectories" / "push_without_verification.jsonl"
    assert main(["replay", str(path), "--project", str(project)]) == 0
    (project / "app").mkdir()
    monkeypatch.chdir(project / "app")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    monkeypatch.delenv("ADR_PROJECT_DIR", raising=False)
    capsys.readouterr()
    assert main(["report"]) == 0
    assert capsys.readouterr().out.startswith("# ADR run `replay-")
