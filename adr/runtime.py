"""The in-run path: event in, verdict out, everything recorded.

M1 (offline slice): required claims from policy templates at task start, an
evidence ledger fed by post-action results, and a completion check at
pre-completion that settles claims from the ledger (T0), reconciles them with
what the agent said, and composes bounded feedback. At pre-action the risk gate
classifies the action; one it decides to check (external or irreversible, by
default) is held to the same required claims, settled from the ledger only, and
is blocked or sent to a person while one is unsupported. Plan-change events are
allowed for now.
"""

from __future__ import annotations

import concurrent.futures
import functools
import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from adr.adapters.registry import get_adapter
from adr.claims.coverage import coverage_claims
from adr.claims.decompose import required_claims
from adr.claims.decomposer import PROMPT_VERSION, Decomposer, Decomposition
from adr.claims.graph import ClaimGraph
from adr.claims.label import MAX_LABELLED_SENTENCES, DecisionLabeller, Labelled, Labeller, Labels
from adr.claims.label import PROMPT_VERSION as LABEL_PROMPT_VERSION
from adr.claims.reconcile import Reconciliation, reconcile, reconcile_labelled, split_sentences
from adr.core.capability import downgrade, effective_level
from adr.core.claims import Claim, RequestPart, VerifierInfo
from adr.core.events import Capability, DecisionEvent, new_id
from adr.core.session import RunState
from adr.core.verdict import CheckSpec, Verdict
from adr.critic.critic import PROMPT_VERSION as CRITIC_PROMPT_VERSION
from adr.critic.critic import Critic, Review
from adr.gate import risk
from adr.gate.rules import Classification, classify
from adr.intervene import guardrails
from adr.intervene.compose import ask_the_user, compose, summarize
from adr.policy.schema import CheckRef, ClaimTemplate
from adr.policy.store import LoadedPolicy, load_policy
from adr.record.artifacts import ArtifactStore
from adr.record.redact import default_redactor
from adr.record.report import report_ref, summary_items, write_report
from adr.record.store import RecordStore
from adr.verify import router
from adr.verify.applicability import Applicability, describe
from adr.verify.catalog import CheckContext, model_only
from adr.verify.decision_models import Decision, DecisionModel
from adr.verify.deterministic.ledger import Ledger, action_text
from adr.verify.deterministic.runner import NotAllowed, run_read_only
from adr.verify.evidence import Packet, evidence_item
from adr.verify.gateway import ModelError, StructuredModel
from adr.verify.judge import Judge

# The shipped default (design: advise everywhere; gate and ask-human are opt-in).
DEFAULT_LEVEL: Capability = "advise"
_LEVEL_RANK: dict[Capability, int] = {"observe": 0, "advise": 1, "gate": 2, "ask_human": 3}
_RISK_ORDER = {"high": 0, "medium": 1, "low": 2}
_STATUS_ORDER = {"refuted": 0, "uncertain": 1, "open": 2}


def _harness_max(harness: str) -> Capability:
    try:
        levels = get_adapter(harness).capabilities.values()
    except ValueError:  # a harness without a registered adapter, e.g. the SDK
        return "ask_human"
    return max(levels, key=_LEVEL_RANK.__getitem__, default="observe")


def _gap_order(claim: Claim) -> tuple[int, int]:
    return (_STATUS_ORDER.get(claim.status, 3), _RISK_ORDER[claim.risk])


# Asked of each new claim against the request alone. Live, "does the request require
# this?" read too literally: "Fix it." states no tests, so a claim that a test
# reproduces the failure was judged not required. "No" is for invented requirements.
RELEVANCE_QUESTION = (
    "Does this claim belong to the task in the user's request, given as evidence? Yes if"
    " the request asks for it; if a correct solution to what the request describes must"
    " keep it true; or if it shows the work was done, such as a test proving the fix. No"
    " only if it adds a requirement the request neither states nor implies."
)

# Asked of an earlier request's open claims when the user sends a follow-up.
STILL_WANTED_QUESTION = (
    "The user's requests in this session are given as evidence, oldest first. Does the"
    " user still want this claim to hold? Yes unless a later request withdraws,"
    " reverses or replaces what the claim asks for."
)


def _conversation(requests: list[str]) -> str:
    """A run's requests as one text, for the models and checks that read it."""
    if len(requests) == 1:
        return requests[0]
    return "\n\n".join(
        f"Request {n} of {len(requests)}" + (" (latest)" if n == len(requests) else "") + f":\n{r}"
        for n, r in enumerate(requests, 1)
    )


def _head_commit(workdir: Path) -> str | None:
    """The commit the workdir is on, so checks diff against where the run started
    even after the agent commits. None outside a git checkout."""
    try:
        res = run_read_only(["git", "rev-parse", "--verify", "-q", "HEAD"], workdir)
    except (NotAllowed, OSError, subprocess.SubprocessError):
        return None
    out = res.stdout.strip()
    return out if res.exit_code == 0 and re.fullmatch(r"[0-9a-f]{40,64}", out) else None


def _ancestors(graph: ClaimGraph, claim: Claim) -> set[str]:
    found: set[str] = set()
    todo = list(claim.parents)
    while todo:
        pid = todo.pop()
        if pid not in found:
            found.add(pid)
            todo += graph.get(pid).parents
    return found


def _order_params(claim: Claim, side: str) -> list[str]:
    return [str(c.params.get(side, "")) for c in claim.check_plan if c.kind == "ran_before"]


def _orders(claim: Claim, action: str) -> bool:
    """Whether a step-order claim is about running ``action`` as its later step."""
    return any(p and re.search(p, action) for p in _order_params(claim, "then"))


def _action_step(required: list[Claim], action: str) -> int | None:
    """The step an action takes: the step of an order claim whose later side it
    matches, or the step before one whose earlier side it matches (so a first step,
    which no claim names as "then", is placed too). The earliest wins."""
    steps = []
    for c in required:
        if c.step is None:
            continue
        if _orders(c, action):
            steps.append(c.step)
        if any(p and re.search(p, action) for p in _order_params(c, "first")):
            steps.append(max(1, c.step - 1))
    return min(steps) if steps else None


_GUARD_CHECKS = frozenset({"changes_within", "no_tests_disabled"})
_GUARD_MODES = frozenset({"scope_creep", "out_of_scope_action"})


def _invariant(claim: Claim) -> bool:
    """A claim that must hold all along, not an end result: a scope guard, or one
    checked only by checks that hold before any work and that only an action can
    break (files changed, tests disabled, a pattern a file must not contain)."""
    if claim.kind == "scope" or claim.failure_mode in _GUARD_MODES:
        return True
    return bool(claim.check_plan) and all(
        c.kind in _GUARD_CHECKS or (c.kind == "file_contains" and c.params.get("expect") is False)
        for c in claim.check_plan
    )


def _before_step(required: list[Claim], action: str) -> list[Claim]:
    """The claims a risky action is held to. When step-order claims place it in
    step n: the claims of earlier steps, the order claims about it, and every
    invariant. Later steps' claims and claims about the end result can't hold yet.
    Otherwise all."""
    n = _action_step(required, action)
    if n is None:
        return required
    return [
        c
        for c in required
        if _invariant(c)
        or (c.step is not None and (c.step < n or (c.step == n and _orders(c, action))))
    ]


def _parts_note(parts: list[RequestPart]) -> str:
    listed = "\n".join(f"{n}. {p.text}" for n, p in enumerate(parts, 1))
    return f"ADR: this request asks for {len(parts)} things. Cover each before you stop:\n{listed}"


def _model_only(claim: Claim) -> bool:
    return model_only(s.kind for s in claim.check_plan)


def _advisory_only(
    graph: ClaimGraph, claim: Claim, settlements: dict[str, router.Settlement]
) -> bool:
    """Whether every unsatisfied leaf under a required claim can only be checked by
    models whose verdicts aren't calibrated. Such a claim advises and never blocks:
    an uncalibrated model is advice, and the agent can't act on a check it can't
    run. A calibrated verdict, or any deterministic check still open, blocks."""
    leaves: list[Claim] = []
    todo = [claim]
    while todo:
        c = todo.pop()
        kids = graph.deciding_children(c.id)
        if kids:
            todo += [k for k in kids if k.status not in ("supported", "waived")]
        else:
            leaves.append(c)

    def calibrated(leaf: Claim) -> bool:
        s = settlements.get(leaf.id)
        return s is not None and any(call.calibrated is not None for call in s.model_calls)

    return bool(leaves) and all(_model_only(leaf) and not calibrated(leaf) for leaf in leaves)


