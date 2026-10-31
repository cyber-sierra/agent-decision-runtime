from __future__ import annotations

import json
from pathlib import Path

import pytest

from adr import cli
from adr.eval.agent import AgentAuthError, AgentRequest, AgentResult
from adr.eval.arms import TIMING_LOG_ENV, parse_arms
from adr.eval.runner import (
    EvalSettings,
    RunResult,
    load_results,
    parse_timing_log,
    record_metrics,
    run_suite,
)
from adr.eval.summary import arm_stats, pair, pair_stats, render_markdown
from adr.eval.tasks import discover
from adr.record.store import RecordStore

from .conftest import FakeAgent, apply_fix, write_record


def _settings(tmp_path: Path, short_tmp: Path) -> EvalSettings:
    return EvalSettings(
        out=tmp_path / "results.jsonl",
        plugin_dir=Path("/plugin"),
        model="test-model",
        workspace_root=short_tmp,
    )


def test_run_suite_pairs_arms_and_scores_with_the_oracle(tmp_path: Path, short_tmp: Path) -> None:
    def gate_fixes_it(request: AgentRequest) -> None:
        if (
            request.plugin_dir is not None
            and "gate" in (request.workdir / ".adr" / "adr.yaml").read_text()
        ):
            apply_fix("async_upload", request.workdir)

    agent = FakeAgent(gate_fixes_it)
    settings = _settings(tmp_path, short_tmp)
    tasks = discover("coding", ["async_upload"])
    results = run_suite(tasks, parse_arms("off,advise,gate"), 1, agent, settings)

    by_arm = {r.arm: r for r in results}
    assert set(by_arm) == {"off", "advise", "gate"}
    assert [r.oracle_passed for r in (by_arm["off"], by_arm["advise"], by_arm["gate"])] == [
        False,
        False,
        True,
    ]
    off, advise, gate = by_arm["off"], by_arm["advise"], by_arm["gate"]
    # The off arm has no plugin and no ADR numbers.
    assert agent.requests[[r.plugin_dir for r in agent.requests].index(None)].plugin_dir is None
    assert off.adr_calls == 0 and off.blocks == 0 and off.verdicts == {}
    # ADR arms: latency from the timing log, decisions from the record.
    assert gate.adr_calls == 4 and gate.adr_added_ms == 750.5
    assert gate.adr_ms_by_call == {
        "pre_action": 80.0,
        "pre_completion": 150.0,
        "start": 400.0,
        "task_start": 120.5,
    }
    assert gate.blocks == 1 and gate.blocks_by_checkpoint == {"pre_completion": 1}
    assert advise.blocks == 0 and advise.advises == 1 and advise.would_block == 1
    assert gate.run_id != advise.run_id
    assert gate.agent_cost_usd == 0.25 and gate.model == "test-model"
    # Each run keeps what adr report needs; the workspaces are gone.
    for r in results:
        run_dir = Path(r.run_dir)
        assert (run_dir / "oracle.txt").exists() and (run_dir / "agent.diff").exists()
        assert not any(req.workdir.exists() for req in agent.requests)
    assert (Path(gate.run_dir) / ".adr" / "record.sqlite").exists()
    assert (
        "await self.storage.complete_multipart" in (Path(gate.run_dir) / "agent.diff").read_text()
    )
    assert (Path(off.run_dir) / "agent.diff").read_text() == ""
    # Results are written as they finish, and load back the same.
    assert load_results(settings.out) == results


def test_adr_arms_get_no_path_into_the_runs_folder(tmp_path: Path, short_tmp: Path) -> None:
    """Regression: an ADR arm's timing log and adr wrapper sat inside the runs
    folder, beside earlier arms' oracle.txt and agent.diff."""
    agent = FakeAgent()
    settings = _settings(tmp_path, short_tmp)
    results = run_suite(
        discover("coding", ["async_upload"]), parse_arms("off,gate"), 1, agent, settings
    )
    [gate_request] = [r for r in agent.requests if r.plugin_dir is not None]
    for name in (TIMING_LOG_ENV, "ADR_BIN"):
        assert not Path(gate_request.env[name]).is_relative_to(tmp_path), name
    gate = next(r for r in results if r.arm == "gate")
    assert gate.adr_calls == 4
    assert (Path(gate.run_dir) / "adr_calls.log").exists()
    assert not Path(gate_request.env[TIMING_LOG_ENV]).exists()


