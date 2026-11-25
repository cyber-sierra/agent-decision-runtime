from __future__ import annotations

from pathlib import Path

from adr.cli import main
from adr.core.claims import Claim
from adr.core.events import DecisionEvent
from adr.core.session import RunState
from adr.core.verdict import Verdict
from adr.eval.runner import RunResult
from adr.policy.learner.mine import mine, mine_run, render_markdown
from adr.record.store import RecordStore

OUTCOME = "bugfix/outcome/original_failure_reproduced_then_passes"
PRESERVED = "bugfix/preserved_behavior/existing_tests_still_pass"


def _run(
    tmp_path: Path,
    run_id: str,
    passed: bool,
    statuses: dict[str, str],
    verdicts: list[tuple[str, str, list[str], list[str]]],
    **kw: object,
) -> RunResult:
    """A run dir with a record: claims by template key and final status, and
    verdicts as (checkpoint, decision, claim template keys, guardrail hits)."""
    run_dir = tmp_path / run_id
    store = RecordStore(run_dir / ".adr" / "record.sqlite")
    try:
        store.ensure_run(
            RunState(run_id=run_id, harness="claude_code", adapter_version="t", capability="gate")
        )
        for key, status in statuses.items():
            claim = Claim(
                id=f"{run_id}/{key}",
                run_id=run_id,
                text="t",
                kind=key.split("/")[1],  # type: ignore[arg-type]
                source="policy",
                required=True,
                risk="high",
                template_key=key,
            )
            store.record_claim(claim)  # open first, as the runtime does
            store.record_claim(claim.model_copy(update={"status": status}))
        for i, (checkpoint, decision, keys, hits) in enumerate(verdicts):
            event = DecisionEvent(
                event_id=f"{run_id}-{i}",
                run_id=run_id,
                harness="claude_code",
                adapter_version="t",
                checkpoint=checkpoint,  # type: ignore[arg-type]
                capability="gate",
                deadline_ms=1000,
            )
            store.record_event(event)
            verdict = Verdict(
                decision=decision,  # type: ignore[arg-type]
                record_id=f"{run_id}-r{i}",
                claim_ids=[f"{run_id}/{k}" for k in keys],
            )
            store.record_verdict(event, verdict, hits)
    finally:
        store.close()
    return RunResult(
        task="t",
        arm="gate",
        seed=1,
        run_id=run_id,
        started_at="2026-10-30T00:00:00+00:00",
        oracle_passed=passed,
        run_dir=str(run_dir),
        **kw,  # type: ignore[arg-type]
    )


def test_mine_run_finds_each_pattern(tmp_path: Path) -> None:
    # Passed, but blocked twice on the outcome claim and once by the risk gate.
    false_block = _run(
        tmp_path,
        "r1",
        True,
        {OUTCOME: "supported", PRESERVED: "uncertain"},
        [
            ("pre_action", "block", [], []),
            ("pre_completion", "block", [OUTCOME], []),
            ("pre_completion", "advise", [OUTCOME], ["max_consecutive_blocks_per_claim"]),
            ("pre_completion", "allow", [], []),
        ],
    )
    assert mine_run(false_block) == {
        ("false_intervention", "pre_action/risk_gate"): "gate.risk",
        ("false_intervention", OUTCOME): (
            "required_claims.bugfix.original_failure_reproduced_then_passes"
        ),
        ("guardrail_hit", "max_consecutive_blocks_per_claim"): "guardrails",
        ("unchecked_claim", PRESERVED): "required_claims.bugfix.existing_tests_still_pass",
    }
    # Failed with the outcome claim supported: a wrong "done" let through. Its
    # blocks are not false interventions.
    wrong_done = _run(
        tmp_path, "r2", False, {OUTCOME: "supported"}, [("pre_completion", "block", [OUTCOME], [])]
    )
    assert mine_run(wrong_done) == {
        (
            "supported_but_failed",
            OUTCOME,
        ): "required_claims.bugfix.original_failure_reproduced_then_passes",
        # Every required claim was supported and the tests failed: a coverage miss.
        ("coverage_miss", "bugfix/coverage"): "required_claims.bugfix",
    }


def test_unscored_runs_and_runs_without_adr_are_skipped(tmp_path: Path) -> None:
    errored = _run(tmp_path, "r1", False, {OUTCOME: "supported"}, [], error="agent API error")
    assert mine_run(errored) == {}
    off = RunResult(
        task="t", arm="off", seed=1, run_id="r2", started_at="x", run_dir=str(tmp_path / "none")
    )
    assert mine_run(off) == {}