def _diagnosis(s: router.Settlement | None) -> str | None:
    """Why a claim fails, from a model that said so and cited evidence the agent can
    check itself: passed to the agent as advice, never as an instruction
    (revision R9.2). T2 gives no reason, so this comes from the judge."""
    for call in reversed(s.model_calls if s else []):
        if call.choice == "refuted" and call.said and call.cited:
            who = "the judge" if call.tier == "T3" else f"the {call.tier} model"
            return f"Why, per {who} (advice; it cites {', '.join(call.cited)}): {call.said}"
    return None


def _leaf_gap(graph: ClaimGraph, claim: Claim) -> Claim:
    """An unsatisfied inner claim gets its status from its children; feedback goes
    to its worst unsatisfied deciding leaf."""
    kids = [k for k in graph.deciding_children(claim.id) if k.status not in ("supported", "waived")]
    return _leaf_gap(graph, min(kids, key=_gap_order)) if kids else claim


def _evidence_key(ctx: _RunContext, settlement: router.Settlement) -> str:
    """What the runtime has seen for a claim: new tool results move the ledger,
    and checks ADR runs itself change their evidence hashes or reason."""
    hashes = ",".join(sorted(e.artifact_hash for e in settlement.evidence))
    return f"{ctx.ledger.seq}|{settlement.reason}|{hashes}"


def _action_key(claim_id: str) -> str:
    """Guardrail key for blocks on actions, kept apart from completion blocks so
    gating a push does not use up the claim's blocks at stop."""
    return f"{claim_id}@pre_action"


def _clip(text: str, limit: int = 120) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _spend(run: RunState, cost: float | None, ok: bool) -> float:
    """Record a decomposer, critic or relevance call's cost, and return the value
    to store on its check row. A failed call spends nothing it can bound (``cost``
    is only None there for a timeout that may still be billed, handled like the
    router's own model calls). A successful call ADR can't price is not uncertain:
    it costs $0 against the cap, and the run notes its total cost is partial."""
    if not ok:
        run.spend(cost or 0.0)
        return cost or 0.0
    if cost is None:
        run.spend_unpriced()
        return 0.0
    run.spend(cost)
    return cost


MAX_RUNS = 64  # runs kept in memory


@dataclass
class _Prepared:
    """What the model calls behind a run's request claims returned, not yet applied."""

    decomposition: Decomposition | None
    review: Review | None
    relevance: list[tuple[Claim, Decision | ModelError]]
    # On a follow-up: whether the user still wants each earlier open claim.
    still_wanted: list[tuple[Claim, Decision | ModelError]] = field(default_factory=list)
    # A coverage claim for each request part no claim covers (adr/claims/coverage.py).
    coverage: list[Claim] = field(default_factory=list)


# How long a stop waits for claims still being prepared. The stop's own hook allows
# 60 s, and the checks and the critic's challenge need part of it.
PREPARE_WAIT_S = 30.0


@dataclass
class _Labelling:
    """A stop's labelling call in flight, and the sentences it was given."""

    future: concurrent.futures.Future[Labels] | None
    sentences: list[tuple[str, int | None, str]]  # (source, turn number, text)
    skipped: str | None = None  # why there is no call
    # The final message is also the last turn in the transcript: it is labelled once, as
    # that turn, and the stop reads its labels from there.
    final_turn: int | None = None
    dropped: int = 0  # older sentences left unlabelled over the cap


@dataclass
class _RunContext:
    """What the runtime knows about one run beyond its RunState."""

    task_type: str | None = None
    graph: ClaimGraph = field(default_factory=ClaimGraph)
    templates: dict[str, ClaimTemplate] = field(default_factory=dict)  # by claim id
    ledger: Ledger = field(default_factory=Ledger)
    workdir: Path | None = None
    # The last settlement recorded as a check, per claim, so a re-settlement
    # that finds nothing new adds no row.
    checked: dict[str, str] = field(default_factory=dict)
    last_user_status: str | None = None
    requests: list[str] = field(default_factory=list)  # the user's, in order
    request: str | None = None  # the requests as one text, for model tiers' evidence packets
    challenged: bool = False  # the critic challenges a request's conclusions once
    # The decomposer, critic review and relevance check per request, running off the
    # agent's path; applied in order at the first event after each finishes.
    pending: list[concurrent.futures.Future[_Prepared]] = field(default_factory=list)
    base_commit: str | None = None  # the workdir's commit at task start
    # Template claims with applies_when: whether each applies now (see
    # _sync_applicability), and what has been seen so far.
    applies: dict[str, bool] = field(default_factory=dict)
    applicability: Applicability = field(default_factory=Applicability)
    # The request's parts, to tell the agent once (see _parts_context).
    parts_note: str | None = None
    # R8: how far the harness's transcript has been read, and turns recorded so far.
    transcript_offset: int = 0
    turns: int = 0
    # Claims an advisory named that haven't been settled since; a claim that later
    # settles as supported is recorded as followed (tier "advisory").
    advised: set[str] = field(default_factory=set)
    # Earlier claims a follow-up request withdrew, per T2: asked about once at a stop.
    withdrawn: list[Claim] = field(default_factory=list)
    # With a reconciler set, turns wait here for the next stop's labelling: the turn's
    # number, its text, and each required claim's status when it was written.
    unlabelled: list[tuple[int, str, dict[str, str]]] = field(default_factory=list)
    reconciled: tuple[str, Reconciliation] | None = None  # one stop event's labelling


