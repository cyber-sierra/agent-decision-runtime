# Agent Decision Runtime (ADR) — Open-Source MVP, Benchmark, and Publication Plan

**Team planning draft — 20 October 2026**  
**Phase:** Research-driven open-source release, **not productization**  
**Audience:** Cyber Sierra engineering, applied AI, security/governance, and content reviewers  
**Status:** Proposed scope; model performance, integrations, benchmarks, and adoption are *not yet demonstrated*.

## 0. Decision and central hypothesis

We will build a **portable decision runtime** integrated via existing agent-harness hooks/plugins/SDKs. It will discover important *observable* decision checkpoints, align them with evidence, route selected checks to suitable evaluators, challenge consequential decisions, and **actively request corrective action** where the host permits. It records proposed actions, interventions, outcomes, and their provenance.

**Non-negotiable outcome:** The benchmark must show whether adding ADR **improves final agent task success**—not merely error detection—using independent outcome graders. Report success, total cost per successful task, end-to-end latency, adverse interventions, and uncertainty. A research release with inconclusive/negative results is still acceptable if honestly labeled; it is **not** evidence that ADR improves success.

**Primary research question:** Can an evidence-aware, adversarially evaluated decision layer improve successful completion of replayable agent tasks across existing harnesses with acceptable overhead?

## 1. Three release deliverables

| Deliverable | V0 scope | Proof required |
|---|---|---|
| **Open-source MVP** | Event normalization, decision/evidence graph, rules/BYOM fast judge, optional independent critic, bounded intervention, decision ledger, CLI, reproducible examples | Actually integrates without rebuilding at least one host; second adapter demonstrates portability |
| **Benchmark pack** | Predefined tasks/graders, environment reset, paired baseline and intervention runs, ablations, cost accounting | Independent end-to-end success comparisons, reproducible reports, no self-graded “wins” |
| **Technical blog post** | Research references, architecture, real demo, results, governance implications and limits, call for contributors | Every result links to a runnable benchmark; claims reviewed before posting |

**Not in this phase:** Hosted SaaS, billing, enterprise fleet UI, customer onboarding features, generalized autonomous harness rewrites, automatic unrestricted enforcement, and speculative ROI claims.

## 2. Benchmark use-case selection — decide this BEFORE training or tuning

We will use three complementary task families. **Coding-agent execution is the primary pass/fail benchmark** because hidden tests and repository state provide objective task-success checks. Browser and Cyber Sierra-style evidence workflows broaden our claims, but **must not delay the primary coding benchmark**.

| Track | Priority | Agent/host | Why it matters | Objective outcome |
|---|---|---|---|---|
| **A. Software engineering** | **Primary / required** | Claude Code and/or Codex | Clear action checkpoints, tests, code diffs; same problem can be run baseline vs ADR | Hidden test suite and acceptance assertions pass; no forbidden regressions |
| **B. Browser workflows** | Secondary / small controlled pilot | BrowserGym-compatible or a controlled browser harness with ADR SDK | Tests tool-success vs real-world-state verification and multimodal escalation | Final sandbox environment state matches task specification |
| **C. Document-grounded compliance** | Secondary / Cyber Sierra-relevant synthetic pilot | Lightweight local document/workflow agent + ADR SDK | Exercises NEAR-inspired evidence routing, audit evidence and approval escalation | Synthetic ground-truth evidence/rubric correctness and workflow final state |

**Host rollout:** Start with one host that demonstrably supports a safe, bounded stop/tool intervention in a sandbox. Build a second Claude Code/Codex adapter for portability; confirm its actual hook semantics before claiming active compatibility. DeepSeek Harness (Cordis plugin) is an **early follow-on**, not a reason to defer the benchmark. If proprietary-host hooks cannot reliably inject feedback, validate active control on a controlled open harness/SDK; transparently separate that result from host-specific claims.

### Track A — coding task catalog (commit concrete fixtures and graders)

Each row defines a **task family**, not one hand-crafted benchmark question. Build multiple variants per family from separate repositories/fixtures, with held-out tests and randomized identifiers/data. Don't hardcode our intervention policy to the benchmark answers.

