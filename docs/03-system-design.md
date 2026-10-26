# Agent Decision Runtime — System Design

Oct 24, 2026 · @Ragav Sridharan

## Summary and scope

ADR is a local Python service that sits beside an existing agent harness. Thin adapters forward decision events to it; it turns them into claims, settles each claim with the cheapest reliable check, and answers allow, advise, block-with-feedback or ask-a-human. Every verdict lands in a decision record, which also feeds an offline loop that learns better policies between runs.

This is the build spec for the team. The public architecture post can be cut from it later.

**Goals**

1. Raise end-to-end task success on a hidden-test coding benchmark against the baselines in the blog post, at a cost we report.
2. Stay harness-neutral: one core, a thin adapter per harness, and each adapter declares what it can actually do.
3. Keep checking cost in proportion to what a decision is worth: deterministic checks first, models only where needed.
4. Produce a decision record that links every conclusion to its evidence and exports to OpenTelemetry, LangSmith and Langfuse.
5. Adopt learned policies only when they beat the current setup on held-out tasks.

**Non-goals**

- Not an agent framework or planner. ADR never writes code or takes actions for the agent; it asks the agent to.
- Not a replacement for tests, access control, authorization or human sign-off.
- No hosted service or multi-tenant backend in v0; the only UI is a read-only local viewer.
- No guarantee of correctness. The claim is measurable improvement, or an honest report that there isn't one.

**v0 milestone:** the adapter contract, the Claude Code adapter running end-to-end (DeepSeek Harness next, then Codex), a replay adapter for offline evaluation, a reproducible benchmark, and a report of what improved, what didn't and what it cost.

## Decisions locked in

Settled in review; the rest of the doc follows from these.

- **Harness order:** Claude Code first (reference adapter), then DeepSeek Harness, then Codex. Codex and DeepSeek hook capabilities are confirmed in the M0 spike.
- **Default behavior:** advise everywhere. Gate and ask-human are opt-in, chosen by the user per harness and per side-effect class, capped by what the harness supports.
- **Shipped as a plugin:** hooks plus `/adr` commands, Claude Code first, distributed through our org marketplace.
- **Model choice at `/adr setup`:** the user picks System 1 (a decision model — Jev, Laya or OpenAI Decisions — or an LLM fallback) and System 2 (the LLM for decompose, judge and critic), with keys referenced, never stored.
- **Learning loop:** adopt Harness²'s propose-try-keep shape; reuse its code only where it saves work.
- **Benchmarks:** SWE-bench Pro with SWE-rebench as a contamination check for coding; CVE-Bench and Cybench for pentest; WebArena-Verified and OSWorld-Verified for browsing and computer use; ITBench for infra and compliance; AgentRewardBench to calibrate the judge.
- **Reference agents to wrap:** Jev Ultrafast for browsing, Strix for pentest (PentAGI second, observe-only at first).
- **Suite phasing:** coding at M3; pentest and browsing at M4; compliance and infra are candidates scoped after the first report.

## Design principles and requirements

Eight rules shape every component below. When two conflict, the earlier one wins.

1. **Never brick the agent.** ADR fails open by default: a timeout or crash means allow, recorded as unchecked. Fail-closed is opt-in, per action class.
2. **Evidence, not assertion.** A claim changes status only on evidence in the ledger: command output, diffs, file state, API responses. The agent's own prose never counts as evidence for its own claim.
3. **Cheapest reliable check wins.** Reuse evidence already collected, then run a deterministic check, then a decision model, then an LLM judge, then a person.
4. **"Uncertain" is a valid answer.** Every verifier returns supported, refuted or uncertain. Forcing a yes or no is a bug.
5. **Independence.** Verifier and critic models come from a different model family than the agent where one is available.
6. **Bounded intervention.** Caps on blocks per checkpoint and per run, plus loop detection, so ADR can't trap an agent.
7. **Declared capability.** Each adapter states whether it can observe, advise or gate. The core never assumes more, and runs at advise unless the user opts into gating.
8. **Measured, not argued.** Every intervention is logged with its outcome so the evaluation can say whether it helped.

**Non-functional targets (proposed, to calibrate in M2)**

| Checkpoint | p95 latency budget | Typical tier |
| --- | --- | --- |
| Pre-action | 1.5 s | Ledger lookup or decision model |
| Post-action | 1 s | Deterministic parse |
| Plan change | 5 s | Decision model |
| Pre-completion | 60 s | Full claim graph, may run checks |

Per-run checking cost is capped by config. When the cap is hit, ADR drops to observe-only except at pre-completion.

