"""The miner (build plan 5.2): recurring failures across eval runs, by template key.

It reads each run's decision record beside the hidden tests' verdict and counts
four patterns, once per run each:

- ``supported_but_failed``: a required claim ended supported, but the hidden
  tests failed. The policy let a wrong "done" through.
- ``false_intervention``: ADR blocked, asked a human or advised (or would have,
  at a lower level) on a run the hidden tests passed, citing no required claim
  that was refuted at the time (a stop on failing tests is a catch, not a
  false alarm, even when the run went on to pass).
- ``guardrail_hit``: a guardrail overrode the proposed decision.
- ``unchecked_claim``: a required claim was still open or uncertain at the end.
- ``coverage_miss``: every required claim ended supported, but the hidden tests
  failed: some requirement had no claim, or a claim was wrongly supported. Keyed
  by task type, since no single claim is to blame.
- ``model_supported_but_failed`` / ``model_refuted_but_passed``: a T2 or T3
  model's last verdict on a required claim said supported (or refuted), and the
  hidden tests disagreed. Advisory or not, it is what the model would decide.
- ``model_abstained``: its last verdict was undecided, whatever the outcome.
- ``pattern_unmatched``: a required claim ended unsettled because its check's
  pattern found nothing to read ("No tool call matching ...", "found no items"),
  although the agent asserted the claim. The decomposer's pattern didn't fit what the
  agent did. Keyed by task type; the rule is the decomposer's guidance.
- ``critic_objection_upheld``: the critic's objection to a claim was confirmed by
  its check. Keyed by the claim it targeted: that claim's checks missed it.

Failure-mode claims (revision R9) key as ``<task type>/<kind>/mode:<label>``, so
every pattern above already counts per failure mode. Three more are about modes:

- ``mode_caught``: a claim of that mode was refuted during the run, and the run
  passed: a real problem caught and fixed. Evidence to keep the mode.
- ``mode_absent_in_miss``: a coverage miss in which a policy category had no claim.
  A correlation, not attribution: matching the failed hidden test to a mode is not
  built, so it counts which modes keep being absent when runs fail.
- ``mode_emerging``: a label the decomposer or critic used that the policy doesn't
  list. One that recurs is a candidate for the list.

Runs with a harness error are skipped (they were never scored), and so are runs
without ADR. Patterns are ranked by how many runs show them.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from adr.claims.coverage import TEMPLATE as COVERAGE_TEMPLATE
from adr.core import paths
from adr.eval.regression import interventions
from adr.eval.runner import RunResult
from adr.policy.store import load_policy
from adr.record.store import RecordStore
from adr.verify.catalog import pattern_missed, unsettled_model_only
from adr.verify.labelling import last_verdicts

PatternKind = Literal[
    "supported_but_failed",
    "false_intervention",
    "guardrail_hit",
    "unchecked_claim",
    "coverage_miss",
    "model_supported_but_failed",
    "model_refuted_but_passed",
    "model_abstained",
    "critic_objection_upheld",
    "pattern_unmatched",
    "mode_caught",
    "mode_absent_in_miss",
    "mode_emerging",
]
# A model's own reading of its score, the T2 default: within 0.1 of 0.5 abstains.
SAID_SUPPORTED, SAID_REFUTED = 0.6, 0.4
EXAMPLES = 5


@dataclass
class Pattern:
    kind: PatternKind
    key: str  # a template key; a guardrail; or "<checkpoint>/risk_gate" for a gate verdict
    rule: str  # the policy rule involved, as a path into the policy file
    run_ids: list[str] = field(default_factory=list)  # every run that shows it

    @property
    def count(self) -> int:
        return len(self.run_ids)

    @property
    def examples(self) -> list[str]:
        return self.run_ids[:EXAMPLES]


def _rule(key: str) -> str:
    """``bugfix/outcome/original_failure`` -> ``required_claims.bugfix.original_failure``."""
    parts = key.split("/")
    if len(parts) == 3:
        # The decomposer's and critic's claims come from models, not policy templates.
        if parts[2].startswith("mode:"):
            return "decomposer.failure_modes"
        if parts[2].startswith("decomposed:"):
            return "decomposer"
        if parts[2].startswith(("critic:", "objection:")):
            return "critic"
        # A coverage claim is a request part the decomposer left uncovered: the lever
        # is the decomposer, not a policy template.
        if _is_coverage(key):
            return "decomposer.guidance"
        return f"required_claims.{parts[0]}.{parts[2]}"
    if key.startswith("mode:"):
        return "decomposer.failure_modes"
    if key.endswith("/pattern_unmatched"):
        return "decomposer.guidance"
    if key.endswith("/coverage"):
        return f"required_claims.{parts[0]}"
    if key.endswith("/risk_gate"):
        return "gate.risk"
    return "-" if key.endswith("/uncited") else "guardrails"


def _is_coverage(key: str) -> bool:
    """``<task type>/coverage/uncovered``, a coverage claim's template key."""
    return key.split("/", 1)[-1] == COVERAGE_TEMPLATE


