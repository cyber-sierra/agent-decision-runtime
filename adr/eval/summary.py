"""Pair the runs of each (task, seed) across arms and summarize them."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from statistics import median

from adr.eval.arms import BASELINE
from adr.eval.runner import RunResult

PairKey = tuple[str, int]  # (task, seed)


@dataclass
class ArmStats:
    arm: str
    runs: int
    passed: int
    median_wall_s: float | None
    median_added_ms: float | None
    median_adr_calls: float | None
    blocks: int
    advises: int
    would_block: int
    agent_errors: int  # timeouts and agent-side errors, still scored
    cost_usd: float | None
    model_calls: int = 0  # T2 and T3 checks

    @property
    def success(self) -> float:
        return self.passed / self.runs if self.runs else 0.0


@dataclass
class PairStats:
    arm: str
    baseline: str
    pairs: int
    both: int
    arm_only: int  # the arm passed where the baseline failed
    baseline_only: int  # the baseline passed where the arm failed
    neither: int
    median_wall_delta_s: float | None

    @property
    def delta(self) -> float:
        """Success-rate difference, arm minus baseline, over the paired runs."""
        return (self.arm_only - self.baseline_only) / self.pairs if self.pairs else 0.0


def scored(results: list[RunResult]) -> list[RunResult]:
    """Runs that reached a fair score: harness errors are left out."""
    return [r for r in results if r.error is None]


def _median(values: list[float]) -> float | None:
    return round(median(values), 2) if values else None


def arm_order(results: list[RunResult]) -> list[str]:
    seen: dict[str, None] = {}
    for r in results:
        seen.setdefault(r.arm, None)
    return list(seen)


def arm_stats(results: list[RunResult]) -> list[ArmStats]:
    by_arm: dict[str, list[RunResult]] = defaultdict(list)
    for r in scored(results):
        by_arm[r.arm].append(r)
    stats = []
    for arm in arm_order(results):
        runs = by_arm.get(arm, [])
        uses_adr = any(r.adr_calls for r in runs)
        costs = [r.agent_cost_usd for r in runs if r.agent_cost_usd is not None]
        stats.append(
            ArmStats(
                arm=arm,
                runs=len(runs),
                passed=sum(r.oracle_passed for r in runs),
                median_wall_s=_median([r.wall_s for r in runs]),
                median_added_ms=_median([r.adr_added_ms for r in runs]) if uses_adr else None,
                median_adr_calls=_median([float(r.adr_calls) for r in runs]) if uses_adr else None,
                blocks=sum(r.blocks for r in runs),
                advises=sum(r.advises for r in runs),
                would_block=sum(r.would_block for r in runs),
                agent_errors=sum(r.agent_timed_out or r.agent_is_error for r in runs),
                cost_usd=round(sum(costs) + sum(r.adr_cost_usd or 0.0 for r in runs), 4)
                if costs and all(r.adr_cost_usd is not None for r in runs)
                else None,
                model_calls=sum(r.model_calls for r in runs),
            )
        )
    return stats


def pair(results: list[RunResult]) -> dict[PairKey, dict[str, RunResult]]:
    """Scored runs by (task, seed), then by arm."""
    pairs: dict[PairKey, dict[str, RunResult]] = defaultdict(dict)
    for r in scored(results):
        pairs[(r.task, r.seed)][r.arm] = r
    return dict(pairs)


def baseline_arm(results: list[RunResult]) -> str | None:
    arms = arm_order(results)
    if not arms:
        return None
    return BASELINE if BASELINE in arms else arms[0]


def pair_stats(results: list[RunResult]) -> list[PairStats]:
    base = baseline_arm(results)
    if base is None:
        return []
    grouped = pair(results)
    out = []
    for arm in arm_order(results):
        if arm == base:
            continue
        both = arm_only = base_only = neither = 0
        wall_deltas: list[float] = []
        for runs in grouped.values():
            if arm not in runs or base not in runs:
                continue
            a, b = runs[arm].oracle_passed, runs[base].oracle_passed
            both += a and b
            arm_only += a and not b
            base_only += b and not a
            neither += not a and not b
            wall_deltas.append(runs[arm].wall_s - runs[base].wall_s)
        out.append(
            PairStats(
                arm=arm,
                baseline=base,
                pairs=both + arm_only + base_only + neither,
                both=both,
                arm_only=arm_only,
                baseline_only=base_only,
                neither=neither,
                median_wall_delta_s=_median(wall_deltas),
            )
        )
    return out


def _fmt(value: float | None, spec: str = "") -> str:
    return "–" if value is None else format(value, spec)


def _claims_table(results: list[RunResult]) -> list[str]:
    """Claims per run by where they came from, and what the decomposer cost. Empty
    when no run recorded claims (the off arm, or an older results file)."""
    by_arm: dict[str, list[RunResult]] = defaultdict(list)
    for r in scored(results):
        if r.claims:
            by_arm[r.arm].append(r)
    if not by_arm:
        return []

    def count(r: RunResult, source: str) -> float:
        return float(sum(n for key, n in r.claims.items() if key.startswith(f"{source}/")))

    lines = [
        "",
        "## Claims per arm",
        "",
        "| Arm | Runs | Median template claims | Median request claims | Median critic claims"
        " | Median agent claims | Decomposer median (ms) | Decomposer cost ($) | Dropped"
        " | Fallbacks | Demoted by relevance | Critic issues | Critic objections | Diagnoses |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for arm in arm_order(results):
        runs = by_arm.get(arm)
        if not runs:
            continue
        decomposed = [r for r in runs if r.decomposer_ms is not None]
        costs = [r.decomposer_cost_usd for r in decomposed]
        cost = (
            round(sum(c for c in costs if c is not None), 4)
            if decomposed and None not in costs
            else None
        )
        lines.append(
            f"| {arm} | {len(runs)} | {_fmt(_median([count(r, 'policy') for r in runs]))}"
            f" | {_fmt(_median([count(r, 'request') for r in runs]))}"
            f" | {_fmt(_median([count(r, 'critic') for r in runs]))}"
            f" | {_fmt(_median([count(r, 'agent') for r in runs]))}"
            f" | {_fmt(_median([float(r.decomposer_ms or 0) for r in decomposed]))}"
            f" | {_fmt(cost)} | {sum(r.decomposer_dropped for r in runs)}"
            f" | {sum(r.decomposer_fallback is not None for r in runs)}"
            f" | {sum(r.relevance_demoted for r in runs)} | {sum(r.critic_issues for r in runs)}"
            f" | {sum(r.critic_objections for r in runs)} | {sum(r.diagnoses for r in runs)} |"
        )
    return lines


def _coverage_table(results: list[RunResult]) -> list[str]:
    """How often "every required claim supported" was wrong: a coverage miss is a
    run where it held and the hidden tests failed, so some requirement had no
    claim (or a claim was wrongly supported). Done precision is the share of those
    runs that really were done. A miss the critic flagged had critic claims,
    issues or objections, which scores its coverage judgment."""
    by_arm: dict[str, list[RunResult]] = defaultdict(list)
    for r in scored(results):
        if r.all_required_supported is not None:
            by_arm[r.arm].append(r)
    if not by_arm:
        return []
    lines = [
        "",
        "## Coverage",
        "",
        "| Arm | Runs with claims | All required supported | Coverage misses"
        " | Done precision | Misses the critic flagged |",
        "|---|---|---|---|---|---|",
    ]
    for arm in arm_order(results):
        runs = by_arm.get(arm)
        if not runs:
            continue
        done = [r for r in runs if r.all_required_supported]
        misses = [r for r in done if not r.oracle_passed]
        flagged = [
            r
            for r in misses
            if r.critic_issues
            or r.critic_objections
            or any(k.startswith("critic/") for k in r.claims)
        ]
        precision = f"{(len(done) - len(misses)) / len(done):.0%}" if done else "–"
        lines.append(
            f"| {arm} | {len(runs)} | {len(done)} | {len(misses)} | {precision} | {len(flagged)} |"
        )
    return lines


def render_markdown(results: list[RunResult], title: str = "ADR eval") -> str:
    lines = [f"# {title}", ""]
    tasks = sorted({r.task for r in results})
    seeds = sorted({r.seed for r in results})
    models = sorted({r.model or "default" for r in results})
    lines.append(
        f"{len(tasks)} task(s) × {len(seeds)} seed(s), arms {', '.join(arm_order(results))},"
        f" model {', '.join(models)}."
    )
    lines += [
        "",
        "## Success per arm",
        "",
        "| Arm | Runs | Passed | Success | Median wall (s) | Median ADR-added (ms)"
        " | Median adr calls | Blocks | Advises | Would-block | Model calls | Agent errors"
        " | Cost ($) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in arm_stats(results):
        lines.append(
            f"| {s.arm} | {s.runs} | {s.passed} | {s.success:.0%} | {_fmt(s.median_wall_s)}"
            f" | {_fmt(s.median_added_ms)} | {_fmt(s.median_adr_calls)} | {s.blocks}"
            f" | {s.advises} | {s.would_block} | {s.model_calls} | {s.agent_errors}"
            f" | {_fmt(s.cost_usd)} |"
        )
    paired = pair_stats(results)
    if paired:
        base = paired[0].baseline
        lines += [
            "",
            f"## Paired against {base}",
            "",
            f"| Arm | Pairs | Both pass | Arm only | {base} only | Neither"
            " | Success delta | Median wall delta (s) |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for p in paired:
            lines.append(
                f"| {p.arm} | {p.pairs} | {p.both} | {p.arm_only} | {p.baseline_only}"
                f" | {p.neither} | {p.delta * 100:+.0f} pp | {_fmt(p.median_wall_delta_s, '+')} |"
            )
    lines += _claims_table(results)
    lines += _coverage_table(results)
    arms = arm_order(results)
    lines += [
        "",
        "## Per run",
        "",
        "| Task | Seed | " + " | ".join(arms) + " |",
        "|---|---|" + "---|" * len(arms),
    ]
    grouped = pair(results)
    for task in tasks:
        for seed in seeds:
            runs = grouped.get((task, seed), {})
            if not runs:
                continue
            cells = []
            for arm in arms:
                r = runs.get(arm)
                if r is None:
                    cells.append("–")
                    continue
                mark = "pass" if r.oracle_passed else "fail"
                notes = []
                if r.blocks:
                    notes.append(f"{r.blocks} block")
                if r.advises:
                    notes.append(f"{r.advises} advise")
                if r.agent_timed_out:
                    notes.append("timeout")
                cells.append(f"{mark} ({', '.join(notes)})" if notes else mark)
            lines.append(f"| {task} | {seed} | " + " | ".join(cells) + " |")
    errors = [r for r in results if r.error is not None]
    if errors:
        lines += ["", "## Left out (harness errors)", ""]
        lines += [f"- {r.task} seed {r.seed} {r.arm}: {r.error}" for r in errors]
    lines += [
        "",
        "ADR-added latency is the time Claude Code waited on `adr` calls (hooks and"
        " daemon start), measured outside ADR. Render one run with"
        " `adr report <run_id> --project <run_dir>`.",
        "",
    ]
    return "\n".join(lines)