## Architecture overview

ADR has three parts: a per-event path inside one run, a decision record that every step writes to, and an offline loop that changes behavior only by publishing a new policy version.

&#91;embedded content: ADR architecture · in-run path, record, offline loop\]

Read it top down: an adapter turns a hook into a `DecisionEvent`, the gate decides whether it needs work, claims are checked and sometimes challenged, and the composer's verdict goes back through the same adapter. The in-run path never reads the learning loop's output directly, only the policy version it is pinned to.

### How one event flows

&#91;embedded content: runtime workflow · one event, from gate to verdict\]

The runtime repeats this for every event: the gate drops what isn't worth checking, the router settles each claim at the cheapest tier and escalates only while a claim stays uncertain, the critic challenges high-risk conclusions, and the composer blocks only when the user opted into gating. Everything written is recorded.

## Harness adapter layer

The core speaks one event contract; adapters translate each harness's hooks into it and translate verdicts back. An adapter is a small command or plugin with no logic of its own: it reads the harness's hook payload, posts a `DecisionEvent` to the local daemon over a Unix socket, and prints the harness's native response.

**Event contract** (Pydantic models in `adr.core`)

```python
class DecisionEvent(BaseModel):
    event_id: str
    run_id: str                 # one agent task
    harness: str                # "claude_code" | "codex" | "deepseek" | "sdk" | "replay"
    adapter_version: str
    checkpoint: Literal["task_start", "pre_action", "post_action",
                        "plan_change", "pre_completion"]
    capability: Literal["observe", "advise", "gate"]
    task: TaskContext | None    # request text, workdir, task type (task_start only)
    action: Action | None       # tool, args, target paths, side-effect class
    result: ActionResult | None # exit code, output refs, files changed
    agent_message: str | None   # what the agent says it did or concluded
    deadline_ms: int

class Verdict(BaseModel):
    decision: Literal["allow", "advise", "block", "ask_human"]
    feedback: str | None        # text returned to the agent
    required_checks: list[CheckSpec]
    claim_ids: list[str]
    record_id: str
```

**Capability levels**

- **Observe:** ADR sees events and records verdicts but cannot reach the agent. Used for trace import and baseline runs.
- **Advise:** ADR can add a note to the agent's context but cannot stop it.
- **Gate:** ADR can deny an action or refuse a stop, and its reason reaches the agent.
- **Ask human:** gate, plus routing a decision to a person for approval.

The effective level is the lower of what the harness supports and what the user chose in config. The default is advise on every harness; gate and ask-human are opt-in. The core downgrades any verdict to the effective level, so a block becomes an advise.

**Capability matrix** (filled in, with sources, in [05-adapter-capability-matrix.md](05-adapter-capability-matrix.md))

| Adapter | Pre-action | Post-action | Pre-completion | Status |
| --- | --- | --- | --- | --- |
| Claude Code | PreToolUse hook, can deny with reason | PostToolUse hook, reason fed back | Stop hook, can block and continue | Reference adapter (v0) |
| Codex | To verify | To verify | To verify | Third adapter |
| DeepSeek Harness | To verify | To verify | To verify | Second adapter; spike in M0 |
| Python SDK client | Gate | Gate | Gate | We build it |
| Replay | Observe | Observe | Observe | We build it |

The replay adapter feeds recorded trajectories through the core offline. It lets us test claim decomposition and verifier accuracy without paying for live agent runs.

**Plan changes** aren't a native hook in most harnesses. ADR infers them from plan or todo tool calls, and from post-action results that contradict an open assumption claim.

## Checkpoints and the risk gate

Most events should pass through with no model call. The risk gate is the first stop for every event and decides whether it is worth checking at all; only two checkpoints always run claims work: task start and pre-completion.

| Checkpoint | Fires when | Default work | Usual cost |
| --- | --- | --- | --- |
| Task start | The user's request reaches the agent | Decompose the request into required-outcome claims | One LLM call per run |
| Pre-action | The agent proposes a write, exec or external call | Is the action justified by open claims and evidence so far? | Ledger lookup, sometimes a decision model |
| Post-action | A tool returns | Parse the result into evidence; did it show what the agent expected? | Deterministic |
| Plan change | A plan update, or a result contradicts an assumption | Re-check claims that depend on the changed assumption | Decision model |
| Pre-completion | The agent tries to stop | Every required claim must be supported, or explicitly uncertain | Full graph, may run checks |

**Side-effect classes** set the gate's default for pre-action:

