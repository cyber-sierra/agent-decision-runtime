"""Try and gate (build plan 5.4): a candidate policy against its parent, as eval runs.

In order, cheapest first, stopping at the first failure:

1. The regression suite: free, no agent. A candidate that loses a case its
   parent passes is rejected before anything is spent.
2. Tuning: the candidate runs on the tuning tasks, one seed, paired by task with
   the parent's runs. It goes on only if it improves: more tasks pass, or as
   many pass with fewer false interventions.
3. Validation: the same on the validation tasks. Adopt if either
   - success rises: the difference's paired-bootstrap 95% interval is above
     zero, and false interventions rise no more than the bound; or
   - false interventions fall with no success loss: the difference is at least
     zero and its interval's low end is no lower than ``-success_loss``
     (non-inferiority, since runs are noisy even under one policy).
   Either way, cost per run must stay inside its bound.

The parent's runs are cached per (parent hash, ADR's code, stage, arm, agent
model, and the tier config for model-tier arms) and
reused across candidates until a new version is adopted; only missing tasks run.
Statistical power comes from more tasks, not more seeds.

Adoption itself (5.5) is a separate, human step: this only decides and reports.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Literal

import adr
from adr.core import paths
from adr.eval.agent import AgentRunner
from adr.eval.arms import Arm
from adr.eval.regression import Case, interventions, regressions, run_suite
from adr.eval.runner import EvalSettings, RunResult, load_results
from adr.eval.runner import run_suite as run_eval
from adr.eval.summary import scored
from adr.eval.tasks import Task
from adr.policy.store import load_policy
from adr.record.store import RecordStore

BOOTSTRAP_SAMPLES = 2000
Stage = Literal["tuning", "validation"]


@dataclass(frozen=True)
class Bounds:
    # Share of runs with a false intervention: candidate minus parent, at most.
    false_intervention_rise: float = 0.0
    # Mean cost per run (agent plus ADR's model calls), candidate over parent, at most.
    cost_ratio: float = 1.1
    # A false-intervention fix may be adopted without a success rise, if the success
    # difference's 95% interval reaches no lower than this below zero.
    success_loss: float = 0.1


@dataclass
class Comparison:
    stage: Stage
    pairs: int
    candidate_passed: int
    parent_passed: int
    delta: float  # success-rate difference, candidate minus parent
    interval: tuple[float, float]  # paired-bootstrap 95% interval of the delta
    # Share of runs with a false intervention, over the pairs both policies passed:
    # only a passed run can have one, so a candidate that passes more would
    # otherwise look worse.
    candidate_false_rate: float
    parent_false_rate: float
    candidate_cost: float | None  # mean per run; None when any run's cost is unknown
    parent_cost: float | None
    run_ids: list[tuple[str, str]] = field(default_factory=list)  # (candidate, parent) per pair


@dataclass
class TrialReport:
    candidate: str  # version@hash
    parent: str
    regressed: list[str] = field(default_factory=list)  # regression case ids
    fixed: list[str] = field(default_factory=list)
    tuning: Comparison | None = None
    validation: Comparison | None = None
    decision: Literal["adopt", "reject"] = "reject"
    reasons: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


def false_intervened(result: RunResult) -> bool:
    """Whether ADR intervened without cause in this run (see regression.interventions)."""
    db = paths.db_path(Path(result.run_dir))
    if not db.exists():
        return False
    store = RecordStore(db)
    try:
        return any(not hit.justified for hit in interventions(store, result))
    finally:
        store.close()


def _cost(runs: list[RunResult]) -> float | None:
    costs = [
        None
        if r.agent_cost_usd is None or r.adr_cost_usd is None
        else r.agent_cost_usd + r.adr_cost_usd
        for r in runs
    ]
    known = [c for c in costs if c is not None]
    return round(sum(known) / len(known), 4) if known and len(known) == len(costs) else None


def _false_rate(runs: list[RunResult]) -> float:
    return sum(map(false_intervened, runs)) / len(runs) if runs else 0.0


def bootstrap(
    diffs: list[int], samples: int = BOOTSTRAP_SAMPLES, seed: int = 0
) -> tuple[float, float]:
    """95% interval of the mean of paired differences, resampling pairs."""
    if not diffs:
        return (0.0, 0.0)
    rng = random.Random(seed)
    n = len(diffs)
    means = sorted(sum(rng.choices(diffs, k=n)) / n for _ in range(samples))
    return (means[int(0.025 * samples)], means[int(0.975 * samples) - 1])


def compare(stage: Stage, candidate: list[RunResult], parent: list[RunResult]) -> Comparison:
    """Paired by (task, seed) over runs both sides scored."""
    a = {(r.task, r.seed): r for r in scored(candidate)}
    b = {(r.task, r.seed): r for r in scored(parent)}
    keys = sorted(a.keys() & b.keys())
    ca, pb = [a[k] for k in keys], [b[k] for k in keys]
    n = len(keys)
    both = [(x, y) for x, y in zip(ca, pb, strict=True) if x.oracle_passed and y.oracle_passed]
    return Comparison(
        stage=stage,
        pairs=n,
        candidate_passed=sum(r.oracle_passed for r in ca),
        parent_passed=sum(r.oracle_passed for r in pb),
        delta=(sum(r.oracle_passed for r in ca) - sum(r.oracle_passed for r in pb)) / n
        if n
        else 0.0,
        interval=bootstrap(
            [int(x.oracle_passed) - int(y.oracle_passed) for x, y in zip(ca, pb, strict=True)]
        ),
        candidate_false_rate=_false_rate([x for x, y in both]),
        parent_false_rate=_false_rate([y for x, y in both]),
        candidate_cost=_cost(ca),
        parent_cost=_cost(pb),
        run_ids=[(x.run_id, y.run_id) for x, y in zip(ca, pb, strict=True)],
    )


def improved(c: Comparison) -> bool:
    """Tuning's bar: more tasks pass, or as many with fewer false interventions."""
    return c.pairs > 0 and (
        c.delta > 0 or (c.delta == 0 and c.candidate_false_rate < c.parent_false_rate)
    )