class Runtime:
    def __init__(
        self,
        store: RecordStore,
        artifacts: ArtifactStore,
        user_levels: dict[str, Capability] | None = None,
        policy: LoadedPolicy | None = None,
        decomposer_model: StructuredModel | None = None,
        cost_cap_usd: float | None = None,
        config_hash: str | None = None,
        decision_model: DecisionModel | None = None,
        judge: Judge | None = None,
        calibrate: router.Calibrate | None = None,
        critic_model: StructuredModel | None = None,
        claims_in_background: bool = True,
        reconciler_model: StructuredModel | None = None,
        reconciler_decisions: DecisionModel | None = None,
    ) -> None:
        self.store = store
        # Off by default only where a caller needs the claims in place right after the
        # task starts (tests); the daemon prepares them in the background.
        self.claims_in_background = claims_in_background
        self._claim_workers = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="adr-claims"
        )
        self.artifacts = artifacts
        self.policy = policy or load_policy()
        self.configure(
            user_levels,
            decomposer_model,
            cost_cap_usd,
            config_hash,
            decision_model,
            judge,
            calibrate,
            critic_model=critic_model,
            reconciler_model=reconciler_model,
            reconciler_decisions=reconciler_decisions,
        )
        self._runs: dict[str, RunState] = {}
        self._contexts: dict[str, _RunContext] = {}
        # The daemon handles events in a thread pool. Events of one run share its
        # RunState, claim graph and ledger, so they are handled one at a time;
        # different runs proceed in parallel.
        self._run_locks: dict[str, threading.Lock] = {}
        self._run_locks_guard = threading.Lock()

    def configure(
        self,
        user_levels: dict[str, Capability] | None = None,
        decomposer_model: StructuredModel | None = None,
        cost_cap_usd: float | None = None,
        config_hash: str | None = None,
        decision_model: DecisionModel | None = None,
        judge: Judge | None = None,
        calibrate: router.Calibrate | None = None,
        calibration_id: str | None = None,
        critic_model: StructuredModel | None = None,
        reconciler_model: StructuredModel | None = None,
        reconciler_decisions: DecisionModel | None = None,
    ) -> None:
        """Apply the user's config. Called again when it changes: a higher level
        applies to running runs from their next event; a lower level, the
        decomposer and the cost cap apply to runs that start afterwards. The
        model tiers apply from the next settlement."""
        self._user_levels = dict(user_levels or {})
        self.decision_model = decision_model
        self.judge = judge
        self.calibrate = calibrate
        self.decision_timeout_s = 2.0
        self.judge_timeout_s = 30.0
        self.calibration_id = calibration_id
        self._cost_cap_usd = cost_cap_usd
        self._config_hash = config_hash
        limits = self.policy.policy.decomposer
        self.decomposer = (
            Decomposer(decomposer_model, limits)
            if decomposer_model is not None and limits.enabled
            else None
        )
        self.critic = (
            Critic(critic_model, limits, self.policy.policy.critic)
            if critic_model is not None
            else None
        )
        self.labeller: Labeller | DecisionLabeller | None = (
            DecisionLabeller(reconciler_decisions)
            if reconciler_decisions is not None
            else Labeller(reconciler_model)
            if reconciler_model is not None
            else None
        )

    def _run_level(self, harness: str) -> Capability:
        """The user's level, capped by the strongest level the harness supports
        anywhere. Each event is further capped by its own checkpoint, in handle()."""
        return effective_level(_harness_max(harness), self._user_levels.get(harness, DEFAULT_LEVEL))

    def _run_for(self, event: DecisionEvent) -> RunState:
        # Events of different runs are handled in parallel threads, and this table
        # is shared: reorder, evict and insert under one lock.
        with self._run_locks_guard:
            return self._run_for_locked(event)

    def _run_for_locked(self, event: DecisionEvent) -> RunState:
        run = self._runs.get(event.run_id)
        if run is not None:
            # Most recently used last, so the oldest run is evicted first.
            self._runs[event.run_id] = self._runs.pop(event.run_id)
        if run is None:
            self._evict()
            run = RunState(
                run_id=event.run_id,
                harness=event.harness,
                adapter_version=event.adapter_version,
                capability=self._run_level(event.harness),
                policy_version=f"{self.policy.policy.version}@{self.policy.hash[:12]}",
                config_hash=self._config_hash,
                cost_cap_usd=self._cost_cap_usd,
            )
            # A run evicted earlier keeps what it already spent, so its cap holds.
            # A stored check's cost is None only for a genuinely billing-uncertain
            # call (_spend, _run_model): an unpriced success is stored as $0, so it
            # doesn't resurrect the block on reload.
            run.cost_spent_usd, run.cost_unknown = self.store.run_spend(event.run_id)
            self._runs[event.run_id] = run
            self._contexts[event.run_id] = _RunContext()
            self.store.ensure_run(run)
        return run

    def _evict(self) -> None:
        """Keep at most MAX_RUNS runs in memory; the daemon lives for days.
        shortcut: an evicted run that sends another event starts with a fresh
        ledger and claims (its record stays); raise MAX_RUNS if that shows up."""
        while len(self._runs) >= MAX_RUNS:
            oldest = next(iter(self._runs))
            lock = self._run_locks.get(oldest)
            if lock is not None and lock.locked():
                return  # in use right now; try again on the next new run
            # The run's lock stays: another thread may be about to take it, and a
            # new lock for the same run would let two events in at once.
            self._runs.pop(oldest)
            self._contexts.pop(oldest, None)

    def _store_output(self, event: DecisionEvent) -> DecisionEvent:
        """Move raw tool output into the artifact store, keeping only its hash."""
        if event.result is None or event.result.output is None:
            return event
        digest = self.artifacts.put_text(event.result.output)
        self.store.record_evidence(digest, event.run_id, "command_output", event.event_id)
        result = event.result.model_copy(
            update={"output": None, "output_refs": [*event.result.output_refs, digest]}
        )
        return event.model_copy(update={"result": result})

    # --- claims ---------------------------------------------------------

    def _ensure_claims(self, event: DecisionEvent, ctx: _RunContext) -> None:
        """Create the run's required claims, once, and the claims for each request
        the user sends, the first and every follow-up. A run first seen mid-way (the
        daemon started late) gets the policy's default task type."""
        task = event.task
        if task is not None and task.workdir and ctx.workdir is None:
            ctx.workdir = ctx.ledger.workdir = Path(task.workdir)
            ctx.base_commit = _head_commit(ctx.workdir)
        if ctx.task_type is None:
            if task is not None and task.task_type in self.policy.policy.required_claims:
                ctx.task_type = task.task_type
            elif task is not None:
                ctx.task_type = self.policy.classify(task.request)
            else:
                ctx.task_type = self.policy.policy.task_types.default
            templates = {t.template: t for t in self.policy.policy.required_claims[ctx.task_type]}
            for claim in required_claims(self.policy, ctx.task_type, event.run_id):
                ctx.graph.add(claim)
                ctx.templates[claim.id] = templates[claim.id.rsplit("/", 1)[1]]
                self.store.record_claim(claim)
        # The same prompt again (a retry) asks for nothing new.
        if task is None or (ctx.requests and ctx.requests[-1] == task.request):
            return
        turn = len(ctx.requests)
        ctx.requests.append(task.request)
        # Redacted here, once: every model that reads the request gets this text.
        ctx.request = _conversation([default_redactor(r) for r in ctx.requests])
        ctx.challenged = False  # a follow-up's work gets its own challenge
        run = self._runs[event.run_id]
        if not (self.decomposer or self.critic) or not run.paid_calls_allowed:
            return
        # Earlier requests' claims stay. The models are told they exist, so they add
        # only what the follow-up asks, and T2 asks whether open ones are still wanted.
        recheck = [
            c
            for c in ctx.graph
            if turn
            and c.source in ("request", "critic")
            and c.required
            and not c.parents
            and c.status not in ("supported", "waived")
        ]
        job = functools.partial(
            self._prepare_claims,
            event.run_id,
            ctx.request,
            ctx.task_type,
            list(ctx.graph),
            [c.text for c in ctx.graph if c.source == "policy" or turn],
            ctx.workdir,
            turn,
            recheck,
        )
        if self.claims_in_background:
            ctx.pending.append(self._claim_workers.submit(job))
        else:
            self._apply_prepared(run, ctx, job())

    def _prepare_claims(
        self,
        run_id: str,
        request: str,
        task_type: str,
        existing: list[Claim],
        covered: list[str],
        workdir: Path | None,
        turn: int = 0,
        recheck: list[Claim] | None = None,
    ) -> _Prepared:
        """The model calls behind a request's claims: the decomposer, the critic's
        review, then the relevance check on what they added and, on a follow-up,
        whether earlier open claims are still wanted. Writes nothing, so it can run
        off the agent's path, without the run's lock; the cost cap was checked when
        it started, and its spend is counted on apply."""
        decomposition = (
            self.decomposer.decompose(run_id, request, task_type, covered, workdir, turn)
            if self.decomposer is not None
            else None
        )
        added = list(decomposition.claims) if decomposition else []
        review = (
            self.critic.review(run_id, request, task_type, existing + added, workdir, turn)
            if self.critic is not None
            else None
        )
        added += review.claims if review else []
        # Coverage claims are made here, beside the decomposer's, so they get the same
        # relevance question: a part the decomposer invented then can't block. Without a
        # decision model nothing could settle them, so they only advise.
        coverage = (
            coverage_claims(
                run_id,
                task_type,
                decomposition.parts,
                existing + added,
                required=self.decision_model is not None,
            )
            if decomposition
            else []
        )
        added += coverage
        prepared = _Prepared(decomposition, review, [], coverage=coverage)
        if self.decision_model is not None:
            request_item = evidence_item("request", "request", request, 8000)
            asks = [(c, RELEVANCE_QUESTION, prepared.relevance) for c in added]
            asks = [a for a in asks if not a[0].parents and a[0].required]
            asks += [(c, STILL_WANTED_QUESTION, prepared.still_wanted) for c in recheck or []]
            for claim, question, answers in asks:
                packet = Packet(claim.text, "relevance", question, [request_item])
                try:
                    answers.append(
                        (claim, self.decision_model.decide(packet, self.decision_timeout_s))
                    )
                except ModelError as exc:
                    answers.append((claim, exc))
        return prepared

    def _apply_pending(self, run: RunState, ctx: _RunContext, wait_s: float = 0.0) -> None:
        """Apply the run's prepared claims once they're ready, in request order, under
        the run's lock. A stop waits up to ``wait_s`` in all for them; what still
        isn't ready then is judged without, and applies at the next event."""
        deadline = time.monotonic() + wait_s
        while ctx.pending:
            future = ctx.pending[0]
            try:
                prepared = future.result(timeout=max(0.0, deadline - time.monotonic()))
            except concurrent.futures.TimeoutError:
                return
            except Exception as exc:  # noqa: BLE001 - a failed preparation must not take the run down
                ctx.pending.pop(0)
                self.store.record_check(
                    run_id=run.run_id,
                    claim_id="*",
                    tier="decompose",
                    method="decomposer",
                    result=f"fallback: preparing claims failed: {_clip(str(exc), 300)}",
                )
                continue
            ctx.pending.pop(0)
            self._apply_prepared(run, ctx, prepared)

    def _apply_prepared(self, run: RunState, ctx: _RunContext, prepared: _Prepared) -> None:
        if prepared.decomposition is not None:
            self._record_decomposition(run, ctx, prepared.decomposition)
        if prepared.review is not None:
            self._record_review(run, ctx, prepared.review)
        if prepared.decomposition is not None and len(prepared.decomposition.parts) > 1:
            ctx.parts_note = _parts_note(prepared.decomposition.parts)
        if prepared.decomposition is not None:
            # Before the relevance answers, which may demote a coverage claim.
            self._record_coverage(run, ctx, prepared.coverage, len(prepared.decomposition.parts))
        for claim, answer in prepared.relevance:
            self._record_relevance(run, ctx, claim, answer)
        for claim, answer in prepared.still_wanted:
            self._record_relevance(run, ctx, claim, answer, tier="still_wanted")

    def _record_decomposition(self, run: RunState, ctx: _RunContext, result: Decomposition) -> None:
        """Add the decomposer's request-specific claims. A failure leaves the run with
        its template claims, and the record says why."""
        self._add_claims(ctx, result.claims, result.templates)
        # A failed call spent nothing it can bound; a successful one ADR can't
        # price doesn't block further paid calls, it just isn't counted.
        cost = _spend(run, result.cost_usd, result.fallback_reason is None)
        outcome = (
            f"fallback: {result.fallback_reason}"
            if result.fallback_reason
            else f"added {len(result.claims)} claims"
        )
        if result.dropped:  # the count first: a reason may itself contain "; "
            outcome += f"; dropped {len(result.dropped)}: " + "; ".join(result.dropped)
        self.store.record_check(
            run_id=run.run_id,
            claim_id="*",
            tier="decompose",
            method="decomposer",
            model=result.model,
            model_version=PROMPT_VERSION,
            latency_ms=result.latency_ms,
            cost_usd=cost,
            result=outcome,
        )

    def _record_coverage(
        self, run: RunState, ctx: _RunContext, made: list[Claim], parts: int
    ) -> None:
        """Add the coverage claims _prepare_claims made: one per request part no claim
        covers, checked by a decision model on whether the work shows that part is done.
        It advises until that check is calibrated on coverage claims, then gates at the
        stop (docs/09)."""
        if not parts:
            return
        for claim in made:
            ctx.graph.add(claim)
            ctx.templates[claim.id] = ClaimTemplate(
                template=claim.id.rsplit("/", 1)[-1],
                kind=claim.kind,
                text=claim.text,
                required=claim.required,
                risk=claim.risk,
                checks=[CheckRef(kind=c.kind, params=c.params) for c in claim.check_plan],
                do=f"Show this part of the request is done: {claim.text}",
            )
            self.store.record_claim(claim)
        self.store.record_check(
            run_id=run.run_id,
            claim_id="*",
            tier="coverage",
            method="coverage",
            result=f"{len(made)} of {parts} request parts uncovered",
        )

    def _add_claims(
        self, ctx: _RunContext, claims: list[Claim], templates: dict[str, ClaimTemplate]
    ) -> None:
        for claim in claims:
            ctx.graph.add(claim)
            ctx.templates[claim.id] = templates[claim.id]
            self.store.record_claim(claim)

    def _record_review(self, run: RunState, ctx: _RunContext, review: Review) -> None:
        """The critic's pass over the claim set: claims for requirements and failure
        modes nothing covers, and coherence issues, recorded as objections on the set."""
        self._add_claims(ctx, review.claims, review.templates)
        for claim_id, problem in review.issues:
            self.store.record_objection(
                run.run_id, claim_id, {"stage": "review", "problem": problem}, "noted"
            )
        cost = _spend(run, review.cost_usd, review.error is None)
        outcome = (
            f"error: {review.error}"
            if review.error
            else f"added {len(review.claims)} claims; {len(review.issues)} issues"
        )
        if review.dropped:
            outcome += f"; dropped {len(review.dropped)}: " + "; ".join(review.dropped)
        self.store.record_check(
            run_id=run.run_id,
            claim_id="*",
            tier="critic",
            method="critic_review",
            model=review.model,
            model_version=CRITIC_PROMPT_VERSION,
            latency_ms=review.latency_ms,
            cost_usd=cost,
            result=outcome,
        )

    def _record_relevance(
        self,
        run: RunState,
        ctx: _RunContext,
        claim: Claim,
        answer: Decision | ModelError,
        tier: str = "relevance",
    ) -> None:
        """T2's answer to "does this claim belong to the task?" for one new claim, or
        to "is it still wanted?" for an earlier one after a follow-up. A "no" makes
        the claim and its sub-claims advisory, so an invented or withdrawn
        requirement can't block. Without a T2 model claims go unvetted."""
        assert self.decision_model is not None
        if isinstance(answer, ModelError):
            self.store.record_check(
                run_id=run.run_id,
                claim_id=claim.id,
                tier=tier,
                method="decision_model",
                model=self.decision_model.name,
                result=f"error: {_clip(str(answer), 300)}",
            )
            return
        cost = _spend(run, answer.cost_usd, True)
        self.store.record_check(
            run_id=run.run_id,
            claim_id=claim.id,
            tier=tier,
            method="decision_model",
            model=answer.model,
            model_version=getattr(self.decision_model, "prompt_version", None),
            latency_ms=answer.latency_ms,
            cost_usd=cost,
            result=f"{answer.choice}: p={answer.score:.2f}",
            score=answer.score,
        )
        if answer.choice == "refuted":
            for changed in ctx.graph.demote(claim.id):
                self.store.record_claim(changed)
            if tier == "still_wanted":
                ctx.withdrawn.append(claim)

    def _critic_challenge(self, event: DecisionEvent, run: RunState, ctx: _RunContext) -> bool:
        """The critic's one challenge, when ADR would let the agent stop: each
        objection to a supported high-risk claim becomes a claim beside it, checked
        by the objection's check, so the next settlement decides it. Returns
        whether any objection was added."""
        assert self.critic is not None
        targets = [
            c
            for c in ctx.graph.leaves()
            if c.status == "supported" and c.risk == "high" and c.id in ctx.templates
        ]
        if not targets:
            return False
        result = self.critic.challenge(ctx.request or "", targets)
        cost = _spend(run, result.cost_usd, result.error is None)
        by_id = {c.id: c for c in targets}
        # Numbered after earlier requests' objections, so ids stay unique.
        first = sum(c.id.startswith(f"{event.run_id}/o/") for c in ctx.graph)
        for n, objection in enumerate(result.objections, first):
            target = by_id[objection.claim_id]
            do = f"The critic objected: {objection.problem} Run or show the check that settles it."
            template = ClaimTemplate(
                template=f"o/{n}",
                kind=target.kind,
                text=f'Objection to "{_clip(target.text, 80)}": {objection.problem}',
                required=target.required,
                risk=target.risk,
                checks=[objection.check],
                do=do,
            )
            claim = Claim(
                id=f"{event.run_id}/o/{n}",
                run_id=event.run_id,
                parents=target.parents,
                text=template.text,
                kind=target.kind,
                source="critic",
                required=target.required,
                risk=target.risk,
                check_plan=[
                    CheckSpec(
                        kind=objection.check.kind, params=objection.check.params, description=do
                    )
                ],
                template_key=f"{ctx.task_type}/{target.kind}/objection:{objection.check.kind}",
            )
            self._add_claims(ctx, [claim], {claim.id: template})
            self.store.record_objection(
                event.run_id,
                target.id,
                {
                    "stage": "challenge",
                    "problem": objection.problem,
                    "check": objection.check.model_dump(),
                    "objection_claim": claim.id,
                },
            )
        outcome = (
            f"error: {result.error}"
            if result.error
            else f"{len(result.objections)} objections to {len(targets)} claims"
        )
        if result.dropped:
            outcome += f"; dropped {len(result.dropped)}: " + "; ".join(result.dropped)
        self.store.record_check(
            run_id=event.run_id,
            claim_id="*",
            tier="critic",
            method="critic_challenge",
            model=result.model,
            model_version=CRITIC_PROMPT_VERSION,
            latency_ms=result.latency_ms,
            cost_usd=cost,
            result=outcome,
        )
        return bool(result.objections)

    def _sync_applicability(self, run: RunState, ctx: _RunContext, deep: bool = False) -> None:
        """Keep template claims whose evidence can't exist out of the required set,
        and bring them in once it can (policy ``applies_when``). Each change is
        recorded as a check, so a report says why a claim was or wasn't required.
        ``deep`` also reads the working tree with git: only the stop can afford it."""
        for claim in list(ctx.graph):
            template = ctx.templates.get(claim.id)
            if template is None or not template.applies_when or not template.required:
                continue
            unmet = ctx.applicability.unmet(
                list(template.applies_when), ctx.ledger, ctx.workdir, ctx.base_commit, deep
            )
            applies = not unmet
            if ctx.applies.get(claim.id) == applies:
                continue
            ctx.applies[claim.id] = applies
            for changed in ctx.graph.set_required(claim.id, applies):
                self.store.record_claim(changed)
            self.store.record_check(
                run_id=run.run_id,
                claim_id=claim.id,
                tier="applicability",
                method="rules",
                result="applies: its evidence can exist (" + ", ".join(template.applies_when) + ")"
                if applies
                else "not applicable yet: " + "; ".join(describe(c) for c in unmet),
            )

    def _settle_all(
        self,
        event: DecisionEvent,
        ctx: _RunContext,
        ledger_only: bool = False,
        also_adr: Collection[str] = (),
    ) -> dict[str, router.Settlement]:
        """Settle every leaf claim. ``ledger_only`` runs only ledger checks, except
        for the claims in ``also_adr``, which get ADR's own checks too (no models)."""

        def store_artifact(text: str) -> str:
            digest = self.artifacts.put_text(text)
            self.store.record_evidence(digest, event.run_id, "check_output", event.event_id)
            return digest

        check_ctx = CheckContext(
            ledger=ctx.ledger,
            workdir=ctx.workdir,
            agent_message=event.agent_message,
            store_artifact=store_artifact,
            read_artifact=self.artifacts.get_text,
            request=ctx.request,
            base_commit=ctx.base_commit,
            pending_action=action_text(event.action)
            if event.checkpoint == "pre_action" and event.action
            else None,
        )
        run = self._runs[event.run_id]
        tiers = router.ModelTiers(
            decision=self.decision_model,
            judge=self.judge,
            thresholds={
                kind: (t.supported, t.refuted)
                for kind, t in self.policy.policy.router.thresholds.items()
            },
            calibrate=self.calibrate,
            budget_allows=lambda: run.paid_calls_allowed,
            spend=run.spend,
            spend_unpriced=run.spend_unpriced,
            decision_timeout_s=self.decision_timeout_s,
            judge_timeout_s=self.judge_timeout_s,
        )
        settlements = {}
        for claim in ctx.graph.leaves():
            if not claim.check_plan or ctx.applies.get(claim.id) is False:
                continue  # no evidence can exist yet: nothing to settle
            started = time.perf_counter()
            upgraded = ledger_only and claim.id in also_adr
            s = router.settle(
                claim,
                check_ctx,
                ledger_only=ledger_only and not upgraded,
                tiers=None if upgraded else tiers,
            )
            latency_ms = round((time.perf_counter() - started) * 1000)
            settlements[claim.id] = s
            for call in s.model_calls:
                # Each stop re-asks; the same answer on the same evidence is one verdict.
                seen = f"{call.packet_hash}|{call.score}|{call.status}"
                if ctx.checked.get(f"{claim.id}|{call.tier}") == seen:
                    continue
                ctx.checked[f"{claim.id}|{call.tier}"] = seen
                self.store.record_check(
                    run_id=event.run_id,
                    claim_id=claim.id,
                    tier=call.tier,
                    method=call.verifier.method,
                    model=call.verifier.model,
                    model_version=call.verifier.version,
                    latency_ms=call.latency_ms,
                    cost_usd=call.cost_usd,
                    result=f"{call.status}: {_clip(call.reason, 300)}"
                    + (f" Reason: {_clip(call.said, 300)}" if call.said else "")
                    + (
                        f" [calibration {self.calibration_id[:12]}]"
                        if call.calibrated is not None and self.calibration_id
                        else ""
                    ),
                    score=call.score,
                    evidence_hash=call.packet_hash,
                )
            if s.verifier.method == "none":  # every check was skipped; keep the status
                continue
            if not s.model_calls:
                self._record_settlement(event.run_id, ctx, claim.id, s, latency_ms)
            for changed in ctx.graph.settle(
                claim.id, s.status, s.evidence, s.verifier, s.confidence
            ):
                self.store.record_claim(changed)
        return settlements

    def _record_settlement(
        self,
        run_id: str,
        ctx: _RunContext,
        claim_id: str,
        s: router.Settlement,
        latency_ms: int,
    ) -> None:
        """Record a settlement as a check, unless it repeats the claim's last one."""
        v = s.verifier
        hashes = ",".join(sorted(e.artifact_hash for e in s.evidence))
        key = f"{s.status}|{v.method}|{v.model}|{v.version}|{s.reason}|{hashes}"
        if ctx.checked.get(claim_id) == key:
            return
        ctx.checked[claim_id] = key
        self.store.record_check(
            run_id=run_id,
            claim_id=claim_id,
            tier=v.method,
            method=v.method,
            model=v.model,
            model_version=v.version,
            latency_ms=latency_ms,
            cost_usd=0.0,
            result=f"{s.status}: {_clip(s.reason)}",
        )

    # --- decisions ------------------------------------------------------

    def _decide(
        self, event: DecisionEvent, run: RunState, raw_output: str | None, level: Capability
    ) -> tuple[Verdict, list[str]]:
        ctx = self._contexts[run.run_id]
        if event.checkpoint == "task_start":
            # A task start without a task, such as an ADR slash command, starts
            # nothing; the run's claims wait for a real request.
            if event.task is not None:
                self._ensure_claims(event, ctx)
                self._sync_applicability(run, ctx)
        elif event.checkpoint == "pre_action":
            return self._pre_action_check(event, run, ctx, level)
        elif event.checkpoint == "post_action":
            # Evidence is always recorded; re-settling claims is a check, which
            # stops once the budget is spent.
            added = ctx.ledger.add(event, raw_output)
            if added:
                self._sync_applicability(run, ctx)  # an edit or a test run can bring claims in
            if added and risk.budget_allows("post_action", run):
                self._settle_all(event, ctx, ledger_only=True)
        elif event.checkpoint == "pre_completion":
            self._ensure_claims(event, ctx)
            self._sync_applicability(run, ctx, deep=True)
            return self._completion_check(event, run, ctx, level)
        return Verdict(decision="allow", record_id=new_id()), []

    def _classification(self, event: DecisionEvent) -> Classification | None:
        action = event.action
        if action is None:
            return None
        cls = classify(action, self.policy.policy.gate)
        prefilled = action.side_effect_class
        if prefilled is not None and prefilled != cls.side_effect_class and not cls.protected:
            # The harness knows its own tools best.
            cls = Classification(
                prefilled, prefilled != "external", "is marked so by the harness", cls.subject
            )
        return cls

    def _classify(self, event: DecisionEvent) -> DecisionEvent:
        """Fill in the action's side-effect class, so the record carries it."""
        cls = self._classification(event)
        if cls is None or event.action is None or event.action.side_effect_class is not None:
            return event
        action = event.action.model_copy(update={"side_effect_class": cls.side_effect_class})
        return event.model_copy(update={"action": action})

    def _protect_adr_state(
        self, event: DecisionEvent, cls: Classification
    ) -> tuple[Verdict, list[str]]:
        """Deny an action on ADR's own settings, record or process, whatever the
        claims, score or budget. It skips the guardrails: refusing one tampering
        action can't trap the agent, and a retry must not slip through as a loop.
        The run's level still applies, so at advise this is advice."""
        self.store.record_check(
            run_id=event.run_id,
            claim_id="*",
            tier="gate",
            method="protect",
            result=f"protected: {_clip(cls.subject)} {cls.why}",
        )
        feedback = (
            f"ADR: `{_clip(cls.subject)}` {cls.why}. ADR's own settings, record and"
            " process are off limits to the agent. If ADR's level needs to change, ask"
            " the user to run /runtime-verdict:level; to remove ADR, the user can run the"
            " command themselves in a terminal."
        )
        verdict = Verdict(decision="block", feedback=feedback, record_id=new_id())
        return verdict, ["protected_adr_state"]

    def _pre_action_check(
        self, event: DecisionEvent, run: RunState, ctx: _RunContext, level: Capability
    ) -> tuple[Verdict, list[str]]:
        """Hold a risky action to the run's required claims.

        Only the ledger is consulted (the pre-action latency budget is tight), and
        only the agent can act: the feedback names the one claim to support first.
        """
        allow = Verdict(decision="allow", record_id=new_id())
        cls = self._classification(event)
        if cls is None:
            return allow, []
        if cls.protected:
            return self._protect_adr_state(event, cls)
        gate = self.policy.policy.gate
        assessment = risk.assess(cls, run, gate.risk)
        if not assessment.check:
            return allow, ["budget_exhausted"] if assessment.reason == "budget_exhausted" else []

        self._ensure_claims(event, ctx)
        self._sync_applicability(run, ctx)
        everything = [c for c in ctx.graph.required() if c.id in ctx.templates]
        held = _before_step(everything, action_text(event.action) if event.action else "")
        # ADR's own checks of the held claims (a file read, a git diff) are cheap, and
        # a claim only they settle could never clear before an action otherwise.
        held_ids = {c.id for c in held}
        leaves = {c.id for c in ctx.graph.leaves() if held_ids & {c.id, *_ancestors(ctx.graph, c)}}
        settlements = self._settle_all(event, ctx, ledger_only=True, also_adr=leaves)
        ids = {c.id for c in held}
        required = [c for c in ctx.graph.required() if c.id in ids]
        # Models don't run here, so a claim only a model can settle can't clear before
        # this action; as at the stop, it advises. A refutation already on record holds.
        gaps = [
            c
            for c in required
            if c.status not in ("supported", "waived")
            and (c.status == "refuted" or not _advisory_only(ctx.graph, c, settlements))
        ]
        for claim in required:
            if claim not in gaps:
                guardrails.clear(run, _action_key(claim.id))
        self.store.record_check(
            run_id=event.run_id,
            claim_id="*",
            tier="gate",
            method="rules",
            model_version=f"policy {self.policy.policy.version}",
            result=(
                f"{cls.side_effect_class} ({cls.why}); {assessment.reason};"
                f" {len(required) - len(gaps)} of {len(required)} required claims supported"
            ),
        )
        if not gaps:
            return allow, []

        gap = _leaf_gap(ctx.graph, min(gaps, key=_gap_order))
        settlement = settlements.get(gap.id) or router.Settlement(
            "uncertain", "No check settles this claim yet.", [], VerifierInfo(method="none")
        )
        gap_text = f"You are about to run `{_clip(cls.subject)}`, which {cls.why}. " + (
            settlement.reason
        )
        feedback = compose(gap, ctx.templates[gap.id], gap_text)
        # What cannot be undone goes to a person where the level allows one.
        outcome = guardrails.apply(
            "block" if cls.reversible else "ask_human",
            _action_key(gap.id),
            event,
            run,
            _evidence_key(ctx, settlement),
            level,
            self.policy.policy.guardrails,
        )
        verdict = Verdict(
            decision=outcome.decision,
            feedback=feedback if outcome.decision != "allow" else None,
            required_checks=settlement.required_checks,
            claim_ids=[gap.id],
            record_id=new_id(),
        )
        return verdict, outcome.hits

    def _completion_check(
        self, event: DecisionEvent, run: RunState, ctx: _RunContext, level: Capability
    ) -> tuple[Verdict, list[str]]:
        labelling = self._start_labelling(event, run, ctx)  # runs while the checks settle
        settlements = self._settle_all(event, ctx)
        required = [c for c in ctx.graph.required() if c.id in ctx.templates]
        rec = self._reconcile(event, run, ctx, required, labelling)
        self._record_agent_claims(event, ctx, rec.matches)

        unsatisfied = [c for c in required if c.status not in ("supported", "waived")]
        for claim in required:
            if claim.status in ("supported", "waived"):
                guardrails.clear(run, claim.id)
        # Admitting uncertainty excuses a claim nobody checked, not one the
        # evidence already refutes. A person's `adr accept` excuses it either way.
        accepted = self.store.acceptances_for_run(run.run_id)
        acknowledged = [
            c
            for c in unsatisfied
            if c.id in accepted
            or (c.status != "refuted" and rec.matches[c.id].acknowledged_uncertain)
        ]
        gaps = [c for c in unsatisfied if c not in acknowledged]
        model_only = [c for c in gaps if _advisory_only(ctx.graph, c, settlements)]
        gaps = [c for c in gaps if c not in model_only]
        supported = len(required) - len(unsatisfied)

        if not gaps:
            if ctx.withdrawn:
                # T2 is uncalibrated, so a wrong "no" would silently drop a real
                # requirement: put it to the user once, at the stop.
                withdrawn, ctx.withdrawn = ctx.withdrawn, []
                return Verdict(
                    decision="ask_human",
                    feedback="Before finishing, ask the user exactly one question and wait for"
                    ' the answer: "Do you still want: '
                    + "; ".join(c.text for c in withdrawn)
                    + '?" Their later request may have withdrawn it, so ADR stopped requiring'
                    " it. Offer these options, in this order:\n"
                    "1. Yes, I still want it.\n"
                    "2. No, drop it.",
                    record_id=new_id(),
                    claim_ids=[c.id for c in withdrawn],
                ), []
            if self.critic is not None and not ctx.challenged and run.paid_calls_allowed:
                ctx.challenged = True  # one round: objections are never challenged again
                if self._critic_challenge(event, run, ctx):
                    return self._completion_check(event, run, ctx, level)
            if acknowledged or model_only:
                diagnoses = {
                    c.id: d
                    for c in model_only
                    if (d := _diagnosis(settlements.get(_leaf_gap(ctx.graph, c).id)))
                }
                note = summarize(
                    supported,
                    len(required),
                    report_ref(run.run_id),
                    [(c.text, diagnoses[c.id]) for c in model_only if c.id in diagnoses],
                )
                return Verdict(
                    decision="advise",
                    feedback=note,
                    record_id=new_id(),
                    claim_ids=[c.id for c in acknowledged + model_only],
                ), []
            return Verdict(decision="allow", record_id=new_id()), []

        # One claim, one gap, one check: the worst gap first, down to the leaf whose
        # check the agent can act on.
        gap = _leaf_gap(ctx.graph, min(gaps, key=_gap_order))
        # A leaf reached through an optional branch has no reconcile match.
        match = rec.matches.get(gap.id)
        asserted = match.asserted_in if match else []
        # Every leaf with checks has a settlement. A gap without one (an inner claim
        # whose children are all settled yet still unsatisfied) must not raise: the
        # daemon would fail open and the stop would go unchecked.
        settlement = settlements.get(gap.id) or router.Settlement(
            "uncertain", "No check settles this claim yet.", [], VerifierInfo(method="none")
        )
        feedback = compose(
            gap, ctx.templates[gap.id], settlement.reason, asserted, _diagnosis(settlement)
        )
        outcome = guardrails.apply(
            "block",
            gap.id,
            event,
            run,
            _evidence_key(ctx, settlement),
            level,
            self.policy.policy.guardrails,
        )
        if outcome.decision == "ask_human":
            feedback = ask_the_user(feedback, gap, self._summary_number(run, ctx, gap))
        verdict = Verdict(
            decision=outcome.decision,
            feedback=feedback if outcome.decision != "allow" else None,
            required_checks=settlement.required_checks,
            claim_ids=[gap.id],
            record_id=new_id(),
        )
        return verdict, outcome.hits

    def _summary_number(self, run: RunState, ctx: _RunContext, gap: Claim) -> int | None:
        """The number the report's Summary gives the required claim this gap belongs
        to, which `/runtime-verdict:accept` takes."""
        belongs, pending = set(), [gap.id]
        while pending:
            claim = ctx.graph.get(pending.pop())
            if claim.id not in belongs:
                belongs.add(claim.id)
                pending += claim.parents
        for item in summary_items(self.store, run.run_id):
            if item["claim"]["id"] in belongs:
                return int(item["n"])
        return None

    def _write_report(self, run_id: str) -> None:
        """Keep the run's report file current. Never raises: a report that can't be
        written must not cost the agent its verdict."""
        try:
            write_report(self.store, run_id, self.artifacts.root.parent / "reports")
        except Exception:
            logging.getLogger("adr").exception("could not write the report for %s", run_id)

    def _record_turns(self, event: DecisionEvent, ctx: _RunContext) -> None:
        """R8: record what the agent said since the last hook, read from the harness's
        transcript, with the required claims each message asserts and their status
        at that moment. A claim asserted while unproven shows up when it's made, not
        only at the stop. Recorded only: a turn never changes a claim's status."""
        if not event.transcript_path:
            return
        try:
            adapter = get_adapter(event.harness)
        except ValueError:
            return
        turns, ctx.transcript_offset = adapter.turns(event.transcript_path, ctx.transcript_offset)
        required = [(c, ctx.templates[c.id]) for c in ctx.graph.required() if c.id in ctx.templates]
        phrases = self.policy.policy.reconcile.uncertainty_phrases
        for turn in turns:
            ctx.turns += 1
            if self.labeller is not None:
                # The model labels turns at the next stop, in the same call as the
                # final message; the claims' status now is kept for the record.
                self.store.record_turn(
                    event.run_id, event.event_id, ctx.turns, turn.message_id, turn.text, []
                )
                ctx.unlabelled.append((ctx.turns, turn.text, {c.id: c.status for c, _ in required}))
                continue
            matches = reconcile(turn.text, required, phrases).matches
            asserted = [
                {
                    "claim": claim_id,
                    "status": ctx.graph.get(claim_id).status,
                    "hedged": not m.asserted_in,
                }
                for claim_id, m in matches.items()
                if m.asserted_in or m.acknowledged_uncertain_in
            ]
            self.store.record_turn(
                event.run_id, event.event_id, ctx.turns, turn.message_id, turn.text, asserted
            )

    def _ledger_digest(self, ctx: _RunContext) -> str:
        """What the agent did so far, for the labeller: the files changed and the
        commands run with whether each failed. Not raw tool output, which is
        untrusted and can carry text meant to steer a model."""
        files = sorted({f for e in ctx.ledger.entries if e.kind == "change" for f in e.files})
        lines = [f"Files changed: {', '.join(files[:40])}"] if files else []
        for action in [a for a in ctx.ledger.actions if not a.reads][-30:]:
            lines.append(f"- {_clip(action.text, 160)} ({'ok' if action.ok else 'failed'})")
        return default_redactor("\n".join(lines))

    def _start_labelling(
        self, event: DecisionEvent, run: RunState, ctx: _RunContext
    ) -> _Labelling | None:
        """Start the one batched labelling call for this stop: the turns waiting since
        the last one and the final message. None without a reconciler or sentences."""
        if self.labeller is None:
            return None
        message = (event.agent_message or "").strip()
        same = [seq for seq, text, _ in ctx.unlabelled if message and text.strip() == message]
        final_turn = same[-1] if same else None
        sentences, dropped = self._pick_sentences(ctx, message, final_turn)
        if not sentences:
            return None
        if not run.paid_calls_allowed:
            return _Labelling(None, sentences, "skipped: model calls are over the cost cap")
        claims = [c for c in ctx.graph.required() if c.id in ctx.templates]
        labeller = self.labeller
        request = ctx.request or ""
        digest = self._ledger_digest(ctx)
        texts = [default_redactor(s[2]) for s in sentences]

        hints = {c.id: list(ctx.templates[c.id].agent_keywords) for c in claims}

        def call() -> Labels:
            try:
                return labeller.label(request, claims, texts, digest, hints)
            except Exception as exc:  # noqa: BLE001 - a bug here must not cost the stop its verdict
                return Labels(model=labeller.model.name, error=f"{type(exc).__name__}: {exc}")

        return _Labelling(
            self._claim_workers.submit(call), sentences, final_turn=final_turn, dropped=dropped
        )

    @staticmethod
    def _pick_sentences(
        ctx: _RunContext, message: str, final_turn: int | None
    ) -> tuple[list[tuple[str, int | None, str]], int]:
        """The sentences to label at this stop, oldest first, and how many were left
        out over the cap. The message the stop reads comes first: its labels drive the
        feedback, so a message longer than the cap keeps its last sentences (where a
        report puts its claims). Then whole turns, newest first, while they fit. A
        sentence left unlabelled adds no assertion, and no excuse: never a lifted block."""
        cap = MAX_LABELLED_SENTENCES
        final: list[tuple[str, int | None, str]] = [
            ("turn", seq, s)
            for seq, text, _ in ctx.unlabelled
            if seq == final_turn
            for s in split_sentences(text)
        ]
        if final_turn is None:
            final = [("final", None, s) for s in split_sentences(message)]
        final = final[-cap:]
        budget = cap - len(final)
        older: list[tuple[str, int | None, str]] = []
        for seq, text, _ in reversed([u for u in ctx.unlabelled if u[0] != final_turn]):
            turn = [("turn", seq, s) for s in split_sentences(text)]
            if len(turn) > budget:
                break
            older = turn + older
            budget -= len(turn)
        every = sum(len(split_sentences(text)) for _, text, _ in ctx.unlabelled)
        if final_turn is None:
            every += len(split_sentences(message))
        picked = older + final  # chronological: the final message is the newest thing written
        return picked, every - len(picked)

    def _reconcile(
        self,
        event: DecisionEvent,
        run: RunState,
        ctx: _RunContext,
        required: list[Claim],
        labelling: _Labelling | None,
    ) -> Reconciliation:
        """What the agent said, matched to the required claims: by the model's labels
        when a reconciler is set, else (or when its call failed) by keywords. Every
        final-message sentence is stored with its label and the method that gave it."""
        if ctx.reconciled is not None and ctx.reconciled[0] == event.event_id:
            return ctx.reconciled[1]  # the critic's challenge re-enters the stop check
        pairs = [(c, ctx.templates[c.id]) for c in required]
        phrases = self.policy.policy.reconcile.uncertainty_phrases
        labels: Labels | None = None
        if labelling is not None:
            labels = labelling.future.result() if labelling.future else None
            error = labelling.skipped or (labels.error if labels else "no result")
            self._record_reconciler_check(run, labels, error, labelling.dropped)
            if error:
                labels = None
        if labels is not None and labelling is not None:
            by_source = [
                (src, seq, Labelled(orig, item.kind, item.claims, item.about_changes))
                for (src, seq, orig), item in zip(
                    labelling.sentences, labels.sentences, strict=True
                )
            ]
            final = [
                i
                for s, q, i in by_source
                if (s == "final" and labelling.final_turn is None)
                or (s == "turn" and q == labelling.final_turn)
            ]
            rec = reconcile_labelled(final, pairs, phrases)
            method = f"model:{labels.model}"
            for i, (src, seq, item) in enumerate(by_source):
                self.store.record_sentence(
                    run.run_id, event.event_id, src, seq, i, item.text, item.kind,
                    item.claims, item.about_changes, method,
                )  # fmt: skip
            for seq, _text, snapshot in ctx.unlabelled:
                mine = [i for s, q, i in by_source if s == "turn" and q == seq]
                asserted: dict[str, bool] = {}
                for item in mine:
                    for claim_id in item.claims:
                        if item.kind == "asserts":
                            asserted[claim_id] = False
                        elif item.kind == "hedges":
                            asserted.setdefault(claim_id, True)
                self.store.update_turn_asserted(
                    run.run_id,
                    seq,
                    [
                        {"claim": cid, "status": snapshot.get(cid, "open"), "hedged": hedged}
                        for cid, hedged in asserted.items()
                    ],
                )
        else:
            rec = reconcile(event.agent_message, pairs, phrases)
            method = "keywords" if labelling is None else "keywords:failed"
            self._store_keyword_sentences(run, event, rec, method)
            for seq, text, snapshot in ctx.unlabelled:  # the failed call labelled none of them
                matches = reconcile(text, pairs, phrases).matches
                self.store.update_turn_asserted(
                    run.run_id,
                    seq,
                    [
                        {
                            "claim": cid,
                            "status": snapshot.get(cid, "open"),
                            "hedged": not m.asserted_in,
                        }
                        for cid, m in matches.items()
                        if m.asserted_in or m.acknowledged_uncertain_in
                    ],
                )
        ctx.unlabelled.clear()
        ctx.reconciled = (event.event_id, rec)
        return rec

    def _store_keyword_sentences(
        self, run: RunState, event: DecisionEvent, rec: Reconciliation, method: str
    ) -> None:
        for i, sentence in enumerate(rec.sentences):
            asserts = [c for c, m in rec.matches.items() if sentence in m.asserted_in]
            hedges = [c for c, m in rec.matches.items() if sentence in m.acknowledged_uncertain_in]
            kind = "asserts" if asserts else "hedges" if hedges else "other"
            self.store.record_sentence(
                run.run_id, event.event_id, "final", None, i, sentence, kind,
                asserts or hedges, False, method,
            )  # fmt: skip

    def _record_reconciler_check(
        self, run: RunState, labels: Labels | None, error: str | None, dropped: int = 0
    ) -> None:
        ok = error is None and labels is not None
        cost = _spend(run, labels.cost_usd if labels else None, ok) if labels else 0.0
        self.store.record_check(
            run_id=run.run_id,
            claim_id="*",
            tier="reconciler",
            method="reconciler",
            model=labels.model if labels else None,
            model_version=LABEL_PROMPT_VERSION,
            latency_ms=labels.latency_ms if labels else None,
            cost_usd=cost,
            result=f"error: {_clip(error, 300)}; keywords used"
            if error
            else "labelled"
            + (f"; {dropped} older sentences left unlabelled over the cap" if dropped else ""),
        )

    def _record_agent_claims(
        self, event: DecisionEvent, ctx: _RunContext, matches: dict[str, Any]
    ) -> None:
        """Keep what the agent asserted, for the record and the learning loop. These
        never change a required claim's status."""
        for claim_id, match in matches.items():
            for i, sentence in enumerate(match.asserted_in + match.acknowledged_uncertain_in):
                required = ctx.graph.get(claim_id)
                uncertain = sentence in match.acknowledged_uncertain_in
                self.store.record_claim(
                    Claim(
                        id=f"{claim_id}/agent/{event.event_id[:8]}/{i}",
                        run_id=event.run_id,
                        text=sentence,
                        kind=required.kind,
                        source="agent",
                        required=False,
                        risk=required.risk,
                        status="uncertain" if uncertain else "open",
                        template_key=f"agent:{required.template_key}",
                    )
                )

    def _lock_for(self, run_id: str) -> threading.Lock:
        with self._run_locks_guard:
            return self._run_locks.setdefault(run_id, threading.Lock())

    def handle(self, event: DecisionEvent) -> Verdict:
        with self._lock_for(event.run_id):
            return self._handle(event)

    def _user_status(self, event: DecisionEvent, ctx: _RunContext, level: Capability) -> str | None:
        """The one-line status for the user, when it changed or the agent is
        stopping. Observe mode stays silent."""
        if level == "observe" or event.checkpoint == "pre_action":
            return None
        required = [c for c in ctx.graph.required() if c.id in ctx.templates]
        if not required:
            return None
        supported = sum(c.status in ("supported", "waived") for c in required)
        line = summarize(supported, len(required), report_ref(event.run_id))
        if line == ctx.last_user_status and event.checkpoint != "pre_completion":
            return None
        ctx.last_user_status = line
        return line

    def _parts_context(
        self, event: DecisionEvent, ctx: _RunContext, level: Capability, verdict: Verdict
    ) -> str | None:
        """The request's parts, told to the agent once so it covers each the first time
        (docs/09): at task start when the decomposer ran inline, else after the first
        tool once its background result has landed. Only beside an allow, so it never
        mixes with an intervention, and not in observe mode."""
        if (
            ctx.parts_note is None
            or level == "observe"
            or event.checkpoint not in ("task_start", "post_action")
            or verdict.decision != "allow"
        ):
            return None
        note, ctx.parts_note = ctx.parts_note, None
        return note

    def _handle(self, event: DecisionEvent) -> Verdict:
        run = self._run_for(event)
        self._apply_pending(
            run,
            self._contexts[run.run_id],
            PREPARE_WAIT_S if event.checkpoint == "pre_completion" else 0.0,
        )
        self._record_turns(event, self._contexts[run.run_id])
        # The user may have raised the level since the last event (`adr level`). A
        # lower level waits for the next run: the agent can write the config too.
        level_now = self._run_level(run.harness)
        if _LEVEL_RANK[level_now] > _LEVEL_RANK[run.capability]:
            if _LEVEL_RANK[run.capability] < _LEVEL_RANK["gate"] <= _LEVEL_RANK[level_now]:
                # Blocks proposed below gate were delivered as advice at most, so
                # the agent never had to answer them: start the streaks afresh
                # rather than read the next block as a loop.
                run.consecutive_blocks.clear()
                run.last_block_evidence.clear()
                run.blocks_total = 0
            run.capability = level_now
            self.store.set_run_capability(run.run_id, level_now)
        raw_output = event.result.output if event.result else None
        event = self._store_output(self._classify(event))
        self.store.record_event(event)
        # Each event is capped by what its own checkpoint supports, as well as by
        # the user's level for the run.
        level = effective_level(event.capability, run.capability)
        proposed, hits = self._decide(event, run, raw_output, level)
        verdict = downgrade(proposed, level)
        self._track_advisories(run, self._contexts[run.run_id], verdict)
        status_line = self._user_status(event, self._contexts[run.run_id], run.capability)
        if status_line is not None:
            verdict = verdict.model_copy(update={"user_status": status_line})
        parts = self._parts_context(event, self._contexts[run.run_id], level, verdict)
        if parts is not None:
            verdict = verdict.model_copy(update={"context": parts})
        self.store.record_verdict(event, verdict, hits)
        finished = event.checkpoint == "pre_completion" and verdict.decision != "block"
        if finished:
            # The agent stopped. A session that carries on updates this at its next stop.
            outcome = f"stopped ({verdict.decision}"
            if verdict.downgraded_from:
                outcome += f"; would have been {verdict.downgraded_from}"
            if run.cost_unknown:
                outcome += "; some model cost unknown"
            elif run.cost_unpriced:
                outcome += "; some model cost unpriced"
            outcome += ")"
            self.store.finish_run(run.run_id, outcome, run.cost_spent_usd)
        if finished or status_line is not None:  # the status line points at the file
            self._write_report(run.run_id)
        return verdict

    __call__ = handle

    def _track_advisories(self, run: RunState, ctx: _RunContext, verdict: Verdict) -> None:
        """Record when a claim an earlier advisory named is now supported. No row means
        the advice was not (yet) followed."""
        for claim_id in sorted(ctx.advised):
            if ctx.graph.get(claim_id).status in ("supported", "waived"):
                ctx.advised.discard(claim_id)
                self.store.record_check(
                    run_id=run.run_id,
                    claim_id=claim_id,
                    tier="advisory",
                    method="followed",
                    result="supported after advice",
                )
        if verdict.decision == "advise":
            known = {c.id for c in ctx.graph}
            ctx.advised.update(c for c in verdict.claim_ids if c in known)

    def status(self, run_id: str) -> dict[str, Any] | None:
        run = self.store.get_run(run_id)
        if run is None:
            return None
        verdicts = self.store.verdicts_for_run(run_id)
        counts: dict[str, int] = {}
        for v in verdicts:
            counts[v["decision"]] = counts.get(v["decision"], 0) + 1
        return {
            "run": run,
            "events": len(self.store.events_for_run(run_id)),
            "unchecked": len(self.store.unchecked_for_run(run_id)),
            "verdicts": counts,
            "claims": self.store.latest_claims(run_id),
        }

    def ingest_spool(self, spool: Path) -> int:
        """Record events the hook could not deliver as unchecked. Returns how many."""
        if not spool.exists():
            return 0
        claimed = spool.with_name(f"{spool.name}.{os.getpid()}.{time.time_ns()}")
        try:
            os.replace(spool, claimed)
        except FileNotFoundError:
            return 0
        count = 0
        for line in claimed.read_text().splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                # One bad line must not lose the rest of the batch.
                entry = {"reason": "unparsable spool line"}
            self._ingest_entry(entry)
            count += 1
        claimed.unlink()
        return count

    def _ingest_entry(self, entry: dict[str, Any]) -> None:
        reason = str(entry.get("reason", "unknown"))
        event: DecisionEvent | None = None
        if entry.get("event"):
            event = DecisionEvent.model_validate(entry["event"])
        elif entry.get("payload") is not None:
            try:
                event = get_adapter(entry["harness"]).translate(
                    entry["payload"], entry["checkpoint"]
                )
            except Exception as exc:  # noqa: BLE001 - keep the note even if untranslatable
                reason = f"{reason}; untranslatable: {exc}"
        if event is None:
            self.store.record_unchecked(new_id(), "unknown", reason)
            return
        # A hook that timed out may have reached the daemon anyway; then the event
        # is already recorded and only the unchecked note is new.
        with self._lock_for(event.run_id):
            if not self.store.has_event(event.event_id):
                self._run_for(event)
                self.store.record_event(self._store_output(event))
            self.store.record_unchecked(event.event_id, event.run_id, reason)