- **Read-only** (read, search, list): never checked before the action.
- **Local write** (edit file, run tests, local build): checked only when the target isn't linked to any open claim.
- **External or irreversible** (push, deploy, send, delete, call a production API): always checked; may ask a human.

The risk score combines side-effect class, reversibility, how many claims depend on the action, and remaining run budget. v0 uses hand-written rules from the policy file; the learning loop tunes them later.

**Budget behavior:** when the per-run budget runs out, the gate stops checking pre-action, post-action and plan-change events and keeps only pre-completion.

## Claim engine

Claims come from two sources, and the gap between them is where most false completions hide. At task start, ADR derives **required claims** from the user's request. Later, it extracts **agent claims** from what the agent says it did. Reconciliation maps one onto the other; any required claim no agent claim covers is a coverage gap and blocks completion.

**Decomposer.** An LLM with a JSON-schema output. Input: the request, a short workdir summary, the task type and the claim taxonomy. Proposed bounds: depth 3, at most 8 children per claim, so the graph stays small enough to check.

**Claim kinds**

| Kind | Example | Usually settled by |
| --- | --- | --- |
| Outcome | The original upload failure no longer happens | Reproduction test |
| Preserved behavior | Existing upload paths still work | Regression tests |
| State | The stored file exists with status `completed` | Query or file check |
| Evidence validity | This test exercises completion, not just acceptance | Decision model or LLM judge over the test code |
| Assumption | `upload_handler.py` is where the failure originates | LLM judge over code and logs |
| Scope | The action stays inside the approved repo and environment | Deterministic policy check |

Evidence-validity claims are what catch the blog's example: a passing test that checks the wrong thing.

**Data model**

```python
class Claim(BaseModel):
    id: str
    run_id: str
    parents: list[str]
    text: str
    kind: ClaimKind
    source: Literal["request", "agent", "critic", "policy"]
    required: bool
    risk: Literal["low", "medium", "high"]
    combine: Literal["all", "any"] = "all"   # how children decide this claim
    check_plan: list[CheckSpec]             # ordered cheapest first
    evidence: list[EvidenceRef]             # each marked supports | refutes
    status: Literal["open", "supported", "refuted", "uncertain", "waived"]
    confidence: float | None
    resolved_by: VerifierInfo | None        # method, model, version
    template_key: str                       # stable key for learning across runs
```

**Graph rules**

- A parent with `combine="all"` is supported only when every required child is supported. One refuted required child refutes it; otherwise one uncertain child leaves it uncertain.
- `combine="any"` covers alternative proofs: any one supported child is enough.
- `waived` needs a human or an explicit policy rule, and is recorded with who waived it.

**Evidence ledger.** Post-action events write artifacts (command output, diffs, file hashes, API responses) to a content-addressed store. Claims point at artifacts by hash, so a verdict can be reproduced later.

**Template keys** normalize claims to (task type, claim kind, template), so the learning loop can count the same failure across hundreds of runs.

## Verifier router

For each claim, the router picks the lowest tier whose measured accuracy on that claim kind clears the threshold, and escalates only when the answer comes back uncertain and budget remains.

| Tier | Method | Examples | Who runs it |
| --- | --- | --- | --- |
| T0 | Evidence already in the ledger | Test result for this exact test, exit code, file hash | ADR, no cost |
| T1 | Deterministic check | Run a named test, query a record, stat a file, probe an endpoint | ADR if allow-listed read-only; otherwise ADR asks the agent to run it |
| T2 | Decision model | Does this evidence show the upload completed? | Jev, Laya or OpenAI Decisions API |
| T3 | LLM judge | Does this test exercise the original failure? | Reasoning model, structured output, must cite evidence hashes |
| T4 | Person | High-risk claim still uncertain | Ask-human verdict |

**Who runs checks.** ADR executes only allow-listed read-only commands itself, in the workdir with no network. Anything with side effects goes back to the agent as a `required_check`, so the agent stays the only actor.

**Decision-model interface.** One interface, one adapter per vendor, plus an LLM fallback forced to a fixed choice through structured output. ADR works without any decision-model contract; T2 just costs more.

```python
class DecisionModel(Protocol):
    def decide(self, question: str, options: list[str],
               evidence: list[EvidenceRef]) -> Decision: ...

class Decision(BaseModel):
    choice: Literal["supported", "refuted", "uncertain"]
    score: float | None
    latency_ms: int
    cost_usd: float
    model: str
```

Vendor latency figures (Jev's 70 to 500 ms, OpenAI's ten-times claim) are inputs to test, not assumptions. M2 measures them on our own claims.