def gate(c: Comparison, bounds: Bounds) -> list[str]:
    """Why validation does not adopt the candidate; empty when it does."""
    reasons = []
    lo, hi = c.interval
    rise = c.candidate_false_rate - c.parent_false_rate
    if lo > 0:
        if rise > bounds.false_intervention_rise:
            reasons.append(f"false interventions rose by {rise:.3f} of runs")
    elif rise >= 0:
        reasons.append(
            f"validation success delta {c.delta:+.3f} [{lo:+.3f}, {hi:+.3f}] is not above 0,"
            " and false interventions did not fall"
        )
    elif c.delta < 0 or lo < -bounds.success_loss:
        reasons.append(
            f"false interventions fell by {-rise:.3f} of runs, but success may have dropped:"
            f" delta {c.delta:+.3f} [{lo:+.3f}, {hi:+.3f}], allowed down to"
            f" {-bounds.success_loss:+.3f}"
        )
    if c.candidate_cost is None or c.parent_cost is None:
        reasons.append("cost per run is unknown for some runs")
    elif c.parent_cost > 0 and c.candidate_cost / c.parent_cost > bounds.cost_ratio:
        reasons.append(f"cost per run rose {c.candidate_cost / c.parent_cost:.2f}x")
    return reasons


@dataclass
class TrialSetup:
    """What the trial's eval runs need, besides the policy."""

    agent: AgentRunner
    settings: EvalSettings  # its ``out`` and ``policy`` are set per run batch
    arm: Arm
    learn_dir: Path
    on_result: Callable[[RunResult], None] | None = None


