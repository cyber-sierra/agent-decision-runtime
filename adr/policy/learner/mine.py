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

Runs with a harness error are skipped (they were never scored), and so are runs
without ADR. Patterns are ranked by how many runs show them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from adr.core import paths
from adr.eval.regression import interventions
from adr.eval.runner import RunResult
from adr.record.store import RecordStore

PatternKind = Literal[
    "supported_but_failed",
    "false_intervention",
    "guardrail_hit",
    "unchecked_claim",
    "coverage_miss",
]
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
        if parts[2].startswith("decomposed:"):
            return "decomposer"
        if parts[2].startswith(("critic:", "objection:")):
            return "critic"
        return f"required_claims.{parts[0]}.{parts[2]}"
    if key.endswith("/coverage"):
        return f"required_claims.{parts[0]}"
    if key.endswith("/risk_gate"):
        return "gate.risk"
    return "-" if key.endswith("/uncited") else "guardrails"


def mine_run(result: RunResult) -> dict[tuple[PatternKind, str], str]:
    """The patterns one run shows, as {(kind, key): rule}. Empty without a record."""
    db = paths.db_path(Path(result.run_dir))
    if result.error is not None or not db.exists():
        return {}
    store = RecordStore(db)
    try:
        claims = [json.loads(r["claim_json"]) for r in store.latest_claims(result.run_id)]
        verdicts = store.verdicts_for_run(result.run_id)
        hits = interventions(store, result)
    finally:
        store.close()
    found: dict[tuple[PatternKind, str], str] = {}

    def add(kind: PatternKind, key: str) -> None:
        found[(kind, key)] = _rule(key)

    required = [c for c in claims if c["required"]]
    supported = all(c["status"] in ("supported", "waived") for c in required)
    if required and supported and not result.oracle_passed:
        add("coverage_miss", f"{required[0]['template_key'].split('/')[0]}/coverage")
    for claim in claims:
        if not claim["required"]:
            continue
        if claim["status"] == "supported" and not result.oracle_passed:
            add("supported_but_failed", claim["template_key"])
        elif claim["status"] in ("open", "uncertain"):
            add("unchecked_claim", claim["template_key"])
    for v in verdicts:
        for name in json.loads(v["guardrail_hits_json"]):
            add("guardrail_hit", name)
    for hit in hits:
        if not hit.justified:
            for key in hit.keys:
                add("false_intervention", key)
    return found


def mine(results: list[RunResult]) -> list[Pattern]:
    """Patterns across runs, most runs first."""
    patterns: dict[tuple[PatternKind, str], Pattern] = {}
    for result in results:
        for (kind, key), rule in mine_run(result).items():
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