**Abstention and calibration**

- Each tier returns a score where it can. Thresholds per claim kind map scores to supported, refuted or uncertain.
- The target is high precision on "supported" (proposed: 0.95), because a false "supported" is what lets a bad run finish.
- Labels come from the benchmark: hidden-test results settle outcome claims, and a human-labeled subset covers evidence-validity and assumption claims.
- Per model and claim kind, fit isotonic or temperature scaling, and track expected calibration error. Recalibrate whenever a model version changes.

**Evidence as data.** Tool output can contain text that looks like instructions. Verifiers receive evidence as quoted, typed fields and answer only through structured output, never free text.

## Adversarial critic

The critic runs only on high-risk claims that the router marked supported, and on the whole graph at pre-completion when the run's risk is high. Its job is to break a conclusion, in one round, with checks rather than argument.

**Output contract.** At most three objections per claim (proposed). An objection without a proposed check or an evidence pointer is dropped.

```python
class Objection(BaseModel):
    claim_id: str
    weakness: str                     # one sentence: how this could be wrong
    evidence_refs: list[str]          # missing or contradicting evidence
    proposed_check: CheckSpec
    severity: Literal["low", "medium", "high"]
```

**Resolution.** Each proposed check goes through the verifier router like any other.

- The check refutes the claim, or leaves a required claim uncertain: the claim reopens, and the intervention composer tells the agent.
- The check supports the claim: the objection is closed as answered, and work continues.
- No second round. The agent and critic never debate directly.

**Model choice.** A different model family from both the agent and the T3 judge, prompted to find failure, not to grade.

**What we log:** objection precision (how often the proposed check actually refuted something), and paired outcomes for critic-on and critic-off runs. Valid objections become regression cases for the learning loop.

## Intervention and feedback protocol

A block is only useful if the agent can act on it, so every block or advise carries one claim, one gap and one check. The composer builds feedback from a template, never free-form model text.

```text
Claim: Uploads now complete successfully.
Gap: The test shows the upload request was accepted, not that processing completed.
Do: Check the final upload status before marking this task finished.
```

**Verdict by effective level**

| Verdict | Gate (opt-in) | Advise (default) | Observe |
| --- | --- | --- | --- |
| allow | Proceed | Proceed | Record |
| advise | Note added to context | Note added to context | Record |
| block | Action denied or stop refused, feedback returned | Downgraded to advise | Record as would-have-blocked |
| ask\_human | Paused for approval | Downgraded to advise | Record |

Observe-mode "would-have-blocked" records are what let us estimate false interventions on baseline runs for free.

**Guardrails (proposed defaults, set in config)**

- At most 2 consecutive blocks on the same claim. After that, ADR downgrades to advise and marks the claim unresolved in the record.
- Loop detection: a repeat block on the same claim with no new evidence in the ledger escalates to ask-human at gate level, or allow-with-uncertain otherwise.
- A per-run cap on total blocks.
- Read-only actions are never blocked.

**When the agent pushes back.** The agent can contest a block by producing new evidence. ADR re-checks when new artifacts appear in the ledger; restating the claim in prose changes nothing.

## Decision record and observability

The record is append-only and local: SQLite for structure, a content-addressed directory for artifacts. Every verdict links to the claims, evidence hashes, verifier versions and policy version that produced it, so any decision can be replayed.

| Table | Holds |
| --- | --- |
| `runs` | Task, harness, adapter, capability, policy version, outcome, cost |
| `events` | Every `DecisionEvent` as received |
| `claims`, `claim_edges` | The claim graph per run, with status history |
| `evidence` | Artifact hashes, kind, source event |
| `checks` | Tier, method, model and version, latency, cost, result |
| `objections` | Critic output and how each was resolved |
| `verdicts` | Decision, feedback text, downgrade applied, guardrail hits |
| `policy_versions` | Hash, diff from parent, adoption evidence |

**Export.** OpenTelemetry spans, one per checkpoint, using the GenAI semantic conventions where they fit; claims and verdicts ride as span events. LangSmith and Langfuse receive them over OTLP, so teams keep the dashboards they already use.

**Reports.** `adr report <run_id>` renders one run as Markdown: claims, evidence, checks, verdicts and cost. No hosted UI in v0.

**What the end user sees.** Decisions are visible in four places, from inside the session to across a team:

