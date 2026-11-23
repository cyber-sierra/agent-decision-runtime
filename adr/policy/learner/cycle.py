"""One learning cycle (build plan 5.7): mine, propose and try, under a spend cap.

1. The eval results become regression cases (new ones join the suite).
2. The miner ranks recurring failures; the top ``candidates`` patterns each get
   one proposal. A pattern the model can't produce a usable change for is skipped.
3. Each candidate is tried against the parent in turn.

Spend counts every proposal's model cost and every eval run's agent and ADR
cost; a run whose cost is unknown counts as zero. The cap is checked after each
run, so the cycle stops at most one run past it; the cached parent runs are
kept for the next cycle. Adoption is never automatic: the report names the
candidates that cleared every bar, and a person keeps one with `adr learn keep`.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from adr.eval import regression
from adr.eval.runner import RunResult
from adr.eval.tasks import Task
from adr.policy.learner import propose, trial
from adr.policy.learner.mine import mine
from adr.policy.store import load_policy
from adr.verify.gateway import StructuredModel

Outcome = Literal["adopt", "reject", "no proposal", "stopped at cap"]


class SpendCapReached(Exception):
    pass


@dataclass
class Entry:
    pattern: str  # "<kind> <key> (<runs> runs)"
    outcome: Outcome
    candidate: str | None = None  # the proposal's file
    reasons: list[str] = field(default_factory=list)


@dataclass
class CycleReport:
    started_at: str
    parent: str  # version@hash
    cap_usd: float
    spent_usd: float = 0.0
    cases: int = 0
    new_cases: int = 0
    entries: list[Entry] = field(default_factory=list)

    @property
    def winners(self) -> list[str]:
        return [e.candidate for e in self.entries if e.outcome == "adopt" and e.candidate]

    def save(self, learn_dir: Path) -> Path:
        path = learn_dir / "cycles" / f"{self.started_at.replace(':', '')}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))
        return path


def run_cycle(
    results: list[RunResult],
    cases_dir: Path,
    parent: Path,
    model: StructuredModel,
    setup: trial.TrialSetup,
    tuning: list[Task],
    validation: list[Task],
    cap_usd: float,
    candidates: int = 5,
    bounds: trial.Bounds | None = None,
) -> CycleReport:
    loaded = load_policy(parent)
    report = CycleReport(
        started_at=datetime.now(UTC).isoformat(timespec="seconds"),
        parent=f"{loaded.policy.version}@{loaded.hash[:12]}",
        cap_usd=cap_usd,
    )
    extracted = [c for r in results for c in regression.extract(r)]
    report.new_cases = len(regression.save(extracted, cases_dir))
    cases = regression.load(cases_dir)
    report.cases = len(cases)

    def spend(usd: float | None) -> None:
        report.spent_usd = round(report.spent_usd + (usd or 0.0), 4)
        if report.spent_usd >= cap_usd:
            raise SpendCapReached

    def count_run(r: RunResult) -> None:
        if setup.on_result is not None:
            setup.on_result(r)
        spend((r.agent_cost_usd or 0.0) + (r.adr_cost_usd or 0.0))

    counted = replace(setup, on_result=count_run)
    parent_text = parent.read_text()
    learn_dir = setup.learn_dir
    capped = False
    # A pattern with no policy rule ("-") is nothing a policy edit can fix.
    actionable = [p for p in mine(results) if p.rule != "-"]
    for pattern in actionable[:candidates]:
        entry = Entry(f"{pattern.kind} {pattern.key} ({pattern.count} runs)", "stopped at cap")
        report.entries.append(entry)
        if capped:
            continue
        try:
            proposal = propose.propose(
                pattern, parent_text, model, results, propose.rejected(learn_dir)
            )
        except propose.ProposalError as exc:
            entry.outcome, entry.reasons = "no proposal", [str(exc)]
            continue
        entry.candidate = str(proposal.save(learn_dir / "proposals"))
        try:
            spend(proposal.cost_usd)
            tried = trial.try_candidate(
                Path(entry.candidate), parent, cases, tuning, validation, counted, bounds
            )
        except SpendCapReached:
            capped = True
            entry.reasons = [f"spend reached the ${cap_usd:.2f} cap"]
            continue
        entry.outcome, entry.reasons = tried.decision, tried.reasons
    report.save(learn_dir)
    return report


def render(report: CycleReport) -> str:
    lines = [
        f"Cycle {report.started_at} against {report.parent}:"
        f" ${report.spent_usd:.2f} of ${report.cap_usd:.2f},"
        f" {report.cases} regression cases ({report.new_cases} new).",
        "",
        "| Pattern | Outcome | Candidate | Why |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {e.pattern} | {e.outcome} | {Path(e.candidate).name if e.candidate else '–'} |"
        f" {'; '.join(e.reasons) or '–'} |"
        for e in report.entries
    ]
    if not report.entries:
        lines.append("| – | no recurring failures | – | – |")
    if report.winners:
        lines += ["", "Cleared every bar; review the diff and keep at most one:"]
        lines += [f"  adr learn keep {w}" for w in report.winners]
    return "\n".join(lines)
