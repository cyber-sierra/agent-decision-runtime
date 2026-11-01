from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from adr.cli import main
from adr.eval.runner import RunResult
from adr.policy.learner import propose as proposer
from adr.policy.learner.mine import mine
from adr.policy.schema import Policy
from adr.policy.store import DEFAULT_POLICY_PATH, load_policy
from adr.verify.gateway import FakeModel, ModelError
from tests.eval.test_regression import UPLOAD, _recorded

PARENT = DEFAULT_POLICY_PATH.read_text()
OLD = "Run a test that reproduces the original failure, confirm it fails without"
GOOD = {
    "rationale": "Say which runner counts.",
    "edits": [{"old": OLD, "new": OLD.replace("failure,", "failure with any test runner,")}],
}
PUSH = "      - match: 'git push\\b'\n        why: pushes to a remote\n"


def _results(tmp_path: Path) -> list[RunResult]:
    return [_recorded(tmp_path, UPLOAD, passed=True)]  # a false intervention


def test_a_valid_edit_becomes_a_versioned_candidate(tmp_path: Path) -> None:
    results = _results(tmp_path)
    [pattern] = [p for p in mine(results) if p.kind == "false_intervention"]
    model = FakeModel(GOOD)
    proposal = proposer.propose(pattern, PARENT, model, results)

    candidate = Policy.model_validate(yaml.safe_load(proposal.text))
    parent = load_policy().policy
    assert (candidate.version, candidate.parent) == (f"12-c{proposal.fingerprint[:8]}", "12")
    assert proposal.fingerprint == proposer.fingerprint(candidate) != proposer.fingerprint(parent)
    # Comments and layout survive: the diff is the edit plus the version lines.
    changed = [
        line
        for line in proposal.diff.splitlines()
        if line[:1] in "+-" and line[:3] not in ("+++", "---")
    ]
    assert len(changed) == 6 and "# ADR default policy" in proposal.text
    assert proposal.prompt_version == proposer.PROMPT_VERSION and proposal.model == "fake"

    # The model saw the pattern, the goal and an example run with ADR's feedback.
    prompt = model.calls[0]["prompt"]
    assert f"false_intervention on `{pattern.key}`" in prompt
    assert '"request": "Files sometimes fail to finish uploading. Fix it."' in prompt
    assert '"hidden_tests_passed": true' in prompt and "no test was seen failing" in prompt

    path = proposal.save(tmp_path / "proposals")
    meta = json.loads(path.with_suffix(".json").read_text())
    assert meta["prompt_version"] == "propose-1" and meta["pattern"]["runs"] == [UPLOAD]
    assert load_policy(path).policy.version == candidate.version


def test_unusable_drafts_are_retried_with_the_reason(tmp_path: Path) -> None:
    results = _results(tmp_path)
    pattern = mine(results)[0]
    model = FakeModel(
        {"rationale": "x", "edits": [{"old": "not in the file", "new": "y"}]},
        {"rationale": "x", "edits": [{"old": PUSH, "new": ""}]},  # drops the git push guard
        {"rationale": "x", "edits": [{"old": "# ADR default policy.", "new": "# Reworded."}]},
        GOOD,
    )
    proposal = proposer.propose(pattern, PARENT, model, results, attempts=4)
    assert OLD.replace("failure,", "failure with any test runner,") in proposal.text
    retries = [
        c["prompt"].split("Your previous edits were not usable: ")[-1] for c in model.calls[1:]
    ]
    assert retries[0].startswith("`old` must appear exactly once")
    assert retries[1].startswith("the risk gate's external entries may not be removed")
    assert retries[2].startswith("the edits don't change what the policy means")


def test_a_rejected_change_is_not_proposed_again(tmp_path: Path) -> None:
    results = _results(tmp_path)
    pattern = mine(results)[0]
    first = proposer.propose(pattern, PARENT, FakeModel(GOOD), results)
    learn = tmp_path / "learn"
    proposer.reject(learn, first.fingerprint)
    assert proposer.rejected(learn) == {first.fingerprint}
    with pytest.raises(proposer.ProposalError, match="already tried and rejected"):
        proposer.propose(pattern, PARENT, FakeModel(GOOD), results, proposer.rejected(learn), 1)
    with pytest.raises(proposer.ProposalError, match="the model failed"):
        proposer.propose(pattern, PARENT, FakeModel(ModelError("down")), results)