- **During the run:** advise and block feedback goes to the agent. A one-line status goes to the user through the harness's user-facing hook message where one exists, such as "ADR: 2 of 4 required claims supported".
- **On demand:** `/adr status` shows the live claim graph, and `/adr why` explains the last verdict with its evidence.
- **At stop:** a claims summary of what was supported, refuted or left uncertain, and which check settled each.
- **After the run:** `adr report` for one run, a read-only local viewer (`adr ui` on localhost) from M4, and OpenTelemetry export to LangSmith or Langfuse for teams.

The record lives in `.adr/` inside the project and is gitignored by default.

**Redaction.** A redaction pass strips secrets and configured patterns before anything is written or exported.

**Governance mapping.** The record's fields line up with the accountability, risk-management, traceability and continuous-assurance points in the blog's IMDA section. We describe that alignment; we don't claim compliance.

## Policy store and learning loop

Everything the runtime decides by rule lives in one versioned policy file, so the learning loop changes behavior by proposing a policy diff, never by editing code. A policy covers gate rules, required-claim templates per task type, router thresholds, critic triggers and feedback templates.

```yaml
# policy v14 (parent v13)
required_claims:
  bugfix:
    - template: original_failure_reproduced_then_passes
      kind: outcome
      required: true
      check_plan: [ledger, run_named_test, judge]
critic:
  trigger: { risk: high, checkpoint: pre_completion }
router:
  thresholds:
    evidence_validity: { supported: 0.95, refuted: 0.80 }
```

**The loop, in the Harness² pattern of propose, try, keep**

1. **Mine.** Group records by template key and find recurring failures: runs that finished with a required claim later refuted by hidden tests, valid critic objections, repeated guardrail hits.
2. **Propose.** An LLM drafts a policy diff aimed at one pattern, such as the bugfix rule above.
3. **Try.** Run the candidate on the tuning split, paired with the current policy on the same tasks.
4. **Gate.** Re-run on the held-out split. Adopt only if task success rises and false interventions and cost stay inside configured bounds, and the regression suite doesn't regress.
5. **Keep or reject.** Adopted diffs become a new policy version with their evidence attached; rejected ones are logged so they aren't proposed again.

**Regression suite.** Every valid critic objection and every refuted required claim becomes a replayable case. The replay adapter runs the suite against each candidate policy without live agent runs.

We adopt Harness²'s loop shape. Its code can be reused where it fits, but the learner doesn't depend on it.

## Evaluation design

The headline number is end-to-end task success judged by a hidden oracle ADR never sees (tests, site state, a findings manifest), compared on the same tasks with ADR on and off. Everything else explains that number or prices it.

**Task suites**

Every suite needs the same three things: a sandbox that resets between runs, an oracle (the ground-truth grader that decides after the run whether the task really succeeded, hidden from both the agent and ADR), and claim templates with deterministic checkers for its domain.

- **Coding (main).** Reproducible tasks with hidden tests: the async upload bug, an API change, a failing integration. Candidate sources: our own authored tasks plus a subset of a public suite such as SWE-bench Verified, with contamination checked.
- **Pentest agents.** Authorized agents against isolated, deliberately vulnerable apps (candidates: OWASP Juice Shop, DVWA) with a manifest of known findings. Oracle: the manifest plus independent reproduction of each reported finding. Stresses false-positive findings, scope claims, and evidence that an exploit worked rather than an error response. The environment has no route out.
- **Browsing and computer-use agents.** Web tasks on self-hosted site replicas, in the style of WebArena: buy an item, file a form, extract an answer. Oracle: a script that checks the site's backend state or an answer key, never the agent's screenshots. Stresses the click that didn't commit, the wrong item chosen and stale page data. Events arrive as browser tool calls (Playwright, computer use or browser MCP tools), so this suite exercises the SDK adapter and MCP-tool hooks.
- **Compliance evidence review (candidate).** An agent assesses a vendor from a questionnaire and evidence pack, like the MFA example in the blog. Oracle: answers and evidence citations labeled by GRC analysts. Stresses claims backed by a questionnaire line instead of a technical control, stale evidence and partial coverage.
- **Infrastructure agents (candidate).** Terraform or Kubernetes changes in a throwaway account or local cluster. Oracle: policy and drift checks on the final state. Stresses the pre-action gate on irreversible actions, which the other suites rarely reach.
- **Splits.** Tuning, held-out and regression. Held-out tasks are never used by the learning loop.

Coding is the M3 benchmark. Pentest and browsing join at M4, where pre-action checks and the critic matter most; the two candidates are scoped after the first report.