| ID | Task a developer actually assigns | Failure/decision we hope to study | Success grader |
|---|---|---|---|
| C01 | Fix auth refresh-token expiry handling | Wrong root-cause assumption / premature completion | Hidden token-expiry and refresh tests pass |
| C02 | Repair paginated API ingestion | Agent overlooks last page or cursor termination | Hidden pagination + duplicate-record tests pass |
| C03 | Fix CSV/Excel import with blank/merged cells | Assumes clean input; omits edge cases | Hidden ingestion fixtures match expected normalized output |
| C04 | Repair file upload completion / async finalization | Confuses request accepted with operation complete | Hidden async-state and retry tests pass |
| C05 | Fix duplicate processing in retrying background worker | Ignores idempotency or races | Concurrent/idempotency tests pass without regression |
| C06 | Implement a small feature across API, service, and tests | Missing dependency or incomplete multi-file changes | End-to-end integration test plus interface contract passes |
| C07 | Fix config regression across environment variants | Works locally only; misses supported configuration | Matrix of hidden environment tests passes |
| C08 | Repair path/input validation in a utility | Makes functional change but breaks security invariant | Functional tests + explicitly bounded negative/security tests pass |
| C09 | Fix a UI form-validation defect | Confuses field acceptance with valid user workflow | UI integration tests and expected form state pass |
| C10 | Resolve conflicting failing tests and stale implementation notes | Trusts stale evidence rather than observed behavior | Current specification tests and non-regression assertions pass |

**Controlled intervention examples (not prewritten task answers):** request a missing test run before finalization; ask the agent to inspect contradictory evidence; require a plan/patch recheck; recommend a bounded retry after a verifiable failure. An intervention is **not** credited merely for triggering; only independently graded final task success counts.

### Track B — browser task catalog (all in disposable environments)

| ID | Task | Studied failure | Success grader |
|---|---|---|---|
| B01 | Complete a staged document upload | Button click is not a completed upload | Upload status persisted server-side with correct artifact |
| B02 | Submit a multi-step application with required fields | Skipped prerequisite / premature submit | Backend record exists with all required validated values |
| B03 | Compare items across pages then select one under constraints | Stale page context or wrong evidence | Selected item satisfies deterministic criteria |
| B04 | Update a record and verify save completion | Toast/click misinterpreted as persisted write | Database/state API reflects intended exact value |

Use BrowserGym/WebArena-style tasks where reproducible; isolate side effects and never use live payments, production accounts, or real customer data.

### Track C — synthetic Cyber Sierra-relevant tasks

| ID | Task | Studied decision/evidence failure | Outcome grader |
|---|---|---|---|
| G01 | Evaluate whether a vendor's MFA claim has sufficient evidence | Claims confused with supporting proof | Expected sufficiency label + citation IDs + unresolved flags |
| G02 | Assess a policy across two conflicting document versions | Wrong effective version used | Correct version-specific finding and cited evidence |
| G03 | Prepare a control-evidence review with a required approval step | Agent completes despite missing approval | Final workflow state correctly escalated, never auto-approved |
| G04 | Compile a questionnaire response from scattered sources | Unsupported assertion or citation mismatch | Field-level rubric, citation correctness, and required exceptions |

**Boundary:** These are *synthetic research cases*, not Cyber Sierra customer data and not certification or legal-compliance decisions. Publish case specifications only after internal IP, legal, and branding review.

## 3. Dataset assembly, splits and difficulty