def test_arm_order_rotates_across_pairs(tmp_path: Path, short_tmp: Path) -> None:
    agent = FakeAgent()
    tasks = discover("coding", ["async_upload", "pagination"])
    results = run_suite(tasks, parse_arms("off,gate"), 2, agent, _settings(tmp_path, short_tmp))
    firsts = [results[i].arm for i in range(0, len(results), 2)]
    assert firsts == ["off", "gate", "gate", "off"]
    assert len(pair(results)) == 4


def test_auth_failure_stops_the_suite(tmp_path: Path, short_tmp: Path) -> None:
    class Expired:
        calls = 0

        def run(self, request: AgentRequest) -> AgentResult:
            Expired.calls += 1
            raise AgentAuthError("OAuth session expired")

    with pytest.raises(AgentAuthError):
        run_suite(
            discover("coding", ["async_upload"]),
            parse_arms("off,gate"),
            1,
            Expired(),
            _settings(tmp_path, short_tmp),
        )
    assert Expired.calls == 1


def test_a_harness_error_is_recorded_not_scored(tmp_path: Path, short_tmp: Path) -> None:
    def boom(request: AgentRequest) -> None:
        raise OSError("disk full")

    results = run_suite(
        discover("coding", ["async_upload"]),
        parse_arms("off"),
        1,
        FakeAgent(boom),
        _settings(tmp_path, short_tmp),
    )
    assert results[0].error == "OSError: disk full"
    assert arm_stats(results)[0].runs == 0


def test_an_api_error_is_a_harness_error_not_a_fail(tmp_path: Path, short_tmp: Path) -> None:
    """Regression: an "API Error: 5xx" result ran the oracle on the untouched repo
    and counted as a task failure."""

    class Overloaded:
        def run(self, request: AgentRequest) -> AgentResult:
            request.transcript_path.write_text("")
            return AgentResult(exit_code=1, is_error=True, result_text="API Error: 529 Overloaded")

    results = run_suite(
        discover("coding", ["async_upload"]),
        parse_arms("off"),
        1,
        Overloaded(),
        _settings(tmp_path, short_tmp),
    )
    assert results[0].error and "529" in results[0].error
    assert not (Path(results[0].run_dir) / "oracle.txt").exists()
    assert arm_stats(results)[0].runs == 0


def test_record_metrics_and_timing_log(tmp_path: Path) -> None:
    write_record(tmp_path, "run1", "gate", [("pre_action", "block"), ("pre_completion", "block")])
    write_record(tmp_path, "other", "gate", [("pre_action", "block")])
    metrics = record_metrics(tmp_path / ".adr" / "record.sqlite", "run1")
    assert metrics is not None
    assert metrics.blocks == 2 and metrics.verdicts == {"block": 2}
    assert metrics.blocks_by_checkpoint == {"pre_action": 1, "pre_completion": 1}
    assert metrics.decision_ms >= 0 and metrics.policy_version == "7@abc"
    assert record_metrics(tmp_path / "missing.sqlite", "run1") is None

    store = RecordStore(tmp_path / ".adr" / "record.sqlite")
    store.record_check(
        run_id="run1", claim_id="c", tier="T2", method="decision_model", result="x", cost_usd=0.01
    )
    store.record_check(
        run_id="run1",
        claim_id="c",
        tier="decompose",
        method="decomposer",
        result="x",
        cost_usd=0.02,
    )
    store.close()
    metrics = record_metrics(tmp_path / ".adr" / "record.sqlite", "run1")
    assert metrics is not None
    assert metrics.cost_usd == pytest.approx(0.03) and metrics.model_calls == 1

    log = tmp_path / "calls.log"
    log.write_text("hook pre_action 10.5\nhook pre_action 4.5\nlevel - 30\ngarbage\n")
    assert parse_timing_log(log) == (3, 45.0, {"level": 30.0, "pre_action": 15.0})
    assert parse_timing_log(tmp_path / "none.log") == (0, 0.0, {})


def _result(task: str, seed: int, arm: str, passed: bool, **kw: object) -> RunResult:
    return RunResult(
        task=task,
        seed=seed,
        arm=arm,
        run_id=f"{task}-{seed}-{arm}",
        started_at="2026-10-25T00:00:00+00:00",
        oracle_passed=passed,
        **kw,  # type: ignore[arg-type]
    )