def _routed(kind: PatternKind, key: str) -> str:
    """The policy rule a pattern points the proposer at. Of a coverage claim's patterns,
    only a false alarm is the policy's to fix: the decomposer split off a part nobody
    needed. Its others are about the coverage check itself, whose question and evidence
    are code, so they get no rule ("-") and the cycle proposes nothing for them."""
    if _is_coverage(key) and kind != "false_intervention":
        return "-"
    return _rule(key)


def mine_run(
    result: RunResult, categories: Iterable[str] = ()
) -> dict[tuple[PatternKind, str], str]:
    """The patterns one run shows, as {(kind, key): rule}. Empty without a record.
    ``categories`` are the policy's failure-mode labels."""
    categories = set(categories)
    db = paths.db_path(Path(result.run_dir))
    if result.error is not None or not db.exists():
        return {}
    store = RecordStore(db)
    try:
        claims = [json.loads(r["claim_json"]) for r in store.latest_claims(result.run_id)]
        verdicts = store.verdicts_for_run(result.run_id)
        hits = interventions(store, result)
        model = [v for v in last_verdicts(store) if v["run_id"] == result.run_id]
        objections = store.objections_for_run(result.run_id)
        history = store.claim_history(result.run_id)
        checks = store.checks_for_run(result.run_id)
    finally:
        store.close()
    by_id = {c["id"]: c for c in claims}
    found: dict[tuple[PatternKind, str], str] = {}

    def add(kind: PatternKind, key: str) -> None:
        found[(kind, key)] = _routed(kind, key)

    required = [c for c in claims if c["required"]]
    supported = all(
        c["status"] in ("supported", "waived") for c in required if not unsettled_model_only(c)
    )
    task_type = (required or claims or [{"template_key": "?"}])[0]["template_key"].split("/")[0]
    covered = {c["failure_mode"] for c in claims if c.get("failure_mode")}
    if required and supported and not result.oracle_passed:
        add("coverage_miss", f"{task_type}/coverage")
        for label in sorted(categories - covered):
            add("mode_absent_in_miss", f"mode:{label}")
    for label in sorted(covered - categories):
        add("mode_emerging", f"mode:{label}")
    if result.oracle_passed:
        refuted = {h["claim_id"] for h in history if h["status"] == "refuted"}
        for c in claims:
            if c.get("failure_mode") and c["id"] in refuted:
                add("mode_caught", f"mode:{c['failure_mode']}")
    for claim in claims:
        if not claim["required"]:
            continue
        if claim["status"] == "supported" and not result.oracle_passed:
            add("supported_but_failed", claim["template_key"])
        elif claim["status"] in ("open", "uncertain"):
            add("unchecked_claim", claim["template_key"])
    last_ledger = {c["claim_id"]: c["result"] for c in checks if c["tier"] == "ledger"}
    for claim in claims:
        asserted = any(i.startswith(claim["id"] + "/agent/") for i in by_id)
        if (
            claim["required"]
            and claim["status"] in ("open", "uncertain")
            and asserted
            and pattern_missed(last_ledger.get(claim["id"], ""))
        ):
            add("pattern_unmatched", f"{task_type}/pattern_unmatched")
    for v in model:
        claim = by_id.get(v["claim_id"])
        if claim is None or not claim["required"]:
            continue
        score = float(v["score"])
        if score >= SAID_SUPPORTED and not result.oracle_passed:
            add("model_supported_but_failed", claim["template_key"])
        elif score <= SAID_REFUTED and result.oracle_passed:
            add("model_refuted_but_passed", claim["template_key"])
        elif SAID_REFUTED < score < SAID_SUPPORTED:
            add("model_abstained", claim["template_key"])
    for o in objections:
        data = json.loads(o["objection_json"])
        target, raised = by_id.get(o["claim_id"]), by_id.get(data.get("objection_claim", ""))
        if target is not None and raised is not None and raised["status"] == "refuted":
            add("critic_objection_upheld", target["template_key"])
    for v in verdicts:
        for name in json.loads(v["guardrail_hits_json"]):
            add("guardrail_hit", name)
    for hit in hits:
        if not hit.justified:
            for key in hit.keys:
                add("false_intervention", key)
    return found


def mine(results: list[RunResult], categories: Iterable[str] | None = None) -> list[Pattern]:
    """Patterns across runs, most runs first. ``categories`` default to the packaged
    policy's failure modes."""
    if categories is None:
        categories = load_policy().policy.decomposer.failure_modes
    categories = list(categories)
    patterns: dict[tuple[PatternKind, str], Pattern] = {}
    for result in results:
        for (kind, key), rule in mine_run(result, categories).items():
            pattern = patterns.setdefault((kind, key), Pattern(kind, key, rule))
            pattern.run_ids.append(result.run_id)
    return sorted(patterns.values(), key=lambda p: (-p.count, p.kind, p.key))


def render_markdown(patterns: list[Pattern]) -> str:
    if not patterns:
        return "No recurring failures found."
    lines = ["| Runs | Pattern | Key | Policy rule | Example runs |", "|---|---|---|---|---|"]
    lines += [
        f"| {p.count} | {p.kind} | `{p.key}` | `{p.rule}` | {', '.join(p.examples)} |"
        for p in patterns
    ]
    return "\n".join(lines)