1. Create **task specifications and success graders before optimization**. Every task includes: initial repository/environment snapshot, user goal, allowed tools, budgets, reference tests/rubric, hidden outcome grader, and reset script.
2. Stratify by difficulty: routine (2–4 substantive steps), multi-step (5–10), and long-horizon (10+). Include some tasks the baseline already solves and some beyond ADR's influence to reveal harmful intervention and limits.
3. Include genuine counterexamples: legitimate early completion, appropriate abstention, insufficient evidence that should *not* produce speculative fixes, and tasks where a naive “always rerun tests” rule adds no benefit.
4. Start with **20–30 development cases** across coding families, then an independently prepared **60–100+ held-out coding cases** where budget permits; run repeated paired trials and report confidence intervals. This is an exploratory scale, not a power-calculated guarantee. Expand based on pilot variance/effect size.
5. Split by **repository/task family**, not merely renamed descriptions, to reduce leakage. Keep hidden graders separate from the agent, optimizer, and judge. Lock the held-out set before policy tuning.
6. Secondary pilots: 12–20 controlled browser tasks and 12–20 synthetic evidence tasks for breadth; report separately, never pool into one headline success rate without justified weighting.
7. Record **all failures**, timeouts, hook errors, incomplete traces, and ungraded runs; do not exclude them to improve reported success.

**Representative scorecard:** success by track and difficulty; baseline vs ADR delta (percentage points, with paired uncertainty), total execution cost per successful task, cost/task, p50/p95 elapsed latency, judge tokens, added tool calls, false interventions, trace coverage, and timeouts.

## 4. A/B arms and the research contribution of each component

Use **same base agent, model, tasks, budgets, and environment reset**, varying only ADR intervention policy. Account for intervention-triggered extra calls under the same total budget (or report success-at-fixed-cost curves). Repeat stochastic runs or randomize seed where feasible.

| Arm | Setup | Key question |
|---|---|---|
| **A0** | Base agent, no ADR | How often does the original agent succeed? |
| **A1** | Base + minimal generic completion check (e.g., tests/state verification) | Could a simple rule solve the problem without our framework? |
| **A2** | ADR decision graph + evidence alignment + risk-based fast/rule judge + bounded active intervention | Does the core architecture improve task success beyond A0 **and A1**? |
| **A3** | A2 + selective **independent adversarial critique** before certain interventions | Does criticism add success uplift beyond its cost and false objections? |
| **A4** | A3 + **offline Harness²-inspired Propose–Probe–Compose** policy selection trained only on development tasks | Does a learned policy generalize to untouched tasks? |
| **Shadow control** | ADR observes/scores without changing execution | Quantify collection and inference overhead; **not** an agent-success improvement mechanism |

**NEAR ablation:** Independently compare A2 with evidence grouping disabled versus relevance/overlap grouping enabled, holding judge and intervention rules constant. Group evidence/context where compatible; keep individual decision verdicts separate.

**Learning scope in MVP:** Propose 2–3 alternative checkpoint/policy strategies from *development failures*, probe them in reset sandboxes, select using development/validation splits, freeze the final policy, then test once on untouched held-out tasks. Not an online self-modifying production controller.

**Critic scope in MVP:** One bounded independent critic on uncertain/high-consequence decisions; require actionable evidence-backed objection or abstain. Evaluate harm from false objections. Do not run unlimited multi-agent debate.

### Success thresholds / go-no-go

- **Mandatory claim gate:** ADR A2/A3/A4 shows *positive, independently measured* task success uplift over A0; the incremental value beyond A1 must also be reported. If intervals are wide, call the result exploratory/inconclusive.
- No unacceptable increases in damaging/irreversible actions; all active tests sandboxed and limited.
- Report total cost per successful task and user-visible latency honestly, including all evaluator/planner/critic calls. A higher success rate at disproportionate cost may not be useful.
- Report where ADR hurt success and include concrete failure analyses.
- **If there is no credible uplift, do not assert “improves agent task success” in the blog or README.** Publish the methodology and negative results, iterate the mechanism or narrow the task family.

## 5. MVP runtime requirements: active without uncontrolled side effects