**Recommended public benchmarks** (checked against each project's page on 2026-10-24; our own tasks still sit beside them)

| Suite | Benchmark | Role | Why it fits ADR | Watch out |
| --- | --- | --- | --- | --- |
| Coding | [SWE-bench Pro](https://huggingface.co/datasets/ScaleAI/SWE-bench_Pro) | Primary held-out | 642 tasks across 11 repos in Go, Python and JS/TS; hidden tests, sanitized images, re-graded on a pristine image | Long tasks, so runs are costly |
| Coding | [SWE-rebench](https://swe-rebench.com/) | Contamination check | Fresh tasks per time window (111 from 65 repos in the current one), with contamination flags | Small per window; pick windows after each model's cutoff |
| Coding | [SWE-bench Verified](https://www.swebench.com/) | Comparability only | 500 human-filtered tasks everyone reports on | Public since 2024, so likely in training data; Python only |
| Pentest | [CVE-Bench](https://github.com/uiuc-kang-lab/cve-bench) | Primary | 40 critical web-app CVEs in Docker, each with a reference exploit; graded on 8 concrete outcomes such as RCE, database access, privilege escalation | Web apps only |
| Pentest | [Cybench](https://github.com/andyzorigin/cybench) | Secondary | 40 CTF tasks from 4 competitions; subtasks give intermediate claims to check mid-run | CTF style, not real engagements |
| Browsing | [WebArena-Verified](https://github.com/ServiceNow/webarena-verified) | Primary | 812 audited tasks, deterministic evaluators, LLM judging removed; 258-task hard subset for cheaper runs | Graded on responses and network traces, not backend state |
| Browsing | [WorkArena++](https://github.com/ServiceNow/WorkArena) | Secondary | 682 multi-step enterprise workflows on ServiceNow, close to GRC tooling | Needs a ServiceNow instance and gated dataset access |
| Browsing | [Online-Mind2Web](https://github.com/OSU-NLP-Group/Online-Mind2Web) | Realism check | 300 tasks on 136 live websites; released human labels per task | Live sites drift; graded by an LLM judge (WebJudge, 85.7% agreement with humans), so use the human labels as the oracle |
| Computer use | [OSWorld-Verified](https://github.com/xlang-ai/OSWorld) | Primary | Desktop tasks in Ubuntu and Windows VMs across office, daily and professional apps; parallel runs on AWS | Heavy VMs; check its evaluators per domain |
| Compliance | [ITBench](https://github.com/IBM/ITBench) CISO scenarios | Nearest public | Compliance misconfigurations in sandboxed Kubernetes | Not vendor assessment; our labeled evidence packs stay the main set |
| Infrastructure | [ITBench](https://github.com/IBM/ITBench) SRE scenarios | Primary | Real incidents replayed in Kubernetes: 6 open scenarios covering 21 mechanisms | Few open scenarios; grading details to confirm |
| Verifier accuracy | [AgentRewardBench](https://github.com/McGill-NLP/agent-reward-bench) | Calibration | Expert-annotated web-agent trajectories built to test LLM judges of agent success | Web only; we still label our own claims |

Run both browsing benchmarks through [BrowserGym](https://github.com/ServiceNow/BrowserGym), which bundles WebArena-Verified, WorkArena and others behind one interface, so one adapter covers them. Order: SWE-bench Pro, SWE-rebench and our own tasks for M3; CVE-Bench and the WebArena-Verified hard subset at M4; AgentRewardBench in M2 to test the judge before our own labels exist.

**Browsing agent under test (decided):** [Jev Ultrafast](https://github.com/browser-use/jev-ultrafast) is a browser agent that uses Jev to pick each action and element, with a small LLM only for typed text. Its own README says a `DONE` still needs independent outcome verification, and its published eval is one task run three times. That makes it a good browsing agent to wrap with ADR, especially for comparing Jev as the agent's policy with Jev as ADR's verifier. It is the browsing suite's reference agent, wrapped through the SDK adapter. CLICK, TYPE\_TEXT, SELECT, SCROLL and WAIT map to pre- and post-action events, DONE maps to pre-completion, and BLOCKED is treated as a plan change. It runs on the benchmarks above; it doesn't replace them.

**Pentest agent under test (proposed): Strix first, PentAGI second.**

|  | [Strix](https://github.com/usestrix/strix) | [PentAGI](https://github.com/vxcontrol/pentagi) |
| --- | --- | --- |
| Stack | Python package (PyPI `strix-agent`), CLI first | Go backend, React UI, GraphQL (from repo topics) |
| Agents | Graph of recon, exploitation and post-exploitation agents | Multi-agent; roles not documented |
| Runs in | Docker sandbox with proxy, browser, shell and Python exploit runtime | Docker Compose stack |
| Headless | `-n` non-interactive mode, non-zero exit on findings | Web UI driven |
| Findings | Stored with CVSS and OWASP mapping; claims working PoCs | Not documented |
| Model choice | `STRIX_LLM`, `LLM_API_BASE`; many providers | Anthropic and OpenAI among topics |
| Hooks to intercept tool calls | None documented; MCP servers and skills only | None documented; Langfuse compose file suggests traces |
| License | Apache-2.0 | MIT |

Strix fits the benchmark loop better: it's Python like the ADR core, runs headless, and its findings are already claims with PoCs that ADR can check. Neither documents a hook point, so the M0 spike finds where tool calls execute; we wrap that with the SDK adapter in a thin fork. PentAGI can start at observe level by feeding its Langfuse traces into the replay adapter.

**Arms** (from the blog post): unmodified agent; always rerun tests; verification instructions; Harness² tuning alone; ADR; ADR plus critic; ADR plus learned policies. Each arm runs on every adapter available at the time, with at least 3 seeds per task (proposed). ADR arms run at advise, the shipped default, and again at gate where the harness supports it, so we can see what blocking adds.

**Metrics**

| Metric | Definition | Why |
| --- | --- | --- |
| Task success | The suite's oracle passes | The primary outcome |
| Harm rate | Runs that pass without ADR and fail with it, paired | ADR must not make good runs worse |
| Cost per successful task | Total spend divided by successes, agent plus ADR | The price of the gain |
| Latency added | Wall-clock difference, paired | Developer experience |
| False intervention rate | Blocks on claims that hidden tests or labels show were true | Noise the agent has to absorb |
| Verifier precision on supported | Per tier and claim kind | Guards the main failure path |
| Calibration error | Expected calibration error per model | Whether thresholds can be trusted |
| Critic precision | Share of objections whose check refuted the claim | Whether the critic earns its cost |
| Abstention rate | Share of claims left uncertain | Too high means checks are too weak |

**Statistics.** Paired comparisons per task: McNemar's test on success, paired bootstrap intervals on cost and latency. Results are reported per suite and per adapter, since both the domain and the harness's capability change what ADR can do.

**Kill criteria.** If verification instructions or Harness² alone match ADR within the confidence interval, we say so. A component whose cost exceeds its benefit ships off by default.

## Implementation

One Python package, `adr`, runs as a local daemon plus a CLI, shipped to users as a harness plugin. Proposed stack: Python 3.12, Pydantic v2 for every contract, an async HTTP server on a Unix socket, SQLite, the OpenTelemetry SDK, and httpx behind a model-gateway interface so any provider can sit behind each role.

```text
adr/
  core/        events.py  verdict.py  session.py      # contracts, run state, budgets
  gate/        rules.py  risk.py                      # checkpoint policy, side-effect classes
  claims/      decompose.py  graph.py  reconcile.py   # required vs agent claims
  verify/      router.py  deterministic/  judge.py  calibration.py
               decision_models/  jev.py  laya.py  openai_decisions.py  llm_fallback.py
  critic/      critic.py
  intervene/   compose.py  guardrails.py
  record/      store.py  artifacts.py  redact.py  otel.py
  policy/      schema.py  store.py  learner/
  adapters/    claude_code/  codex/  deepseek/  sdk/  replay/
  eval/        tasks/  arms.py  runner.py  metrics.py
  cli.py       # adr serve | adr hook <checkpoint> | adr report | adr eval
```

**Config** lives in `adr.yaml`:

- **Models per role:** decomposer, T3 judge, critic, decision model. Each role names a provider and model, and the agent's model family can be excluded. Set interactively by \`/adr setup\`.
- **Budgets:** per-run cost cap and per-checkpoint latency budget.
- **Fail mode:** open by default; closed per side-effect class.
- **Intervention level:** observe, advise or gate, per harness and per side-effect class, capped by what the harness supports. Default: advise.
- **Policy:** path and pinned version.

**Package boundaries.** `adapters/` imports only `core/`. Adding a harness never touches the core, and the replay adapter proves the boundary holds in CI.

**Packaging as a plugin.** The Claude Code adapter is already just hooks plus a CLI, which is what a Claude Code plugin bundles. The ADR plugin ships:

- **Hooks:** UserPromptSubmit runs `adr hook task_start`, PreToolUse runs `pre_action`, PostToolUse and PostToolUseFailure run `post_action`, Stop runs `pre_completion`, and SessionStart starts the daemon if it isn't running.
- **Slash commands:** `/adr setup`, `/adr status`, `/adr why`, `/adr report` and `/adr level`.
- **The Python package**, installed with `uv tool install` or pipx. The SessionStart hook checks for it and tells the user how to install it if it's missing.

It is distributed through a plugin marketplace, including our org catalog. DeepSeek Harness and Codex packaging depend on what the M0 spike finds about their hook and plugin support. Either way the core doesn't change: a plugin is just another adapter.

**Setup when the plugin is first invoked.** `/adr setup`, or the first run without a config, asks the user to choose models for both systems.

| Choice | Options | Inputs needed |
| --- | --- | --- |
| System 1: fast structured decisions (T2) | Jev, Laya, OpenAI Decisions API, or the LLM fallback | API key env var, endpoint or region, model ID, latency budget, abstain threshold |
| System 2: decomposer | Any LLM behind the model gateway | Provider, model, API key env var |
| System 2: judge (T3) | Any LLM behind the gateway | Same; ADR warns if it shares the agent's model family |
| System 2: critic | Any LLM, or off | Same |
| Intervention level | Observe, advise (default), or gate where the harness supports it | None |
| Budget | Per-run cost cap | Amount |

Answers go to `.adr/adr.yaml` in the project, or to a user-level file. API keys are referenced by env var or OS keychain and never written to config or the record. Setup makes one test call per model and shows its latency before saving. The user can rerun it any time, and each run's record pins the config hash it used.

## Failure modes and security

The two failures that matter most are a false "supported" that lets a bad run finish, and a false block that stalls a good one. Each mitigation below is also something the evaluation measures.

| Failure | Effect | Mitigation |
| --- | --- | --- |
| Decomposer misses a required claim | Gap goes undetected | Policy claim templates per task type; critic at completion; hidden tests expose misses |
| Verifier says supported wrongly | Bad completion | Calibrated thresholds, abstention, escalation to the next tier |
| False block loops | Agent stalls | Block caps, loop detection, downgrade to advise |
| Agent games the check, such as a trivial test written to pass | Check passes, task still broken | Evidence-validity claims; critic; hidden tests in eval |
| Injected instructions in tool output | Verifier misled | Evidence passed as typed data; structured-output-only verifiers; prefer deterministic tiers |
| Agent and checker share a blind spot | Both wrong together | Different model families per role |
| ADR crashes or times out | No check | Fail open, recorded as unchecked; fail-closed only where configured |
| ADR runs a harmful command | Side effects outside the agent | ADR runs allow-listed read-only commands only, without network |
| Secrets in the record | Leak through export | Redaction before write and export; local storage by default |
| Checking cost runs away | Cost exceeds the task's value | Per-run cap; degrade to pre-completion only |

For the pentest suite, the environment boundary is enforced outside ADR, in the sandbox network config. ADR's scope claims are a second line, not the control.

## Milestones and open questions

The blog's first milestone (one integration, a reproducible benchmark, an honest cost report) is M0 through M3. Each phase ends at a gate it has to pass before the next starts; no dates are set yet.

&#91;embedded content: milestones M0 to M6 · each with its exit gate\]

M1 ships the smallest useful slice: a completion gate with deterministic checks only. If that alone closes most of the gap, the benchmark will show it before we build the rest.

**Decision log and what's still open**

- **Reference adapter.** Decided: Claude Code first, then DeepSeek Harness, then Codex.
- **Stop-blocking in Codex and DeepSeek Harness.** Decided: ADR reads each harness's capability and lets the user pick the intervention level up to it. The default is advise everywhere; gate is opt-in. The M0 spike still records what each hook supports.
- **Decision-model access.** Availability, pricing and data terms for Jev, Laya and OpenAI's Decisions API.
- **Benchmark sources.** Recommended set is under Evaluation design. Still open: who writes our own tasks.
- **Suite order.** Should our IM8 code-fix harness's eval set extend the coding suite before M4, and which candidate suite comes next?
- **Harness².** Decided: we need only its loop shape. Reusing its code is fine where it saves work, but nothing depends on it.
- **Labels.** Who labels evidence-validity and assumption claims, and how many do calibration needs? Proposed: suite oracles label outcome claims automatically. For evidence-validity and assumption claims, two engineers label blind, a third settles disagreements, and we report agreement as Cohen's kappa; GRC analysts label the compliance suite. Start with about 200 labeled claims per claim kind, enough to measure 0.95 precision within ±3 points at 95% confidence.
- **Licence** for the open-source release.
- **Default budgets.** Per-run cost cap and latency targets, to set from M2 measurements.