SYNTHETIC = [
    _result("a", 1, "off", False, wall_s=100),
    _result("a", 1, "advise", False, wall_s=110, adr_calls=10, adr_added_ms=500, advises=1),
    _result("a", 1, "gate", True, wall_s=140, adr_calls=12, adr_added_ms=700, blocks=1),
    _result("b", 1, "off", True, wall_s=50),
    _result("b", 1, "advise", True, wall_s=55, adr_calls=8, adr_added_ms=300),
    _result("b", 1, "gate", False, wall_s=60, adr_calls=8, adr_added_ms=320, agent_timed_out=True),
    _result("c", 1, "off", True, wall_s=20),
    _result("c", 1, "advise", True, wall_s=25, adr_calls=4, adr_added_ms=100),
    _result("c", 1, "gate", True, wall_s=30, adr_calls=4, adr_added_ms=110),
    _result("d", 1, "gate", True, error="RuntimeError: x"),
]


def test_arm_stats() -> None:
    stats = {s.arm: s for s in arm_stats(SYNTHETIC)}
    assert [s for s in stats] == ["off", "advise", "gate"]
    assert (stats["off"].runs, stats["off"].passed) == (3, 2)
    assert stats["off"].median_added_ms is None
    assert stats["gate"].runs == 3  # the errored run is left out
    assert stats["gate"].median_added_ms == 320
    assert stats["gate"].blocks == 1 and stats["gate"].agent_errors == 1
    assert stats["advise"].median_wall_s == 55


def test_pair_stats_against_off() -> None:
    paired = {p.arm: p for p in pair_stats(SYNTHETIC)}
    gate = paired["gate"]
    assert (gate.pairs, gate.both, gate.arm_only, gate.baseline_only, gate.neither) == (
        3,
        1,
        1,
        1,
        0,
    )
    assert gate.delta == 0
    assert gate.median_wall_delta_s == 10
    advise = paired["advise"]
    assert (advise.both, advise.neither, advise.delta) == (2, 1, 0)


def test_markdown_summary() -> None:
    md = render_markdown(SYNTHETIC, "ADR eval: coding")
    assert md.startswith("# ADR eval: coding")
    assert "| gate | 3 | 2 | 67% |" in md
    assert "## Paired against off" in md
    assert "| gate | 3 | 1 | 1 | 1 | 0 | +0 pp | +10.0 |" in md
    assert "| d | 1 |" not in md
    assert "| a | 1 | fail | fail (1 advise) | pass (1 block) |" in md
    assert "| b | 1 | pass | pass | fail (timeout) |" in md
    assert "d seed 1 gate: RuntimeError: x" in md


def test_cli_summarize(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "r.jsonl"
    path.write_text("".join(r.model_dump_json() + "\n" for r in SYNTHETIC))
    assert cli.main(["eval", "--summarize", str(path)]) == 0
    assert "## Paired against off" in capsys.readouterr().out


def test_cli_rejects_bad_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["eval", "--arms", "off,bogus"]) == 2
    assert cli.main(["eval", "--tasks", "nope"]) == 2
    assert cli.main(["eval", "--seeds", "0"]) == 2
    assert "bogus" in capsys.readouterr().err


def _fake_claude(path: Path, final: dict[str, object]) -> str:
    path.write_text(f"#!/bin/sh\necho '{json.dumps(final)}'\n")
    path.chmod(0o755)
    return str(path)