def code_id(plugin_dir: Path) -> str:
    """ADR's own code and plugin, so runs cached under older code are never
    compared with a candidate's runs under newer code."""
    digest = hashlib.sha256()
    for root, pattern in ((Path(adr.__file__).parent, "*.py"), (plugin_dir, "*")):
        for path in sorted(p for p in root.rglob(pattern) if p.is_file()):
            digest.update(str(path.relative_to(root)).encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:12]


def _cache_key(parent_hash: str, stage: Stage, setup: TrialSetup) -> str:
    """Everything that changes the parent's runs besides the tasks."""
    model = re.sub(r"[^A-Za-z0-9.-]+", "_", setup.settings.model or "default")
    key = (
        f"{parent_hash[:12]}-{code_id(setup.settings.plugin_dir)}-{stage}-{setup.arm.name}-{model}"
    )
    tiers = setup.settings.tier_models
    return f"{key}-{tiers.hash[:12]}" if setup.arm.tiers and tiers is not None else key


def _run(tasks: list[Task], policy: Path, out: Path, setup: TrialSetup) -> list[RunResult]:
    settings = replace(setup.settings, out=out, policy=policy)
    return run_eval(tasks, [setup.arm], 1, setup.agent, settings, setup.on_result)


def parent_runs(
    stage: Stage, tasks: list[Task], parent: Path, setup: TrialSetup
) -> list[RunResult]:
    """The parent's runs on ``tasks``, from the cache, running only what's missing."""
    loaded = load_policy(parent)
    cache = setup.learn_dir / "baselines" / _cache_key(loaded.hash, stage, setup)
    have: dict[str, RunResult] = {}
    for batch in sorted(cache.glob("*.jsonl")):
        for r in load_results(batch):
            if r.error is None:
                have[r.task] = r
    missing = [t for t in tasks if t.name not in have]
    if missing:
        for r in _run(missing, parent, cache / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl", setup):
            if r.error is None:
                have[r.task] = r
    return [have[t.name] for t in tasks if t.name in have]


def try_candidate(
    candidate: Path,
    parent: Path,
    cases: list[Case],
    tuning: list[Task],
    validation: list[Task],
    setup: TrialSetup,
    bounds: Bounds | None = None,
) -> TrialReport:
    bounds = bounds or Bounds()
    cand, par = load_policy(candidate), load_policy(parent)
    report = TrialReport(
        candidate=f"{cand.policy.version}@{cand.hash[:12]}",
        parent=f"{par.policy.version}@{par.hash[:12]}",
    )
    trial_dir = setup.learn_dir / "trials" / cand.hash[:16]

    base, new = run_suite(cases, par), run_suite(cases, cand)
    report.regressed, report.fixed = regressions(new, base), regressions(base, new)
    if report.regressed:
        report.reasons.append(f"regressed on {len(report.regressed)} regression case(s)")
        return _saved(report, trial_dir)

    stages: tuple[tuple[Stage, list[Task]], ...] = (("tuning", tuning), ("validation", validation))
    for stage, tasks in stages:
        theirs = parent_runs(stage, tasks, parent, setup)
        ours = _run(tasks, candidate, trial_dir / f"{stage}.jsonl", setup)
        result = compare(stage, ours, theirs)
        if stage == "tuning":
            report.tuning = result
            if not improved(result):
                report.reasons.append(
                    f"no improvement on tuning: {result.candidate_passed} vs"
                    f" {result.parent_passed} of {result.pairs} passed, false interventions"
                    f" {result.candidate_false_rate:.2f} vs {result.parent_false_rate:.2f}"
                )
                return _saved(report, trial_dir)
        else:
            report.validation = result
            report.reasons = gate(result, bounds)
    report.decision = "reject" if report.reasons else "adopt"
    return _saved(report, trial_dir)


def _saved(report: TrialReport, trial_dir: Path) -> TrialReport:
    trial_dir.mkdir(parents=True, exist_ok=True)
    (trial_dir / "report.json").write_text(report.to_json())
    return report