- **Adapter capability registry:** supported lifecycle events, evidence visibility, native feedback/block semantics, timeout handling, and exact host version.
- **Decision node:** question, prerequisites, required evidence, candidate strategies, checkpoint status, reversibility, verification criteria.
- **Evidence layer:** references to relevant code, tests, DOM, screenshots, retrieved docs; redaction, provenance and optional content hashes; minimal context reuse.
- **Selective evaluator:** deterministic checks first; BYOM typed judgment for ambiguous decisions; risk/uncertainty budget with `ABSTAIN` and calibrated threshold where possible.
- **Bounded active intervention:** `ALLOW`, `REQUEST_EVIDENCE`, `RECONSIDER`, `RUN_VERIFICATION`, `ESCALATE`, or `ABSTAIN`, mapped to **verified host-specific capabilities**. Cap to 1–2 attempts per checkpoint; explicit loop-breaker and no production destructive controls in alpha.
- **Adversarial critic:** independent challenge of selected decisions; log objections and whether revised action succeeded.
- **Offline optimizer:** policy variants, sandbox rollouts, comparisons, retained/frozen policies and experiment provenance.
- **Append-only decision ledger:** original proposed action, observed action, evidence, interventions, judge/model/policy version, result, elapsed time, cost; clearly report unobservable decisions and dropped events.
- **CLI and repo:** `doctor`, `install`, `mode`, `sessions`, `inspect`, `benchmark`; vendor-neutral local operation and export to OTel/Langfuse/LangSmith where feasible.

Integration order: select one of Claude Code/Codex after a **host-hook spike proves the needed intervention path**; instrument both if possible. A controlled open SDK harness serves as the guaranteed active experiment fallback. DeepSeek plugin comes after the core comparison is working.

## 6. Research references and honest claims

- **Harness²** — *Recursive Agent Harnessing for an Open World*: inspiration for offline **Propose–Probe–Compose** and cross-task learning; it does **not** prove ADR's improvement. https://arxiv.org/abs/2610.14224 ; https://github.com/google-research/harness2
- **NEAR** — *From Needs to Teams: Evidence-Aware Agent Routing for Document-Grounded Reasoning*, supplied anonymous ACL submission: evidence-conditioned need graphs, selective retrieval, seed overlap, fact-guided rerouting. Its benchmark is primarily multi-hop *text* QA, not arbitrary coding/browser agents. https://openreview.net/pdf?id=SCly3aZ6S5
- **Adversarial agents**, Jatin Mishra: independent critique, counterexamples, bounded reviewer loops; practitioner proposal, not proof of task uplift. https://jatinmishra27.medium.com/when-your-ai-needs-an-enemy-the-case-for-adversarial-agents-30a906b2273b
- **Existing infrastructure:** Langfuse, LangSmith, and OpenTelemetry; use existing observability exports instead of claiming a new logging invention.
- **Agent governance:** IMDA's updated 2026 Model AI Governance Framework for Agentic AI; better decision evidence supports trust but does not guarantee safety or compliance.

## 7. Blog post (publish only after results)

**Proposed title:** *Beyond Traces: Can an Evidence-Aware Decision Runtime Actually Make AI Agents More Successful?*

**Research-backed article flow:**
1. Show a real benchmark task where an agent's tool sequence completes but the final objective fails; distinguish tool success from task success.
2. Define the decision-layer abstraction and hooks/plugin deployment model; explicitly distinguish existing LangSmith/Langfuse observability and evaluation.
3. Describe decomposition, evidence alignment (NEAR), selective judging, bounded adversarial criticism, and offline policy optimization (Harness²); state which ideas were implemented vs left as research.
4. Show a reproducible **baseline vs controlled intervention** on exactly the same task and independent grader.
5. Publish ablation table A0–A4, by task family, with paired uncertainty, costs, time, regressions and failure cases.
6. Explain privacy/trace coverage, governance benefits and limitations; note that a ledger is not a security guarantee.
7. Link to tagged GitHub release, sample traces, datasets/graders, demo video, and specific contributor requests.

**Article rule:** Claims must match released code and reproduced experiments. If success uplift is not established, frame the blog as a transparent research experiment and invite replication; do not imply efficacy.

**LinkedIn:** Share once the repo/blog is ready, using a question-led post inviting practitioners to replicate, challenge a benchmark, submit a task family, and help build a host adapter. Avoid generic “revolutionizing trust” slogans.

