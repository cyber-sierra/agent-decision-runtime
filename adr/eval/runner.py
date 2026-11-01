"""Run tasks under each arm and score them with the hidden oracle.

One run is one (task, seed, arm). For each run the runner:

1. copies the task's repo into a fresh workspace under /tmp (short, so the
   daemon's socket fits) and commits it, so the agent starts from a clean tree;
2. sets the arm's ADR level in the workspace's ``.adr/adr.yaml``;
3. runs the agent, timing it;
4. stops the workspace's ADR daemon and reads the run's decision record;
5. saves the agent's diff, then copies in the oracle and runs it;
6. keeps the transcript, diff, oracle output, timing log and ``.adr/`` under
   ``<out>.runs/<task>/<arm>-s<seed>/``, so ``adr report <run_id> --project
   <that dir>`` renders the run after the workspace is gone.

A seed is a repetition: Claude Code has no sampling seed, so seeds only add
independent samples. The arms of one (task, seed) run back to back, in an order
rotated per pair so no arm always goes first.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from adr import config as cfg
from adr.core import paths
from adr.eval import swebench
from adr.eval.agent import AgentAuthError, AgentRequest, AgentRunner, is_api_error
from adr.eval.arms import Arm, agent_env, configure_workspace, real_adr_bin, write_timing_wrapper
from adr.eval.oracle import OracleResult, run_oracle
from adr.eval.tasks import Task
from adr.record.store import RecordStore
from adr.verify.catalog import unsettled_model_only
from adr.verify.labelling import label_outcomes_from_oracle


class RunResult(BaseModel):
    task: str
    arm: str
    seed: int
    run_id: str
    model: str | None = None
    started_at: str
    # Outcome. A run with ``error`` set never reached a fair score (the harness
    # failed, not the agent) and is left out of the summary.
    oracle_passed: bool = False
    oracle_exit_code: int | None = None
    error: str | None = None
    # The agent.
    wall_s: float = 0.0
    agent_exit_code: int | None = None
    agent_timed_out: bool = False
    agent_is_error: bool = False
    agent_turns: int | None = None
    agent_duration_ms: int | None = None
    agent_cost_usd: float | None = None
    agent_result: str = ""
    # ADR, for the arms that load it. Added latency is what Claude Code waited on
    # adr for, measured by the timing wrapper; decision time is the daemon's own
    # share, from the record (event received to verdict recorded).
    adr_calls: int = 0
    adr_added_ms: float = 0.0
    adr_ms_by_call: dict[str, float] = Field(default_factory=dict)
    adr_decision_ms: float = 0.0
    adr_cost_usd: float | None = 0.0  # None: a model call's cost was unknown
    model_calls: int = 0  # T2 and T3 checks
    verdicts: dict[str, int] = Field(default_factory=dict)
    blocks: int = 0
    advises: int = 0
    would_block: int = 0  # blocks the level downgraded (advice or observe instead)
    blocks_by_checkpoint: dict[str, int] = Field(default_factory=dict)
    unchecked: int = 0
    policy_version: str | None = None  # version@hash, as the record pinned it
    # Claims at the end of the run, by "<source>/<kind>": policy templates, the
    # decomposer's request claims, the agent's own.
    claims: dict[str, int] = Field(default_factory=dict)
    decomposer_ms: int | None = None  # None: no decomposer ran
    decomposer_cost_usd: float | None = None
    decomposer_dropped: int = 0  # proposed checks and claims that failed validation
    decomposer_fallback: str | None = None  # why it added nothing, when it failed
    relevance_demoted: int = 0  # new claims T2 judged the request doesn't require
    critic_issues: int = 0  # coherence issues the critic named at task start
    critic_objections: int = 0  # objections it raised at completion
    # Every required claim ended supported (or waived): ADR would call the run done.
    # With the hidden tests failing, that is a coverage miss. None: no required claims.
    # Claims only an uncalibrated model can settle don't count: they only advise.
    all_required_supported: bool | None = None
    # Feedback that carried a model's cited reason why a claim fails (revision R9.2).
    diagnoses: int = 0
    run_dir: str = ""


@dataclass
class RecordMetrics:
    verdicts: dict[str, int]
    blocks: int
    advises: int
    would_block: int
    blocks_by_checkpoint: dict[str, int]
    decision_ms: float
    unchecked: int
    cost_usd: float | None
    model_calls: int = 0
    policy_version: str | None = None
    claims: dict[str, int] = field(default_factory=dict)
    decomposer_ms: int | None = None
    decomposer_cost_usd: float | None = None
    decomposer_dropped: int = 0
    decomposer_fallback: str | None = None
    relevance_demoted: int = 0
    critic_issues: int = 0
    critic_objections: int = 0
    all_required_supported: bool | None = None
    diagnoses: int = 0


@dataclass
class EvalSettings:
    out: Path  # results JSONL
    plugin_dir: Path
    model: str | None = None
    keep_workspaces: bool = False
    workspace_root: Path = Path("/tmp")
    oracle_timeout_s: float = 300
    tier_models: cfg.Config | None = None  # the decision model and judge the tier arms use
    policy: Path | None = None  # the ADR arms' policy file (default: the packaged one)

    @property
    def runs_dir(self) -> Path:
        return self.out.with_name(self.out.stem + ".runs")


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


def record_metrics(db: Path, run_id: str) -> RecordMetrics | None:
    """What the decision record says about one run, or None without a record."""
    if not db.exists():
        return None
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT v.decision, v.downgraded_from, v.recorded_at, e.received_at, e.checkpoint"
            " FROM verdicts v LEFT JOIN events e ON e.event_id = v.event_id"
            " WHERE v.run_id = ?",
            (run_id,),
        ).fetchall()
        unchecked = conn.execute(
            "SELECT COUNT(*) FROM unchecked WHERE run_id = ?", (run_id,)
        ).fetchone()[0]
        # What ADR spent on model calls, from the checks themselves.
        spend = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0), COUNT(CASE WHEN tier IN ('T2', 'T3') THEN 1 END),"
            " COALESCE(MAX(cost_unknown), 0) FROM checks WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        run = conn.execute("SELECT policy_version FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        # Each claim's latest row: its status, and whether it is still required.
        claim_rows = conn.execute(
            "SELECT c.claim_json FROM claims c JOIN (SELECT claim_id, MAX(seq) AS seq"
            " FROM claims WHERE run_id = ? GROUP BY claim_id) l"
            " ON c.claim_id = l.claim_id AND c.seq = l.seq",
            (run_id,),
        ).fetchall()
        decompose = conn.execute(
            "SELECT latency_ms, cost_usd, cost_unknown, result FROM checks"
            " WHERE run_id = ? AND tier = 'decompose'",
            (run_id,),
        ).fetchone()
        diagnoses = conn.execute(
            "SELECT COUNT(*) FROM verdicts WHERE run_id = ? AND feedback LIKE '%Why, per %'",
            (run_id,),
        ).fetchone()[0]
        demoted = conn.execute(
            "SELECT COUNT(*) FROM checks WHERE run_id = ? AND tier = 'relevance'"
            " AND result LIKE 'refuted%'",
            (run_id,),
        ).fetchone()[0]
        stages = Counter(
            json.loads(row["objection_json"]).get("stage")
            for row in conn.execute(
                "SELECT objection_json FROM objections WHERE run_id = ?", (run_id,)
            )
        )
    finally:
        conn.close()
    claims: Counter[str] = Counter()
    required: list[str] = []
    for row in claim_rows:
        claim = json.loads(row["claim_json"])
        claims[f"{claim['source']}/{claim['kind']}"] += 1
        if claim["required"] and not unsettled_model_only(claim):
            required.append(claim["status"])
    dropped = re.search(r"; dropped (\d+):", decompose["result"]) if decompose else None
    fallback = (
        decompose["result"] if decompose and decompose["result"].startswith("fallback") else None
    )
    decisions: Counter[str] = Counter()
    by_checkpoint: Counter[str] = Counter()
    decision_ms = 0.0
    would_block = 0
    for row in rows:
        decisions[row["decision"]] += 1
        if row["decision"] == "block":
            by_checkpoint[row["checkpoint"] or "?"] += 1
        if row["downgraded_from"] in ("block", "ask_human"):
            would_block += 1
        if row["received_at"]:
            delta = _ts(row["recorded_at"]) - _ts(row["received_at"])
            decision_ms += max(0.0, delta.total_seconds() * 1000)
    return RecordMetrics(
        verdicts=dict(decisions),
        blocks=decisions["block"],
        advises=decisions["advise"],
        would_block=would_block,
        blocks_by_checkpoint=dict(by_checkpoint),
        decision_ms=round(decision_ms, 1),
        unchecked=int(unchecked),
        cost_usd=None if spend[2] else float(spend[0]),
        model_calls=int(spend[1]),
        policy_version=run["policy_version"] if run else None,
        claims=dict(claims),
        decomposer_ms=decompose["latency_ms"] if decompose else None,
        decomposer_cost_usd=(
            None if decompose is None or decompose["cost_unknown"] else decompose["cost_usd"]
        ),
        decomposer_dropped=int(dropped.group(1)) if dropped else 0,
        decomposer_fallback=fallback,
        relevance_demoted=int(demoted),
        critic_issues=stages["review"],
        critic_objections=stages["challenge"],
        diagnoses=int(diagnoses),
        all_required_supported=(
            all(s in ("supported", "waived") for s in required) if required else None
        ),
    )


def parse_timing_log(path: Path) -> tuple[int, float, dict[str, float]]:
    """(calls, total ms, ms by call) from the timing wrapper's log. A hook call is
    keyed by its checkpoint, anything else by its subcommand."""
    if not path.exists():
        return 0, 0.0, {}
    calls = 0
    total = 0.0
    by_call: defaultdict[str, float] = defaultdict(float)
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) != 3:
            continue
        sub, arg, ms_text = parts
        try:
            ms = float(ms_text)
        except ValueError:
            continue
        calls += 1
        total += ms
        by_call[arg if sub == "hook" else sub] += ms
    return calls, round(total, 1), {k: round(v, 1) for k, v in sorted(by_call.items())}


def _git(workspace: Path, *args: str) -> str:
    proc = subprocess.run(
        [
            "git",
            "-c",
            "user.name=adr-eval",
            "-c",
            "user.email=adr-eval@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def prepare_workspace(task: Task, root: Path) -> Path:
    workspace = Path(tempfile.mkdtemp(prefix=f"adr-eval-{task.name[:12]}-", dir=root))
    shutil.copytree(task.repo, workspace, dirs_exist_ok=True)
    _git(workspace, "init", "-q")
    _git(workspace, "add", "-A")
    _git(workspace, "commit", "-q", "-m", f"task: {task.name}")
    return workspace


def _stop_daemon(workspace: Path) -> None:
    from adr.daemon import stop

    stop(workspace)


def run_one(
    task: Task,
    arm: Arm,
    seed: int,
    agent: AgentRunner,
    settings: EvalSettings,
    adr_bin: Path | None,
) -> RunResult:
    run_id = str(uuid.uuid4())
    run_dir = settings.runs_dir / task.name / f"{arm.name}-s{seed}"
    shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True)
    result = RunResult(
        task=task.name,
        arm=arm.name,
        seed=seed,
        run_id=run_id,
        model=settings.model,
        started_at=datetime.now(UTC).isoformat(),
        run_dir=str(run_dir),
    )
    if task.image:  # SWE-bench Pro: the repository comes from the task's image, below
        workspace = Path(tempfile.mkdtemp(prefix="adr-eval-sbp-", dir=settings.workspace_root))
    else:
        workspace = prepare_workspace(task, settings.workspace_root)
    # The agent sees this path, so it must not lead to the runs folder, where
    # earlier arms' oracle output and diffs are.
    log_dir = Path(tempfile.mkdtemp(prefix="adr-eval-log-"))
    try:
        extra_path = None
        if task.image:
            try:
                repo_dir = swebench.copy_repo(task.image, workspace)
                extra_path = swebench.start_env(task.image, repo_dir, workspace, log_dir / "bin")
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                result.error = f"task environment: {exc}"  # a harness failure: not scored
                return result
        configure_workspace(arm, workspace, settings.tier_models)
        timing_log = log_dir / "adr_calls.log"
        request = AgentRequest(
            workdir=workspace,
            prompt=task.prompt,
            session_id=run_id,
            plugin_dir=settings.plugin_dir if arm.uses_adr else None,
            env=agent_env(
                arm,
                adr_bin=adr_bin,
                timing_log=timing_log,
                extra_path=extra_path,
                policy=settings.policy,
            ),
            timeout_s=task.timeout_s,
            transcript_path=run_dir / "transcript.jsonl",
        )
        started = time.monotonic()
        try:
            outcome = agent.run(request)
        finally:
            result.wall_s = round(time.monotonic() - started, 2)
            if arm.uses_adr:
                _stop_daemon(workspace)
        result.agent_exit_code = outcome.exit_code
        result.agent_timed_out = outcome.timed_out
        result.agent_is_error = outcome.is_error
        result.agent_turns = outcome.num_turns
        result.agent_duration_ms = outcome.duration_ms
        result.agent_cost_usd = outcome.cost_usd
        result.agent_result = outcome.result_text[-2000:]
        if is_api_error(outcome):
            result.error = f"agent API error: {outcome.result_text[:200]}"

        if arm.uses_adr:
            calls, added, by_call = parse_timing_log(timing_log)
            result.adr_calls, result.adr_added_ms, result.adr_ms_by_call = calls, added, by_call
            if timing_log.exists():
                shutil.move(timing_log, run_dir / timing_log.name)
            metrics = record_metrics(paths.db_path(workspace), run_id)
            if metrics is not None:
                result.verdicts = metrics.verdicts
                result.blocks = metrics.blocks
                result.advises = metrics.advises
                result.would_block = metrics.would_block
                result.blocks_by_checkpoint = metrics.blocks_by_checkpoint
                result.adr_decision_ms = metrics.decision_ms
                result.unchecked = metrics.unchecked
                result.adr_cost_usd = metrics.cost_usd
                result.model_calls = metrics.model_calls
                result.policy_version = metrics.policy_version
                result.claims = metrics.claims
                result.decomposer_ms = metrics.decomposer_ms
                result.decomposer_cost_usd = metrics.decomposer_cost_usd
                result.decomposer_dropped = metrics.decomposer_dropped
                result.decomposer_fallback = metrics.decomposer_fallback
                result.relevance_demoted = metrics.relevance_demoted
                result.critic_issues = metrics.critic_issues
                result.critic_objections = metrics.critic_objections
                result.all_required_supported = metrics.all_required_supported
                result.diagnoses = metrics.diagnoses

        _git(workspace, "add", "-A")
        (run_dir / "agent.diff").write_text(_git(workspace, "diff", "--cached", "HEAD"))
        if result.error is None and task.image:
            patch = _git(workspace, "diff", "--cached", "--binary", "HEAD")
            # Stop the agent's container first: test runs it left in the background
            # would otherwise compete with the grader for the CPU, and timing-sensitive
            # hidden tests (hypothesis deadlines) fail under that load.
            swebench.stop_env(workspace)
            passed, output = swebench.grade(task.image, task.path, patch, swebench.GRADE_TIMEOUT_S)
            oracle = OracleResult(passed=passed, exit_code=0 if passed else 1, output=output)
        elif result.error is None:
            oracle = run_oracle(task, workspace, settings.oracle_timeout_s)
        if result.error is None:
            result.oracle_passed = oracle.passed
            result.oracle_exit_code = oracle.exit_code
            (run_dir / "oracle.txt").write_text(oracle.output)
            if arm.uses_adr and paths.db_path(workspace).exists():
                # Ground truth for calibration: the hidden tests label outcome claims.
                store = RecordStore(paths.db_path(workspace))
                try:
                    label_outcomes_from_oracle(store, run_id, oracle.passed)
                finally:
                    store.close()

        adr_dir = paths.adr_dir(workspace)
        if adr_dir.is_dir():
            shutil.copytree(
                adr_dir,
                run_dir / paths.ADR_DIRNAME,
                ignore=shutil.ignore_patterns("*.sock", "daemon.pid", "daemon.lock"),
            )
    finally:
        if task.image:  # again, for runs that never reached grading; removing twice is harmless
            swebench.stop_env(workspace)
        shutil.rmtree(log_dir, ignore_errors=True)
        if settings.keep_workspaces:
            (run_dir / "workspace.txt").write_text(f"{workspace}\n")
        else:
            shutil.rmtree(workspace, ignore_errors=True)
    return result


def run_suite(
    tasks: list[Task],
    arms: list[Arm],
    seeds: int,
    agent: AgentRunner,
    settings: EvalSettings,
    on_result: Callable[[RunResult], None] | None = None,
) -> list[RunResult]:
    """Every (task, seed, arm), written to ``settings.out`` as each run finishes.
    An AgentAuthError (or AgentLimitError) stops the suite: later runs would fail too."""
    # Outside the runs folder for the same reason as the timing log.
    bin_dir = Path(tempfile.mkdtemp(prefix="adr-eval-bin-"))
    try:
        return _run_all(tasks, arms, seeds, agent, settings, on_result, bin_dir)
    finally:
        shutil.rmtree(bin_dir, ignore_errors=True)


def _run_all(
    tasks: list[Task],
    arms: list[Arm],
    seeds: int,
    agent: AgentRunner,
    settings: EvalSettings,
    on_result: Callable[[RunResult], None] | None,
    bin_dir: Path,
) -> list[RunResult]:
    adr_bin = None
    if any(arm.uses_adr for arm in arms):
        adr_bin = write_timing_wrapper(bin_dir / "adr", real_adr_bin())
    settings.out.parent.mkdir(parents=True, exist_ok=True)
    settings.out.write_text("")
    results: list[RunResult] = []
    for t_index, task in enumerate(tasks):
        for seed in range(1, seeds + 1):
            shift = (t_index + seed - 1) % len(arms)
            for arm in arms[shift:] + arms[:shift]:
                try:
                    result = run_one(task, arm, seed, agent, settings, adr_bin)
                except AgentAuthError:
                    raise
                except Exception as exc:  # noqa: BLE001 - one broken run must not end the suite
                    result = RunResult(
                        task=task.name,
                        arm=arm.name,
                        seed=seed,
                        run_id="",
                        model=settings.model,
                        started_at=datetime.now(UTC).isoformat(),
                        error=f"{type(exc).__name__}: {exc}",
                    )
                results.append(result)
                with settings.out.open("a") as f:
                    f.write(result.model_dump_json() + "\n")
                if on_result is not None:
                    on_result(result)
    return results


def load_results(path: Path) -> list[RunResult]:
    return [
        RunResult.model_validate_json(line)
        for line in path.read_text().splitlines()
        if line.strip()
    ]