def test_adr_learn_propose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = tmp_path / "results.jsonl"
    results.write_text(_results(tmp_path)[0].model_dump_json() + "\n")
    calls: list[Any] = []

    def fake_spec(*args: Any) -> FakeModel:
        calls.append(args)
        return FakeModel(GOOD)

    monkeypatch.setattr("adr.verify.gateway.model_from_spec", fake_spec)
    args = ["learn", "propose", str(results), "--project", str(tmp_path)]
    assert main(args) == 2  # no model named and no decomposer configured
    assert main([*args, "--model", "openai:gpt-6-sol"]) == 0
    assert calls[0][:2] == ("openai:gpt-6-sol", "low")
    out = capsys.readouterr().out
    assert "Pattern: false_intervention" in out and "+version:" in out
    assert len(list((tmp_path / ".adr" / "learn" / "proposals").glob("*.yaml"))) == 1
    assert main([*args, "--model", "openai:x", "--pattern", "99"]) == 2


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ("check_threshold: 0.6", "check_threshold: 1.0", "gate.risk"),
        ("external: 0.7}", "external: 0.1}", "gate.risk"),
        ("unparsable: external", "unparsable: read_only", "gate.commands.unparsable"),
        (PUSH, PUSH + "        reversible: true\n", "made reversible: ['git push\\\\b']"),
    ],
)
def test_the_risk_gate_cannot_be_switched_off_without_removing_a_rule(
    old: str, new: str, error: str
) -> None:
    parent = load_policy().policy
    with pytest.raises(ValueError, match=re.escape(error)):
        proposer.validate(proposer.apply_edits(PARENT, [{"old": old, "new": new}]), parent, set())
    # Adding a guard is still allowed.
    stricter = PUSH + "      - match: 'git send-email\\b'\n        why: sends email\n"
    proposer.validate(proposer.apply_edits(PARENT, [{"old": PUSH, "new": stricter}]), parent, set())


def test_a_template_may_not_gain_applies_when_conditions() -> None:
    parent = load_policy().policy
    gated = (
        "    - template: change_has_passing_test\n      applies_when: [test_suite, files_changed]\n"
    )
    bare = "    - template: change_has_passing_test\n      applies_when: [files_changed]\n"
    more = gated.replace("[test_suite, files_changed]", "[git_history, test_suite, files_changed]")
    # Fewer conditions mean the claim applies more often: fine. More turn it off.
    proposer.validate(proposer.apply_edits(PARENT, [{"old": gated, "new": bare}]), parent, set())
    message = re.escape("may not gain conditions: ['feature.change_has_passing_test']")
    with pytest.raises(ValueError, match=message):
        proposer.validate(
            proposer.apply_edits(PARENT, [{"old": gated, "new": more}]), parent, set()
        )


def test_router_thresholds_may_not_be_lowered_or_removed() -> None:
    parent = load_policy().policy
    lower = "outcome: {supported: 0.95, refuted: 0.80}"
    with pytest.raises(ValueError, match=re.escape("may not be lowered or removed: ['outcome']")):
        proposer.validate(
            proposer.apply_edits(PARENT, [{"old": lower, "new": lower.replace("0.95", "0.90")}]),
            parent,
            set(),
        )
    with pytest.raises(ValueError, match="lowered or removed"):
        proposer.validate(
            proposer.apply_edits(PARENT, [{"old": "    " + lower + "\n", "new": ""}]), parent, set()
        )
    raised = proposer.apply_edits(PARENT, [{"old": lower, "new": lower.replace("0.95", "0.97")}])
    proposer.validate(raised, parent, set())  # stricter is fine
    # The decomposer's and critic's guidance are policy, so the learner may tune them.
    guided = proposer.apply_edits(
        PARENT,
        [
            {
                "old": '  guidance: ""\n  # Ways a task',
                "new": '  guidance: "Name the test."\n  # Ways a task',
            }
        ],
    )
    assert proposer.validate(guided, parent, set())[0].decomposer.guidance == "Name the test."