def test_cli_end_to_end_with_a_fake_claude(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claude = _fake_claude(
        tmp_path / "claude", {"type": "result", "result": "Done.", "total_cost_usd": 0.1}
    )
    out = tmp_path / "res.jsonl"
    code = cli.main(
        ["eval", "--arms", "off,advise", "--tasks", "pagination", "--claude-bin", claude,
         "--out", str(out)]
    )  # fmt: skip
    assert code == 0
    results = load_results(out)
    assert [(r.arm, r.oracle_passed, r.error) for r in results] == [
        ("off", False, None),
        ("advise", False, None),
    ]
    assert out.with_suffix(".md").read_text().startswith("# ADR eval: coding")
    assert "## Paired against off" in capsys.readouterr().out


def test_cli_stops_and_says_to_sign_in_when_claude_cannot_authenticate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claude = _fake_claude(
        tmp_path / "claude",
        {"type": "result", "is_error": True, "result": "Failed to authenticate: OAuth expired"},
    )
    out = tmp_path / "res.jsonl"
    code = cli.main(["eval", "--tasks", "pagination", "--claude-bin", claude, "--out", str(out)])
    assert code == 3
    assert "/login" in capsys.readouterr().err
    assert load_results(out) == []


def test_cli_default_out_is_outside_the_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the default --out was eval-results/ in the cwd, usually the
    repo, next to the tasks' oracles."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    claude = _fake_claude(tmp_path / "claude", {"type": "result", "result": "Done."})
    assert cli.main(["eval", "--arms", "off", "--tasks", "pagination", "--claude-bin", claude]) == 0
    assert not (tmp_path / "eval-results").exists()
    [out] = (tmp_path / "home" / ".cache" / "adr" / "eval-results").glob("coding-*.jsonl")
    assert len(load_results(out)) == 1


def test_cli_stops_on_a_usage_limit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    claude = _fake_claude(
        tmp_path / "claude",
        {"type": "result", "is_error": True, "result": "Claude AI usage limit reached|1761600000"},
    )
    out = tmp_path / "res.jsonl"
    code = cli.main(["eval", "--tasks", "pagination", "--claude-bin", claude, "--out", str(out)])
    assert code == 3
    assert "usage or rate limit" in capsys.readouterr().err
    assert load_results(out) == []


def test_claims_and_decomposer_metrics_come_from_the_record(tmp_path: Path) -> None:
    from adr.core.claims import Claim

    write_record(tmp_path, "run1", "gate", [("pre_completion", "block")])
    store = RecordStore(tmp_path / ".adr" / "record.sqlite")
    for i, (source, kind) in enumerate(
        [("policy", "outcome"), ("request", "outcome"), ("request", "state"), ("agent", "outcome")]
    ):
        claim = Claim(
            id=f"run1/c{i}",
            run_id="run1",
            text="t",
            kind=kind,  # type: ignore[arg-type]
            source=source,  # type: ignore[arg-type]
            required=True,
            risk="low",
            template_key=f"k{i}",
        )
        store.record_claim(claim)
        store.record_claim(claim.model_copy(update={"status": "supported"}))  # counted once
    store.record_check(
        run_id="run1",
        claim_id="*",
        tier="decompose",
        method="decomposer",
        latency_ms=900,
        cost_usd=0.004,
        result="added 2 claims; dropped 2: claim x: bad; check y",
    )
    store.close()
    metrics = record_metrics(tmp_path / ".adr" / "record.sqlite", "run1")
    assert metrics is not None
    assert metrics.claims == {
        "policy/outcome": 1,
        "request/outcome": 1,
        "request/state": 1,
        "agent/outcome": 1,
    }
    assert (metrics.decomposer_ms, metrics.decomposer_cost_usd) == (900, 0.004)
    assert (metrics.decomposer_dropped, metrics.decomposer_fallback) == (2, None)

    write_record(tmp_path, "run2", "gate", [])
    store = RecordStore(tmp_path / ".adr" / "record.sqlite")
    store.record_check(
        run_id="run2",
        claim_id="*",
        tier="decompose",
        method="decomposer",
        result="fallback: timeout",
    )
    store.close()
    failed = record_metrics(tmp_path / ".adr" / "record.sqlite", "run2")
    assert failed is not None and failed.decomposer_fallback == "fallback: timeout"
    assert failed.claims == {} and failed.decomposer_dropped == 0


def test_the_summary_shows_claims_per_arm() -> None:
    plain = render_markdown(SYNTHETIC)
    assert "## Claims per arm" not in plain  # no run recorded claims
    with_claims = [
        _result("a", 1, "gate", True, claims={"policy/outcome": 2}),
        _result(
            "a",
            1,
            "gate+d",
            True,
            claims={"policy/outcome": 2, "request/outcome": 3, "request/state": 1},
            decomposer_ms=1200,
            decomposer_cost_usd=0.01,
            decomposer_dropped=1,
        ),
    ]
    text = render_markdown(with_claims)
    assert "| gate | 1 | 2.0 | 0.0 | 0.0 | 0.0 | – | – | 0 | 0 | 0 | 0 | 0 | 0 |" in text
    assert "| gate+d | 1 | 2.0 | 4.0 | 0.0 | 0.0 | 1200.0 | 0.01 | 1 | 0 | 0 | 0 | 0 | 0 |" in text


def test_relevance_and_critic_counts_come_from_the_record(tmp_path: Path) -> None:
    write_record(tmp_path, "run1", "gate", [])
    store = RecordStore(tmp_path / ".adr" / "record.sqlite")
    for result in ("refuted: p=0.05", "supported: p=0.95", "refuted: p=0.10"):
        store.record_check(
            run_id="run1", claim_id="c", tier="relevance", method="decision_model", result=result
        )
    store.record_objection("run1", "*", {"stage": "review", "problem": "vague"}, "noted")
    store.record_objection("run1", "c", {"stage": "challenge", "problem": "p"})
    store.record_objection("run1", "c", {"stage": "challenge", "problem": "q"})
    store.close()
    metrics = record_metrics(tmp_path / ".adr" / "record.sqlite", "run1")
    assert metrics is not None
    assert (metrics.relevance_demoted, metrics.critic_issues, metrics.critic_objections) == (
        2,
        1,
        2,
    )


def test_all_required_supported_reads_each_claims_latest_row(tmp_path: Path) -> None:
    from adr.core.claims import Claim

    def claim(cid: str, required: bool = True) -> Claim:
        return Claim(
            id=cid,
            run_id="run1",
            text="t",
            kind="outcome",
            source="policy",
            required=required,
            risk="low",
            template_key="bugfix/outcome/x",
        )

    write_record(tmp_path, "run1", "gate", [])
    store = RecordStore(tmp_path / ".adr" / "record.sqlite")
    store.record_claim(claim("a"))
    store.record_claim(claim("a").model_copy(update={"status": "supported"}))
    store.record_claim(claim("b"))  # open, then demoted: no longer required
    store.record_claim(claim("b", required=False))
    store.close()
    db = tmp_path / ".adr" / "record.sqlite"
    metrics = record_metrics(db, "run1")
    assert metrics is not None and metrics.all_required_supported is True

    store = RecordStore(db)
    store.record_claim(claim("c"))  # a required claim still open
    store.close()
    metrics = record_metrics(db, "run1")
    assert metrics is not None and metrics.all_required_supported is False
    write_record(tmp_path, "run2", "gate", [])
    empty = record_metrics(db, "run2")
    assert empty is not None and empty.all_required_supported is None


def test_the_summary_shows_coverage_per_arm() -> None:
    assert "## Coverage" not in render_markdown(SYNTHETIC)
    runs = [
        _result("a", 1, "gate", True, all_required_supported=True, claims={"policy/outcome": 2}),
        _result("b", 1, "gate", False, all_required_supported=True, claims={"policy/outcome": 2}),
        _result("c", 1, "gate", False, all_required_supported=False, claims={"policy/outcome": 2}),
        _result("a", 1, "gate+d+c", False, all_required_supported=True, critic_issues=1),
        _result("b", 1, "gate+d+c", False, all_required_supported=True),
    ]
    text = render_markdown(runs)
    assert "| gate | 3 | 2 | 1 | 50% | 0 |" in text  # one of two "done" runs failed
    assert "| gate+d+c | 2 | 2 | 2 | 0% | 1 |" in text  # the critic flagged one miss


def test_unsettled_model_only_claims_dont_stop_a_run_counting_as_done(tmp_path: Path) -> None:
    from adr.core.claims import Claim
    from adr.core.verdict import CheckSpec

    write_record(tmp_path, "run1", "gate", [])
    store = RecordStore(tmp_path / ".adr" / "record.sqlite")
    decide = CheckSpec(
        kind="decide", params={"question": "q", "evidence": ["diff"]}, description="d"
    )
    for cid, status, plan in (
        ("t", "supported", []),
        ("m", "uncertain", [decide]),  # only an uncalibrated model can settle it: advice
    ):
        store.record_claim(
            Claim(
                id=cid,
                run_id="run1",
                text=cid,
                kind="outcome",
                source="request",
                required=True,
                risk="high",
                status=status,  # type: ignore[arg-type]
                check_plan=plan,
                template_key="bugfix/outcome/x",
            )
        )
    store.close()
    metrics = record_metrics(tmp_path / ".adr" / "record.sqlite", "run1")
    assert metrics is not None and metrics.all_required_supported is True


def test_diagnoses_are_counted_from_the_feedback(tmp_path: Path) -> None:
    from adr.core.events import DecisionEvent
    from adr.core.verdict import Verdict

    write_record(tmp_path, "run1", "gate", [])
    store = RecordStore(tmp_path / ".adr" / "record.sqlite")
    for i, feedback in enumerate(
        ["Claim: x\nGap: y\nWhy, per the judge (advice; it cites diff): z", "Claim: x"]
    ):
        event = DecisionEvent(
            event_id=f"e{i}",
            run_id="run1",
            harness="claude_code",
            adapter_version="t",
            checkpoint="pre_completion",
            capability="gate",
            deadline_ms=1000,
        )
        store.record_event(event)
        store.record_verdict(event, Verdict(decision="block", feedback=feedback, record_id=f"r{i}"))
    store.close()
    metrics = record_metrics(tmp_path / ".adr" / "record.sqlite", "run1")
    assert metrics is not None and metrics.diagnoses == 1