def test_mine_ranks_by_runs_and_counts_each_run_once(tmp_path: Path) -> None:
    block = ("pre_completion", "block", [OUTCOME], [])
    results = [
        _run(tmp_path, "a", True, {OUTCOME: "supported"}, [block, block, block]),
        _run(tmp_path, "b", True, {OUTCOME: "supported"}, [block]),
        _run(tmp_path, "c", False, {OUTCOME: "supported"}, []),
    ]
    patterns = mine(results, categories=[])  # ranking only; failure modes have their own tests
    assert [(p.kind, p.count, p.run_ids) for p in patterns] == [
        ("false_intervention", 2, ["a", "b"]),
        ("coverage_miss", 1, ["c"]),
        ("supported_but_failed", 1, ["c"]),
    ]
    table = render_markdown(patterns)
    assert f"| 2 | false_intervention | `{OUTCOME}` |" in table
    assert render_markdown([]) == "No recurring failures found."


def test_adr_learn_mine(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    run = _run(
        tmp_path, "a", True, {OUTCOME: "supported"}, [("pre_completion", "block", [OUTCOME], [])]
    )
    results = tmp_path / "results.jsonl"
    results.write_text(run.model_dump_json() + "\n")
    assert main(["learn", "mine", str(results)]) == 0
    assert "false_intervention" in capsys.readouterr().out
    assert main(["learn", "mine", str(tmp_path / "missing.jsonl")]) == 2


def test_a_stop_on_a_refuted_claim_is_a_catch_not_a_false_alarm(tmp_path: Path) -> None:
    # Tests were failing when ADR blocked; the agent fixed them and the run passed.
    caught = _run(
        tmp_path, "r1", True, {OUTCOME: "refuted"}, [("pre_completion", "block", [OUTCOME], [])]
    )
    assert ("false_intervention", OUTCOME) not in mine_run(caught)


def test_a_coverage_miss_needs_every_required_claim_supported(tmp_path: Path) -> None:
    partly = _run(tmp_path, "r1", False, {OUTCOME: "supported", PRESERVED: "uncertain"}, [])
    assert ("coverage_miss", "bugfix/coverage") not in mine_run(partly)
    passed = _run(tmp_path, "r2", True, {OUTCOME: "supported", PRESERVED: "supported"}, [])
    assert ("coverage_miss", "bugfix/coverage") not in mine_run(passed)
    # Claims from the decomposer and critic point at those roles, not at a template.
    from adr.policy.learner.mine import _rule

    assert _rule("bugfix/state/decomposed:file_contains") == "decomposer"
    assert _rule("bugfix/state/objection:file_contains") == "critic"
    assert _rule("bugfix/state/critic:file_exists") == "critic"
    # An uncovered request part points the learner at the decomposer, not a template.
    assert _rule("bugfix/coverage/uncovered") == "decomposer.guidance"


def test_only_a_coverage_false_alarm_is_the_policys_to_fix() -> None:
    from adr.policy.learner.mine import _routed, _rule

    key = "bugfix/coverage/uncovered"
    assert _routed("false_intervention", key) == "decomposer.guidance"
    # The coverage check's question and evidence are code: no policy rule to edit.
    for kind in ("unchecked_claim", "supported_but_failed", "model_supported_but_failed"):
        assert _routed(kind, key) == "-"  # type: ignore[arg-type]
    assert _routed("unchecked_claim", OUTCOME) == _rule(OUTCOME)  # others unchanged


def _model_verdict(run: RunResult, key: str, score: float) -> None:
    store = RecordStore(Path(run.run_dir) / ".adr" / "record.sqlite")
    store.record_check(
        run_id=run.run_id,
        claim_id=f"{run.run_id}/{key}",
        tier="T2",
        method="decision_model",
        model="m",
        model_version="v",
        result="x",
        score=score,
        evidence_hash="h",
    )
    store.close()


def test_model_verdicts_that_the_hidden_tests_contradict(tmp_path: Path) -> None:
    failed = _run(tmp_path, "f", False, {OUTCOME: "uncertain", PRESERVED: "uncertain"}, [])
    _model_verdict(failed, OUTCOME, 0.9)  # said supported; tests failed
    _model_verdict(failed, PRESERVED, 0.5)  # undecided
    found = mine_run(failed)
    assert ("model_supported_but_failed", OUTCOME) in found
    assert ("model_abstained", PRESERVED) in found
    passed = _run(tmp_path, "p", True, {OUTCOME: "uncertain"}, [])
    _model_verdict(passed, OUTCOME, 0.1)  # said refuted; tests passed
    assert ("model_refuted_but_passed", OUTCOME) in mine_run(passed)


def test_an_upheld_critic_objection_points_at_the_claim_it_targeted(tmp_path: Path) -> None:
    run = _run(tmp_path, "r", True, {OUTCOME: "supported"}, [])
    store = RecordStore(Path(run.run_dir) / ".adr" / "record.sqlite")
    objection = Claim(
        id="r/o/0",
        run_id="r",
        text="Objection",
        kind="outcome",
        source="critic",
        required=True,
        risk="high",
        status="refuted",
        template_key="bugfix/outcome/objection:file_contains",
    )
    store.record_claim(objection)
    store.record_objection("r", f"r/{OUTCOME}", {"stage": "challenge", "objection_claim": "r/o/0"})
    store.close()
    assert mine_run(run)[("critic_objection_upheld", OUTCOME)] == (
        "required_claims.bugfix.original_failure_reproduced_then_passes"
    )


def _mode_claim(run: RunResult, cid: str, mode: str, statuses: list[str]) -> None:
    """A failure-mode claim that passed through ``statuses``, in order."""
    store = RecordStore(Path(run.run_dir) / ".adr" / "record.sqlite")
    claim = Claim(
        id=f"{run.run_id}/d/{cid}",
        run_id=run.run_id,
        text=cid,
        kind="state",
        source="request",
        required=True,
        risk="high",
        template_key=f"bugfix/state/mode:{mode}",
        failure_mode=mode,
    )
    for status in statuses:
        store.record_claim(claim.model_copy(update={"status": status}))
    store.close()


def test_failure_mode_patterns(tmp_path: Path) -> None:
    # Passed after a boundary claim was refuted along the way: caught and fixed.
    caught = _run(tmp_path, "c", True, {OUTCOME: "supported"}, [])
    _mode_claim(caught, "edge", "boundary", ["open", "refuted", "supported"])
    found = mine_run(caught, ["boundary", "regression"])
    assert found[("mode_caught", "mode:boundary")] == "decomposer.failure_modes"

    # Failed with every required claim supported, and no regression claim at all.
    missed = _run(tmp_path, "m", False, {OUTCOME: "supported"}, [])
    _mode_claim(missed, "edge", "boundary", ["supported"])
    found = mine_run(missed, ["boundary", "regression"])
    assert ("coverage_miss", "bugfix/coverage") in found
    assert ("mode_absent_in_miss", "mode:regression") in found
    assert ("mode_absent_in_miss", "mode:boundary") not in found  # it was covered

    # A label the policy doesn't list.
    new = _run(tmp_path, "n", True, {OUTCOME: "supported"}, [])
    _mode_claim(new, "env", "env_python_version", ["supported"])
    assert ("mode_emerging", "mode:env_python_version") in mine_run(new, ["boundary"])


def test_existing_patterns_count_per_failure_mode(tmp_path: Path) -> None:
    run = _run(tmp_path, "r", True, {OUTCOME: "supported"}, [])
    _mode_claim(run, "scope", "scope_creep", ["uncertain"])
    store = RecordStore(Path(run.run_dir) / ".adr" / "record.sqlite")
    event = DecisionEvent(
        event_id="r-x",
        run_id="r",
        harness="claude_code",
        adapter_version="t",
        checkpoint="pre_completion",
        capability="gate",
        deadline_ms=1000,
    )
    store.record_event(event)
    store.record_verdict(
        event, Verdict(decision="block", record_id="r-rx", claim_ids=["r/d/scope"])
    )
    store.close()
    found = mine_run(run, ["scope_creep"])
    # A false alarm on a scope_creep claim is keyed by the mode, whatever the claim said.
    assert (
        found[("false_intervention", "bugfix/state/mode:scope_creep")] == "decomposer.failure_modes"
    )


def test_a_pattern_that_found_nothing_is_mined_only_when_the_agent_asserted_the_claim(
    tmp_path: Path,
) -> None:
    def run(run_id: str, asserted: bool) -> RunResult:
        result = _run(tmp_path, run_id, True, {}, [])
        store = RecordStore(Path(result.run_dir) / ".adr" / "record.sqlite")
        try:
            claim = Claim(
                id=f"{run_id}/d/c1",
                run_id=run_id,
                text="Cart got 2 mugs",
                kind="outcome",
                source="request",
                required=True,
                risk="high",
                template_key="browse/outcome/decomposed:c1",
            )
            for c in [claim, claim.model_copy(update={"status": "uncertain"})]:
                store.record_claim(c)
            if asserted:
                said = claim.model_copy(
                    update={"id": f"{run_id}/d/c1/agent/a1/0", "required": False, "text": "Done."}
                )
                store.record_claim(said)
            store.record_check(
                run_id=run_id,
                claim_id=claim.id,
                tier="ledger",
                method="ledger",
                result="uncertain: No tool call matching /curl.*:8765/cart/ has been seen.",
            )
        finally:
            store.close()
        return result

    key = ("pattern_unmatched", "browse/pattern_unmatched")
    assert mine_run(run("a", True))[key] == "decomposer.guidance"
    assert key not in mine_run(run("b", False))  # the agent never did it: not the pattern's fault