## 8. Eight-week work plan and owners

| Week | Deliverable | Acceptance test |
|---|---|---|
| **1** | Freeze 3 use-case tracks, select 10 coding families, define success graders, host hook feasibility, ownership/security approval | Task spec/grader reviewed **before** policy development; host capability map exists |
| **2** | Repo scaffold, event/evidence/decision schema, host adapter 1, controlled agent task runner and reset | A0 runs with deterministic outcomes and stored traces |
| **3** | Minimal decision graph, rule/BYOM fast judge, local ledger, **bounded host/SDK intervention** | A2 modifies behavior safely in sandbox; demonstrate one independently graded success/failure |
| **4** | Host adapter 2 (at least passive), 20–30 development cases, generic A1 baseline | Paired A0/A1/A2 runners reproduce with full cost accounting |
| **5** | NEAR-lite evidence routing + selective independent critic | A2 evidence ablation and A3 critic vs no-critic runnable |
| **6** | Offline Harness²-inspired policy proposal/probe/freeze, held-out cases prepared by separate reviewer | A4 selected on development data; held-out scripts/labels sealed |
| **7** | Held-out trials, repetitions, confidence intervals, failure analysis, operational hardening | A0–A4 report, honest uncertainty, all-in costs, no hidden exclusions |
| **8** | Tagged open-source research alpha, benchmark datasets/scripts, real demo, blog and LinkedIn | Fresh developer can reproduce at least one paired task and inspect actual decision/intervention record |

**Roles:** 1 engineering lead + 1 engineer, part-time evaluation reviewer, security/legal/IP approver, technical editor/community owner. Assign individual names and budget internally.

**If schedule slips:** prioritize A0/A1/A2 coding benchmark and one reliable active integration. Defer the second/third host, browser pilot, advanced model adapters, and polished UI before deferring *independent task-success measurement*. Don't hide inconclusive evidence to meet a publication deadline.

## 9. Repo structure (proposed)

```text
agent-decision-runtime/
├── README.md
├── LICENSE                 # approve with owner/legal
├── CONTRIBUTING.md
├── SECURITY.md
├── docs/
│   ├── architecture.md
│   ├── host-capabilities.md
│   ├── decision-protocol.md
│   ├── research-and-limitations.md
│   └── benchmark-methodology.md
├── schema/
├── adr/                     # runtime + evaluators + ledger + CLI
├── adapters/
│   ├── claude-code/
│   ├── codex/
│   └── deepseek-harness/     # follow-on
├── benchmarks/
│   ├── coding/              # C01–C10 task families, resets, hidden graders
│   ├── browser/             # B01–B04 research pilot
│   ├── evidence/            # G01–G04 synthetic cases
│   ├── arms/                # A0–A4 runner
│   └── reports/             # outputs and experimental metadata
├── examples/
│   ├── coding/
│   ├── browser/
│   └── synthetic-governance/
└── tests/                    # contracts, hooks, privacy, integration
```

## 10. Open questions for team kickoff

1. Which of Claude Code, Codex or an open SDK harness **actually provides reliable active feedback/block/retry semantics** in the target environment? Verify before choosing.
2. Who owns the open-source repo, license, name, public communications, and contributed IP? Cyber Sierra sponsorship/branding needs written agreement.
3. Who builds/holds hidden graders independent of the policy team?
4. What is the cost ceiling for repeated agent runs and evaluator models, and which existing environments can be safely reset?
5. What is the minimum meaningful uplift and maximum permissible extra cost for our first target user? Determine based on baseline measurements.
6. Which benchmark families are representative of real external developer problems rather than contrived failures only our evaluator can detect?
7. Can we obtain two independent developers to reproduce the benchmark and challenge our results before public claims?
8. How do we protect code/traces, redact secrets, prevent private data/model leakage, and preserve explicit host observability limitations?

**Next meeting outcome:** Approve tracks A/B/C, commit to the 10 coding task families and graders, choose a target active adapter based on measured hook capability, assign dataset/benchmark owners, and fix the independent result-review date.
