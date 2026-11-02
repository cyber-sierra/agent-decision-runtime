# ADR build plan: M0–M2 and M5 in detail, M3, M4 and M6 as a roadmap

**Build order (2026-10-26):** M0 → M1 → M5 → M2 → M3 → M4 → M6. The learning loop comes before the model tiers. Milestone labels keep their numbers so references in the code and the design doc stay valid.

## Revision, proposed 2026-10-30: cover every claim, not a few templates (for review)

**Why.** ADR's aim is to cover as many failures as possible: break the user's request into claims that cover all of it, challenge them, verify each with the deterministic checks, the decision models (Jev, OpenAI Decisions) or the judge, record every decision, and learn from what the judges and the hidden tests say. The pieces exist, but the slice we run is much narrower:

| The aim | Built | Used so far |
|---|---|---|
| Claims that cover the whole request | The LLM decomposer adds request-specific claims beside the templates | Never on in an eval: `configure_workspace` sets the level and tiers, not a decomposer. Every run so far had only the 2–3 template claims of its task type. Nothing measures whether the claims cover the request |
| An adversarial check on the claims | The critic is designed (design doc, "Adversarial critic") | Configured only, never run; scheduled for M4 |
| Each claim checked by a model when no deterministic check can settle it | T2 and T3 work live; the router climbs T0 → T3 | The decomposer may only pick deterministic checks (`DECOMPOSER_KINDS`). The models settle one kind, `evidence_validity`, which isn't required, and only advise until calibrated |
| A decision at every step | Every hook event is recorded: the request, each tool call before and after, each stop | Per tool call. Claude Code has no hook per model turn |
| Learning from judges and outcomes | The M5 loop: mine, propose, try, keep | Learns only from hidden-test outcomes, and may change only gate rules and templates |
| The user picks the models | `/adr:setup` asks for the T2 model, decomposer, judge and level | Nothing prompts for it: until a user runs it, ADR runs deterministic checks only, every model role off |

**Model roles are the user's choice.** The decomposer, T2 backend (Jev, OpenAI Decisions or an LLM), judge and critic are all picked in `/adr:setup`. The choices in this section are only for our own runs: Sonnet 5.5 for the decomposer and critic, OpenAI Decisions for T2.

**Calibration changes from per-claim labels to run outcomes.** A model verdict still only advises until it is shown to be trustworthy. What changes is what "trustworthy" is measured on. Claims are ADR's means to a better outcome, not the outcome, and the benchmarks already label every run's outcome. So instead of labelling each claim by hand, we calibrate the decision ADR actually makes, "the agent is done", against the hidden tests:
- **The bar:** when ADR lets the agent stop because every required claim is supported, the hidden tests pass at least 95% of the time (the 95% interval's lower bound), per (model, version) settling those claims.
- **Finer labels for free:** SWE-bench graders list the fail-to-pass tests (the fix works) and the pass-to-pass tests (nothing else broke), giving separate outcome labels for `outcome` and `preserved_behavior` claims (to confirm against the pinned grader's output).
- **Which claim or model was wrong** when a run fails with every claim supported is the learning loop's job (R6), not a precondition.
- No hand labelling is needed. `adr label` stays for spot audits.

**What stays.** The held-out freeze; advise-only until calibrated; the risk gate frozen against the proposer; adoption as a human decision; the M5 code (miner, regression suite, proposer, trial, keep, cycle), which gains signals rather than being replaced.

### R1. The decomposer in every eval
- New arms with request claims: `gate+d`, `gate+d+t2`, `gate+d+t2t3` (and `advise+...`), plus the same with the critic (R2). The decomposer model comes from the project config, like the tiers, and its claims and cost are in each result.
- Measure: claims per run by kind, decomposer cost and latency, claims dropped by validation.
- **Status (2026-10-30): built.**
  - **Arms:** `advise+d`, `gate+d`, `advise+d+t2`, `gate+d+t2`, `advise+d+t2t3`, `gate+d+t2t3`. The decomposer comes from the project config (`adr setup --decomposer-model`), and an arm with "d" refuses to run without one.
  - **Recorded per result:** claims by source and kind (`policy`, `request`, `agent`), the decomposer's latency and cost, the checks and claims it proposed that failed validation, and why it added nothing when it failed. Its cost is also in the run's ADR cost and counts against the cost cap.
  - **Summary:** a "Claims per arm" table with median template, request and agent claims, decomposer latency and cost, drops and fallbacks.
  - Not yet run live.

### R2. Vetting the claims: a relevance check and the critic, right after the claims are made
- **Relevance check, per claim:** the T2 decision model gets one yes/no question for each decomposer claim, "does the request require this?" (about 0.3 seconds and a fraction of a cent each). A "no" keeps the claim as advice only, so an invented requirement can't block. This asks whether a claim belongs to the request, not whether it holds in the code. It can err both ways: keep an invented claim (a false block now needs the decomposer and this check to both be wrong) or demote a real one (lost coverage). Both show up in the outcomes: an invented claim blocks on runs the hidden tests pass, and a demoted real one appears in coverage misses (R3).
- **At task start,** the critic reviews the claim set against the request: requirements no claim covers, claims that don't follow from the request, claims that contradict or don't connect to each other. Missing claims are added with source `critic`; the rest become objections.
- **At completion,** it challenges high-risk claims the router marked supported, as designed: at most three objections per claim, each with a check or an evidence pointer, settled by running the check, one round, no debate.
- Its objections are settled by checks, so it needs no calibration to be useful. Valid objections feed the miner and the regression suite (as in the design doc). Measure: objection precision (share whose check refuted the claim), claims added per run, and paired outcomes with the critic on and off.
- It is a separate model role in `/adr:setup`, ideally from a different family than the agent.
- **Status (2026-10-30): built.**
  - **Relevance check:** with a T2 model configured, each new top-level required claim (the decomposer's or the critic's) gets one T2 question against the request alone; a "no" demotes it and its sub-claims to advisory. Recorded as a `relevance` check. Without T2, new claims go unvetted.
  - **Critic review** (`adr/critic/`, prompt `critic-1`) at task start: missing claims validated exactly like the decomposer's (catalog checks only, source `critic`), and coherence issues recorded as objections on a claim or on the set.
  - **Critic challenge,** once per run, when ADR would let the agent stop: up to three objections per supported high-risk leaf claim, each with one catalog check. Each objection becomes a claim beside its target (same parent, required-ness and risk, source `critic`), so it is settled at every later stop like any other claim and blocks if its check refutes it. Objection precision comes from those claims' final statuses.
  - **Eval:** `+c` arms (`gate+d+c`, `gate+d+c+t2`, and so on); results count relevance demotions, critic issues and objections; the claims table shows them per arm.
  - Not yet run live. A failing critic call never stops a run; the record says why.

### R3. Coverage and coherence as metrics
- **Model-judged, per run:** the claim set's coverage of the request (the requirements left uncovered) and its coherence (contradictions, orphan claims, missing parent links). The critic produces this at task start (R2); a decision model can answer "is this requirement covered?" per requirement once they are listed.
- **Objective, from outcomes:** a run where every required claim was supported but the hidden tests failed is a coverage miss, a requirement no claim captured (or a wrong verdict, which R6 separates). Its rate, per arm, is the ground-truth coverage number, and it scores the model-judged coverage above.
- Reported per arm in every eval summary beside success, false interventions and cost.
- **Status (2026-10-30): built.**
  - **Per run:** `all_required_supported`, read from each claim's latest row, so a claim the relevance check demoted no longer counts as required.
  - **Summary, "Coverage" table per arm:** runs where every required claim was supported, coverage misses among them, done precision (the share of those runs whose hidden tests passed, the quantity R5 calibrates), and how many misses the critic had flagged with claims, issues or objections.
  - **Miner:** a `coverage_miss` pattern keyed by task type (`bugfix/coverage`), pointing at that task type's required claims, with a proposer goal to add or tighten a template. Patterns on the decomposer's and critic's own claims now name those roles instead of a template that doesn't exist.
  - The model-judged side is the critic's review (R2); a per-requirement decision-model coverage check is not built.

### R4. Request claims checked by the models
- The decomposer may pick `decide` and `judge` checks for its claims, with evidence selectors (request, diff, test output, test source).
- **Whether a decomposer claim can block** is decided from measurement, not by waiting for calibration:
  - Decomposer claims that pass the relevance check (R2) are required, and in the eval they block at gate from day one, so the `gate+d` arms measure the false blocks they cause: blocks on runs whose hidden tests passed, per claim source (template, decomposer, critic).
  - For gate users, decomposer claims block once that measured false-block rate is inside the trial's false-intervention bound; until then they advise. The shipped default level is `advise`, so this only affects users who opted into `gate`.
- Separately, a model's verdict that a claim *holds* still only advises until that model is calibrated (R5). A required claim whose remaining checks are all uncalibrated model checks is not a gap: it advises and never blocks.
- The router's thresholds grow from `evidence_validity` to every kind: `outcome`, `preserved_behavior`, `state`, `scope`, `assumption`.
- **Status (2026-10-30): built.**
  - **Decomposer and critic review** may pick `decide` and `judge`, with evidence selectors listed in their prompt; the prompt says to use them only where no deterministic check can settle the claim. The critic's objections stay deterministic only: they are settled by facts.
  - **Completion:** a required claim whose unsatisfied leaves are all model-only checks with no calibrated verdict (or no model configured) is advisory: the stop gets advice naming it, never a block. A calibrated verdict settles it like any other claim; a deterministic check still open keeps it a gap.
  - **Policy v8** (parent 7) lists thresholds for every claim kind at the M2 bar (0.95 supported, 0.80 refuted). They take effect only with a calibration.

### R5. Calibration on run outcomes (the main line)
Model verdicts can block only once calibrated, so outcome-labelled runs are the bottleneck. Sources, cheapest first:
1. **Our own runs** (built): every eval run's hidden-test result, and the fail-to-pass / pass-to-pass split where the grader gives it.
2. **Published SWE-bench Pro trajectories, dev repos only** (new): a converter from SWE-Agent trajectories to ADR events, so published runs of five models replay through ADR with the decomposer, the critic and the T2 backends, labelled by their published result. Thousands of judged, labelled runs without agent runs, and how often ADR would have flagged each model's failures and passes. Source: `tarsur385/swebench-pro-top5-trajectories` (about 840 MB); Scale's repo has per-task runs for other models. Held-out repos are never replayed.
- Each backend a user can pick needs its own calibration; replaying these runs through a new backend costs cents. Jev's data terms must allow sending packets before Jev is calibrated on them.
- Exit: per (model, version), the "done" decision clears the bar above, or that model stays advise-only.
- **Status (2026-10-30): built for our own runs.** `adr calibrate --runs RESULTS...` (in `adr/verify/labelling.py`, `calibrate_on_outcomes`), per (model, prompt version), at each claim's last verdict:
  - **Done:** runs where every required claim counts as supported, the model's claims only if its score clears the kind's supported threshold; the share whose hidden tests passed must clear 0.95 at its Wilson lower bound to let it settle "supported".
  - **Refuted:** runs where it scored a required claim at or below one minus the refuted threshold; the share whose hidden tests failed must clear the same bar to let it settle "refuted".
  - Entries use method `outcome`: the score as is, so the router applies exactly the rule the bar was measured with. One entry per claim kind the model checked, sharing the run-level numbers. They override label-based entries for the same model, version and kind.
  - **What the bar costs:** about 73 right decisions in a row to enable a direction; one wrong one among 81 keeps it off, and it takes about 120 right ones to absorb it.
  - **Not built:** the SWE-Agent trajectory converter (source 2), and the fail-to-pass / pass-to-pass split, which needs the grader's per-test output.

### R6. Learning from judges, critic and coverage, in Harness²'s fuller scope
- New miner patterns: every claim supported but the hidden tests failed (a coverage miss or a wrong verdict, split by whether the critic or a later check found the gap); a model said refuted and the run passed anyway; valid critic objections; kinds the models mostly abstain on.
- What the proposer may change grows from gate rules and templates to: evidence selectors and judge questions per claim kind, the decomposer's and critic's limits and guidance, and the feedback text the agent gets. The guidance and feedback text move from code into the policy file, so the learner still changes only the policy.
- Still out of the learner's reach: the risk gate (as in 5.3), the 0.95 bar and calibration itself.
- The trial is unchanged: regression suite, tuning, validation, then a person keeps or rejects.
- **Status (2026-10-30): built.**
  - **Miner patterns:** `model_supported_but_failed` and `model_refuted_but_passed` (a T2 or T3 model's last verdict on a required claim, read as supported at 0.6 or more and refuted at 0.4 or less, against the hidden tests), `model_abstained`, and `critic_objection_upheld` (keyed by the claim the objection targeted). `coverage_miss` came with R3.
  - **Into the policy (v9):** `decomposer.guidance` and a `critic` section (`guidance`, `max_objections`), appended to those models' instructions. The proposer's instructions name what it may tune: check questions and evidence, `do` text, both guidance fields.
  - **Guard:** a candidate may not lower or remove a router threshold.
  - **Left in code:** the fixed framing of ADR's feedback ("Claim: … Gap: … Do: …"); the part that varies, each claim's `do` text, was already policy.

### R7. First-run setup in the plugin
- When a project has no ADR config, the session-start message asks the user to run `/adr:setup`, so they pick their models before the first task rather than running with every model role off.
- `/adr:setup` adds the critic as a role, and stops saying it stays off until M4.
- **Status (2026-10-30): built.** With no `.adr/adr.yaml`, the session-start message says ADR is running deterministic checks only and asks the user to run `/adr:setup` to choose the decomposer, critic, decision model and judge; once a config exists the plain message returns. `/adr:setup` asks its four questions in one call (the tool's limit) and the critic in a second, suggesting the judge's model, and passes `--critic-model`. Its closing note now points at `adr calibrate --runs`.

### R8. Per-turn records (built 2026-11-01)
- Each Claude Code hook payload names the session's transcript. Reading the assistant's turns from it at each hook would record what the agent said at every step, so its claims ("this fixes X") are reconciled as they're made, not only at the stop. Lower priority than R1–R7.
- *Status:* at every hook the daemon reads the transcript's new complete lines (`ClaudeCodeAdapter.turns`), records each assistant message as a turn (`turns` table, redacted), and matches it against the required claims; each turn keeps the claims it asserted and their status at that moment. `adr report` lists claims asserted before they were shown. Turns are recorded only: they never change a claim's status or block. Not yet used by the miner.

### R9. Guiding the agent to success: failure modes and diagnosis (proposed 2026-10-31)
**Why.** ADR should do more than catch a premature "done". It breaks the task into claims, including the ways this task can go wrong; the critic catches what the claims missed; the decision models judge each claim; when one isn't met, the agent hears what must change; and a failure that recurs across runs changes the policy (Harness²). R1–R7 built most of that chain. Three links are thin or missing: claims come from what the request asks, not from how the task can fail; feedback says that a claim isn't shown but never why; and the miner can't see a failure recur across tasks once claims are task-specific.

**R9.1 Failure-mode claims, generated per task.**
- The decomposer produces two kinds of claims for each request: requirement claims (what must be true for it to be done, as now) and failure-mode claims (the specific ways this task could go wrong, each with a check that would show it didn't). For pagination, "exact-multiple and empty result counts give no extra or missing page"; for an upload fix, "the proof test asserts the upload completed, not just that it was accepted"; for a pentest, "the data came from the target's database, not an error page or a cache".
- The critic's review adds failure modes the decomposer missed.
- The policy holds a short list of failure-mode categories (boundaries, regressions, a proof test that tests the wrong thing, unverified impact, out of scope, and so on) as prompts the decomposer turns into concrete claims for the task or skips. It is not a list of claims, and the learning loop grows it (R9.3).
- Each failure-mode claim carries a label: a category from the list, or a new one the decomposer or critic proposes.

**R9.2 Evidence-backed diagnosis in the feedback.**
- Today a block says the claim, the gap and a fixed `do` line. When a judge or critic has found why a claim fails, such as "the test asserts the upload was accepted, not completed", that reason reaches the agent: only when it cites evidence the agent can check itself (a file, an output line), and labelled as advice, not an instruction. Feedback otherwise stays template-built.
- Whether diagnoses help is measured like R5: runs where one was given, against whether the hidden tests then passed. Diagnoses that mislead show up in the learning loop, and their source can be turned off.
- Limit: a precise diagnosis can turn "nearly right" into success, and some "couldn't do it" into "nearly right"; it can't give the agent a skill it lacks.

**R9.3 A failure-mode view in the miner.**
- Template claims repeat across runs, so the miner sees them recur; the decomposer's claims are unique to each task, so today they can only be grouped by check kind (`bugfix/state/decomposed:file_contains`), which hides what they guard against. The failure-mode label is what repeats across tasks.
- The miner groups by (domain, failure-mode label) and reports four patterns, each pointing the proposer at a systemic change:
  - **missed:** a coverage miss whose hidden-test failure fits a mode no claim covered (fix: decomposer guidance or a template for that task type);
  - **caught:** claims of that mode refuted and then fixed by the agent (evidence to keep them);
  - **false alarm:** claims of that mode blocking runs the hidden tests passed (fix: loosen or rephrase);
  - **emerging:** a new label proposed repeatedly (fix: promote it into the policy's list).
- This makes instance versus systemic explicit: a failure seen once gets feedback in that run; one that recurs across runs, by label, is what Harness² changes.

**Measure.** Failure-mode claims per run by label; how often each mode is caught, missed or a false alarm; and, with R9.2, the success rate after a diagnosis against after a plain block.

**Status (2026-10-31): built, not yet run live.**
- **R9.1:** claims carry an optional `failure_mode` label. The decomposer and the critic's review propose failure-mode claims for each task, labelled from policy v10's ten categories (prompts, not claims) or with a new snake_case label; a labelled claim keys as `<task type>/<kind>/mode:<label>`. The critic sees which modes are covered.
- **R9.3:** every existing miner pattern counts per mode through that key. New patterns `mode_caught`, `mode_absent_in_miss` and `mode_emerging`, each with a proposer goal. `mode_absent_in_miss` is a correlation: matching a failed hidden test to a mode is not built.
- **R9.2:** the judge's reason and the labels of the evidence it cited travel with its verdict instead of inside the verdict's reason. When it refuted a claim with citations, the block (between Gap and Do) and the advisory note for model-only claims carry "Why, per the judge (advice; it cites …): …". T2 gives no reason, so no diagnosis. Each eval result counts its diagnoses; whether they help is measured once runs exist.

### R10. Template claims exist only where their evidence can (built 2026-11-01)
**Why.** A live browser task (no code, no test suite) was blocked three times on "no test run was seen after your last change": the `feature` template claimed a change that was never made. Writing a template set per domain doesn't scale, and a claim whose evidence can't exist only produces false alarms.

**What.** A template carries `applies_when`, conditions on the run or workdir (`git_history`, `test_suite`, `files_changed`), never on the domain. Until every one holds the claim is not required; the runtime brings it in (and records a check, tier `applicability`, saying why) once they do. A condition is ruled out only on positive evidence: an unknown workdir can't rule out a suite. The shipped policy (v12) keeps only the code invariants (tests pass after the change, the failure reproduced then passed, no test disabled), each gated, and drops the two model-checked templates; everything task-specific comes from the decomposer, which picks from the check catalog. Supporting browsing or pentest means adding check kinds and evidence, not templates. A candidate policy may not add conditions to a template (that would switch a check off).

**Limits.** An agent that edits nothing is not held to the tests, so "did it do the task" rests on the decomposer's claims, which only advise until their models are calibrated. `files_changed` reads the working tree with git only at the stop; before that, a change made by a script the log can't see isn't counted.

### Order and what it replaces
- R1 → R2 → R3 → R4 → R5 → R6, with R7 alongside R1 (small) and R8 after. R5's converter can start beside R1. R9 builds on R1–R7 (all built): R9.1 first, since R9.3 needs its labels, then R9.3 and R9.2.
- The critic moves from M4 to here. M4 keeps pentest, browsing and the SDK adapter.
- M5's remaining step (5.8, the learned-policy arm and memo) is folded in: the memo reports R1–R6 as well.
- M2's exit gate changes its precision bar from "per claim kind, on held-apart labels" to the run-outcome bar above; 2.6's hand labelling becomes optional audits.
- The 1-seed check running now (deterministic gate only, plus a `gate+t2` arm) is the baseline R1–R6 are measured against.

### Cost and risk
- Per run: one decomposer call, one T2 relevance question per decomposer claim, one critic call at start and one at completion on high-risk runs, one T2 call per model-checked claim (fractions of a cent), and the judge only where T2 abstains, all under the per-run cost cap.
- More claims and objections mean more advice, and the agent may spend turns on it. Advice volume and its effect on success and time are measured per arm.
- Calibrating the "done" decision as a whole can hide a model that is good on one claim kind and poor on another. The per-kind miner patterns (R6) are how that shows up; if it does, the bar can be split per kind for that model.
- Model-judged coverage is itself a model's opinion; it is trusted only as far as it agrees with the outcome-based coverage miss rate.
- The converter is real work: SWE-Agent's edit and submit commands must map onto ADR's actions and test runs. It is checked against hand-read trajectories before its runs are used.

### Decisions needed
1. ~~The decomposer's model.~~ *Decided 2026-10-30:* every model role is the user's choice in `/adr:setup`; our runs use Sonnet 5.5 for the decomposer and critic, and OpenAI Decisions for T2.
2. ~~Hand labelling.~~ *Decided 2026-10-30:* not needed; calibration uses run outcomes.
3. ~~Whether decomposer claims may block.~~ *Decided 2026-10-30:* yes, after the relevance check (R2). They block in the eval from day one, and for gate users once their measured false-block rate is inside the trial's bound (R4).
4. The 840 MB download for R5's second source.

## Context

`docs/03-system-design.md` sets out the Agent Decision Runtime (ADR): a local Python daemon that sits beside an agent harness. It turns hook events into claims, settles them with the cheapest reliable check, and returns allow, advise, block or ask-human. Every verdict is written to a replayable decision record. The repo is currently empty apart from `LICENSE` (Apache-2.0) and `docs/`, so this is a greenfield build.

The design says M1 should be "the smallest useful slice: a completion gate with deterministic checks only." The plan therefore aims to reach that slice quickly, running end to end in Claude Code, and to build every contract the later milestones need without building those milestones early.

Locked decisions honoured throughout:
- Claude Code is the first adapter.
- Advise is the default level; gate is opt-in.
- ADR fails open.
- ADR runs only allow-listed read-only commands itself.
- `adapters/` imports only `core/`.

---

## M0: Foundations and spike

### 0.1 Repo scaffold
- `pyproject.toml` (uv, Python 3.12, hatchling). Dependencies: `pydantic>=2`, `httpx`, `pyyaml`, `typer`, `uvicorn` + `starlette` (or `aiohttp`) on a Unix socket, `opentelemetry-sdk` (optional extra). Dev dependencies: `pytest`, `pytest-asyncio`, `ruff`, `mypy`, `import-linter`.
- Package layout exactly as in the design's Implementation section: `adr/{core,gate,claims,verify,critic,intervene,record,policy,adapters,eval}` plus `cli.py`. Folders not built yet get an empty `__init__.py` only.
- `.gitignore` covers `.adr/`. Add `README.md` (short) and `CONTRIBUTING.md` (dev loop).
- CI (GitHub Actions): ruff, mypy, pytest, and an import-linter contract that `adr.adapters.*` may import only `adr.core`.

### 0.2 Core contracts (`adr/core/`)
- `events.py`: `DecisionEvent`, `TaskContext`, `Action` (with `side_effect_class: read_only | local_write | external`), `ActionResult`, `Checkpoint`, `Capability`.
- `verdict.py`: `Verdict`, `CheckSpec`.
- `claims.py` (in core, so adapters and the replay adapter can share it): `Claim`, `ClaimKind`, `EvidenceRef`, `VerifierInfo`.
- `session.py`: `RunState` (run_id, budget spent, block counters, effective capability, pinned policy and config hash).
- `capability.py`: `effective_level(harness_supported, user_choice)` and `downgrade(verdict, level)`. Implement this first because principle 7 depends on it.
- Unit tests for every model's round-trip and for the downgrade matrix (block becomes advise, ask_human becomes advise, observe records would-have-blocked).

### 0.3 Decision record skeleton (`adr/record/`)
- `store.py`: SQLite schema for every table in the design (`runs`, `events`, `claims`, `claim_edges`, `evidence`, `checks`, `objections`, `verdicts`, `policy_versions`), created through simple numbered SQL migrations. Writes are append-only, and claim status history is kept as rows.
- `artifacts.py`: a content-addressed store under `.adr/artifacts/<sha256[:2]>/<sha256>`.
- `redact.py`: regex-based secret redaction (common key formats plus configured patterns), applied before every write.

### 0.4 Daemon and CLI skeleton
- `adr serve`: an async server on `.adr/adr.sock` with endpoints `POST /event` (returns a `Verdict`), `GET /status/{run_id}` and `GET /health`.
- `adr hook <checkpoint>`: reads the harness payload from stdin and calls the adapter, which posts to the daemon. It enforces `deadline_ms` on the client side. On timeout or connection error it prints the harness's "allow" response and the event is recorded as unchecked. This is the fail-open path.
- The first pipeline is a stub that records every event and returns allow, so the whole path can be tested before any logic exists.

### 0.5 Replay adapter (`adr/adapters/replay/`)
- Reads a JSONL file of `DecisionEvent`s and drives the core in-process, at observe level.
- Include two or three hand-written trajectories under `tests/fixtures/trajectories/`, among them the blog's "test checks acceptance, not completion" case. These become the first regression cases.

### 0.6 Harness spike (time-boxed, output is a doc)
- Fill in the capability matrix for Claude Code (confirm the PreToolUse deny-with-reason, PostToolUse feedback, Stop block-and-continue and UserPromptSubmit payload shapes), DeepSeek Harness and Codex.
- Find where tool calls execute in Strix and Jev Ultrafast, for the later SDK adapter.
- Output: `docs/05-adapter-capability-matrix.md`, plus captured real hook payloads in `tests/fixtures/hooks/claude_code/*.json`.

**M0 exit gate:** CI is green. Replaying a fixture writes a complete run to SQLite. `adr hook pre_action` against a stopped daemon returns allow in under 100 ms. The capability matrix doc is merged.

---

## M1: Deterministic completion gate in Claude Code

### 1.1 Config and policy (`adr/policy/`)
- `schema.py`: Pydantic models for `adr.yaml` (model roles, budgets, fail mode, intervention level per harness and per side-effect class, policy path and version) and for the policy file (`required_claims`, gate rules, router thresholds, critic trigger, feedback templates).
- `store.py`: loads the policy and computes its content hash, which is pinned on each run.
- Ship `adr/policy/default.yaml` (v1) with required-claim templates for the `bugfix`, `feature` and `refactor` task types.

### 1.2 Risk gate (`adr/gate/`)
- `rules.py`: classifies side-effect class from the Claude Code tool name and arguments. Read, Grep and Glob are read-only. Edit and Write are local writes. Bash is classified with a command classifier (allow-list for read-only, deny-list patterns such as `git push`, `rm -rf`, `curl -X POST`, `kubectl apply` and deploy commands, which count as external).
- `risk.py`: hand-written scoring from the policy, plus budget behaviour (when the budget is exhausted, only pre-completion is checked).

### 1.3 Claim engine (`adr/claims/`)
- `decompose.py`: at task start, one structured-output LLM call through a minimal model gateway (`adr/verify/gateway.py`, httpx, a single provider for now). It is bounded to depth 3 and 8 children. Required-claim templates from the policy are always added, so the run still works if the LLM call fails.
- `graph.py`: the `all`/`any` combine rules, status propagation and waiver handling, with property tests.
- `reconcile.py`: extracts agent claims from `agent_message` at pre-completion, maps them onto required claims and reports coverage gaps.

### 1.4 Verifier router, T0 and T1 only (`adr/verify/`)
- `router.py`: runs the tier ladder but stops at T1 in M1. It returns supported, refuted or uncertain and never forces a yes or no.
- `deterministic/`:
  - `ledger.py` (T0): matches evidence already recorded for this claim, such as a test result for the named test or an exit code.
  - `pytest_parser.py`, `jest_parser.py` and `go_test_parser.py`: parse post-action output into per-test evidence.
  - `file_checks.py`: stat, hash and grep checks.
  - `runner.py`: runs only allow-listed read-only commands, inside the workdir, with no network (best-effort on macOS; document the limits). Anything else is returned to the agent as a `required_check`.

### 1.5 Intervention (`adr/intervene/`)
- `compose.py`: builds Claim / Gap / Do feedback from templates only.
- `guardrails.py`: at most 2 consecutive blocks per claim, a per-run block cap, loop detection (a repeat block with no new ledger evidence), and a rule that read-only actions are never blocked.

### 1.6 Claude Code adapter and plugin (`adr/adapters/claude_code/` + `plugin/`)
- Translate each hook payload into a `DecisionEvent`, and each `Verdict` back into Claude Code's native hook JSON (deny reason, `additionalContext`, Stop `block` with reason).
- Plugin manifest:
  - Hooks: SessionStart (starts the daemon and checks that `adr` is installed), UserPromptSubmit, PreToolUse, PostToolUse and PostToolUseFailure (a failed tool fires only the latter), Stop.
  - Commands: `/adr status`, `/adr why`, `/adr level`, `/adr report`.
  - `/adr setup` is a minimal version in M1: it collects the decomposer model and the intervention level. Full System 1 and System 2 setup comes in M2.
- A one-line user status such as "ADR: 2 of 4 required claims supported" where the hook allows it.

### 1.7 Reporting
- `adr report <run_id>` renders a Markdown report of claims, evidence, checks, verdicts and cost.

### 1.8 Mini benchmark harness (`adr/eval/`)
- `runner.py` + `arms.py`: run a task with ADR off, ADR at advise and ADR at gate, using headless Claude Code (`claude -p` with the plugin), in a throwaway git worktree. Then run the hidden oracle tests.
- Start with 10–20 authored coding tasks in `adr/eval/tasks/coding/`, each with a hidden-test oracle. Include the async-upload bug from the blog.

**M1 exit gate:** a Claude Code session on a fixture task produces a correct claim graph. At gate level it blocks a premature Stop with actionable feedback, and at advise level it only advises. Fail-open is shown in a test. The first paired run shows the success delta and added latency for the deterministic gate alone, and that number decides how much of M2 and later to build.

---

## Closing M1 (before M5 starts)

M1 is built across four PRs; what's left is merging it and passing its exit gate.

- **Merge order.** #2 (`adr report`) and #3 (settlements as checks) into `m0-foundations`, then #4 (plugin, rebased if needed), then #1 into `main`. 1.8 (benchmark harness) follows as its own PR.
- **Live exit-gate run.** Needs a valid Claude Code login on the machine. Install the plugin, run `async_upload` at gate and at advise, and confirm the checks in **Verification (M0–M1)** below.
- **First paired run.** `adr eval --suite coding --arms off,advise,gate --seeds 1` on the 1.8 tasks.
- **M1 results memo** (`docs/06-m1-results.md`): success per arm, paired deltas, harm, median added latency, false interventions. This is the baseline the learner has to beat. It also counts the recurring failures by template key, which decides how far the development set must grow in 5.1. The M2 scope decision moves to the end of M5, where it is made against the learned policy rather than the hand-written one.

---

## M5: Learning loop (built before M2)

Goal: improve the deterministic policy from our own failures, offline, in Harness²'s propose-try-keep shape, and adopt a change only when it wins on tasks it wasn't tuned on. It changes only the policy file (gate rules, required claims, router thresholds and feedback templates), never code. Building it before the model tiers means M2 is measured against a learned policy rather than a hand-written one, and M3 can report the "ADR plus learned policies" arm.

M5 has two parts, and both come before M2: 5a (5.0–5.5) is the loop, and 5b (5.6–5.8) makes it safe to keep running. The one learning source that can't exist yet is critic objections, which need M4; they join the miner and the regression suite there.

### 5a: The loop

### 5.0 Freeze the held-out manifest (moved from M2)
- The decisions below require the held-out set to be chosen before any policy tuning, and M5 is the first tuning. Choose the SWE-bench Pro subset for M3 (stratified by repo and language, sized for budget) and the SWE-rebench window after the current model's cutoff.
- `adr/eval/suites/heldout.yaml` lists task IDs; its sha256 goes in this doc and in every M3 report. Nothing in M5 or M2 runs on it.

**5.0 status (frozen 2026-10-28).**
- **What's frozen:**
  - `adr/eval/suites/heldout.yaml` holds 479 SWE-bench Pro V2 tasks from 8 repos: ansible, element-web, flipt, vuls, teleport, openlibrary, webclients and tutanota.
  - It is pinned to the dataset's V2 (2.0.0) and the grader repo `scaleapi/SWE-bench_Pro-os@66f9276`.
  - sha256 `5f7b91e88e301e1af945b18181d9f42bde53670a2ec8da2eece4a3f60db53596`.
- **Order:** within a repo, by sha256 of the instance id; then repos interleaved round-robin. Any prefix is spread across repos and languages, so M3 declares how many held-out tasks it runs, from its budget, before running. That keeps the size open without reopening the freeze.
- **Not loadable:** the held-out set can't be loaded by `adr eval` before M3.
- **SWE-rebench window:** none exists yet. The newest monthly window is March 2026, before the current models' cutoff. Add one when a later window is published.

### 5.1 Development set and splits (`adr/eval/`)
- Four tasks can't be split. The development set comes from public suites, not tasks we write: SWE-bench Pro tasks outside the held-out manifest, split by repo so no repo is on both sides, and SWE-rebench tasks from before the held-out window. Our four authored tasks stay in it as cheap, fast cases. New hand-written tasks only cover failure kinds the public suites miss.
- `adr/eval/suites/dev.yaml` splits it into tuning (about 15 tasks), validation (about 30) and regression (replayed, so free); the M1 memo's failure counts can resize these.
- Before the loop, a 1-seed check (about 10 public tasks plus our 4, at off, advise and gate: 42 runs) measures real per-run cost and time, replacing the estimates below. The learner's gate runs on validation, never on held-out. Step 4 of the design doc's loop says held-out; that conflicts with the decision that held-out is never tuned against, so validation takes its place.

**5.1 status (2026-10-28).**
- **Splits:** `adr/eval/suites/dev.yaml` (sha256 `dde0eee8…`) has 163 tasks from navidrome (Go), qutebrowser (Python) and NodeBB (JS). Tuning is 15 tasks (5 per repo), validation 30 (10 per repo), and 118 are spare.
- **Running:** `adr eval --suite swebench-pro:<split>` runs them.
- **How a task runs:**
  - Its files are downloaded from the pinned grader commit and checked against its SHA256SUMS.
  - The repository is copied out of the task's image (linux/amd64, emulated on Apple silicon).
  - Claude Code runs on the host as for our own tasks, so ADR's plugin works unchanged.
  - Project commands run in the task's container, with no network, through `task-env <command>`; ADR's parsers unwrap it.
  - Grading runs the grader's own `tests/test.sh` on a fresh container with the agent's diff applied.
- **Differences from SWE-bench Pro's locked protocol:** the agent runs on the host, not inside the container, and only the container is offline. That's fine for tuning. M3's held-out run should use the locked protocol, so its numbers compare with published ones.
- **Smoke test (2026-10-28, one navidrome task, Apple silicon, emulated amd64):**
  - The image pull took 2 minutes. Grading takes about 30 seconds: the reference fix resolves and an empty patch doesn't.
  - Runs with a Haiku agent took about 10 minutes each and cost about $0.02. Both the `off` and `gate` arms resolved the task.
- **Learning for M5:** emulated builds are slow, so agents often send test output to a file and read it later. ADR can't see those runs, so "no full suite run was seen" fires though the agent ran one. That's the main source of false blocks on these tasks so far.

### 5.2 Miner (`adr/policy/learner/mine.py`)
- Groups records by `template_key` across runs and finds recurring failures: a required claim settled supported while the oracle failed, a block or advice on a run the oracle passed (false interventions), repeated guardrail hits, and claims that stayed unchecked.
- Output: patterns ranked by count, each with example run IDs and the policy rules involved.

**5.2 status (2026-10-30).** Built: `adr learn mine RESULTS...`. Each pattern counts once per run. A stop on a required claim that was refuted at the time is a catch, not a false intervention, even when the run went on to pass. `ADR_POLICY` (environment only, so the agent can't swap it) and `adr eval --policy FILE` pin a candidate policy, and each result records the `version@hash` that ran. Not yet run on real eval records.

### 5.3 Proposer (`adr/policy/learner/propose.py`)
- A gateway model (the decomposer's provider; no new one is needed) drafts a policy diff aimed at one pattern. The diff must validate against `adr/policy/schema.py` and touch only the policy file.
- The prompt version is pinned in the record. Rejected diffs are fingerprinted and not proposed again.

**5.3 status (2026-10-30).** Built: `adr learn propose RESULTS... [--pattern N] [--model provider:model]` (default: the decomposer's model).
- **What the model returns:** find-and-replace edits on the policy text, never code. ADR sets `version` and `parent` in place, so the file's comments survive and the review diff shows only the change.
- **Validation:** the schema (check kinds from the catalog included); a real change in meaning; not a fingerprint in `rejected.txt`. A fingerprint is the sha256 of the validated policy without its version, so rewording YAML doesn't dodge a rejection. An unusable draft is retried with the reason, up to 3 times.
- **Protected:** a candidate may not remove or make reversible any entry of `gate.commands.external` or `gate.tools.external`, nor change `gate.risk` or `gate.commands.unparsable`. A gate that never fires has no false alarms, so the trial would otherwise reward switching it off.
- **Output:** `.adr/learn/proposals/<fingerprint>.yaml` plus a `.json` with the pattern, rationale, diff, model, prompt version (`propose-1`) and cost. It moves into the record's `policy_versions` table on adoption (5.5).
- **First live call (Sonnet 5.5, fixture run, $0.014):** a valid one-line diff that made the outcome claim advisory. `adr learn regress` showed it fixed nothing, since the run was also blocked on another claim. That is what 5.4's trial is for.

### 5.4 Try and gate (`adr/policy/learner/trial.py`, `adr/eval/`)
- A policy version is an eval arm. The candidate runs paired with the current policy on the same tuning tasks with 1 seed, and only candidates that improve on tuning go on to validation, also with 1 seed. Statistical power comes from more tasks rather than more seeds. The current policy's runs are reused across candidates until a new version is adopted.
- Adopt only if validation success rises beyond the paired-bootstrap interval, false interventions and cost stay inside configured bounds, and the regression suite (5.6) passes. *Widened 2026-10-30:* a candidate that lowers false interventions may also be adopted without a success rise, if success shows no loss (see the 5.4 status).

**5.4 status (2026-10-30).** Built: `adr learn try CANDIDATE --cases DIR [--parent FILE] [--arm gate] [--tuning swebench-pro:tuning] [--validation swebench-pro:validation]`.
- **Order, cheapest first:** the regression suite (no agent; any regression rejects), then tuning, then validation. Each run is one seed, with the policy pinned through `ADR_POLICY`.
- **Tuning's bar:** more tasks pass, or as many pass with fewer false interventions.
- **Validation's bar, either of two paths:**
  - *Success rises:* the success delta's paired-bootstrap 95% interval is above 0, and the false-intervention rate rises by at most `--max-false-rise` (default 0).
  - *False interventions fall with no success loss (decided 2026-10-30):* the false-intervention rate drops, the success delta is at least 0, and its interval reaches no lower than `-max-success-loss` (default 0.1, about 3 of 30 validation tasks). This is a non-inferiority test: runs are noisy even under one policy, so "not one task lost" would reject nearly everything.
  - On both paths, cost per run is at most `--max-cost-ratio` times the parent's (default 1.1), and unknown cost fails.
- **False interventions are compared over the pairs both policies passed.** Only a passed run can have one, so a candidate that passes more would otherwise look worse.
- **Parent runs** are cached in `.adr/learn/baselines/` per (parent hash, a hash of ADR's code and plugin, stage, arm, agent model, and the tier config for model-tier arms) and reused across candidates; only missing tasks run. Each trial writes `.adr/learn/trials/<hash>/report.json`.
- Tested with a scripted agent only; no live trial has run.

### 5.5 Keep or reject (`adr/policy/store.py`, `adr/cli.py`)
- An adopted diff becomes a new policy version with its `parent` set and its evidence attached: the run IDs, the paired deltas and the pattern it targeted. Rejections are logged with the same evidence.
- `adr learn mine | propose | try | status`.

**5.5 status (2026-10-30).** Built: `adr learn keep CANDIDATE [--to FILE] [--force]`, `adr learn reject CANDIDATE [--reason ...]` and `adr learn status`.
- **Keep** writes the candidate over the current policy file (default: the checkout's `adr/policy/default.yaml`), so adoption is an ordinary diff to review and commit, and rollback is reverting it. The next cycle's parent is that file. It records the version in the record's `policy_versions` table with its parent hash, the diff, and the evidence: the proposal's pattern and rationale, and the trial report with its paired deltas and run IDs.
- **Keep refuses** a candidate with no trial report, a trial that didn't adopt, or a trial run against a policy other than the current one. `--force` overrides the first two and the third, and is recorded as forced.
- **Reject** adds the fingerprint to `rejected.txt`, so it's never proposed or kept again. Both decisions append to `.adr/learn/decisions.jsonl`; `adr learn status` lists every proposal with its trial result and decision.

### 5b: Making it safe to keep running

### 5.6 Regression suite (`adr/eval/regression/`, replay adapter)
- Every refuted required claim and every false intervention becomes a content-addressed case: a recorded trajectory plus the expected verdict.
- The replay adapter runs the suite against each candidate policy with no live agent runs, so it is cheap enough to run on every candidate and in CI.

**5.6 status (2026-10-30).** Built in `adr/eval/regression.py`: `adr learn cases RESULTS... --into DIR` and `adr learn regress DIR --policy FILE [--parent FILE]`.
- **Cases:** the run's events up to one verdict, tool output put back from the artifact store, named by sha256. "Intervene" for a stop on a refuted required claim or on a failed run (one per claim per run); "allow" for a passed run's first unjustified intervention.
- **The gate is relative:** a candidate fails on any case its parent passes. "Allow" cases start out failing under the current policy; they are what candidates try to fix.
- **Limits:** replay runs the deterministic tiers only, with no workspace, so a check that reads the repository settles differently than it did live; both policies replay under the same conditions. Cases live wherever `--into` puts them; where the shared suite is kept (repo or cache) is still to decide, since SWE-bench cases carry tool output.

### 5.7 Repeatable cycles (`adr learn run`)
- One command runs mine → propose → try → gate as a full cycle, with a spend cap per cycle. Each cycle writes a report to the record.
- Adoption is never automatic: a winning candidate opens a policy diff for human review. Rollback means pinning the parent version.

**5.7 status (2026-10-30).** Built: `adr learn run RESULTS... --cases DIR --max-spend-usd X [--candidates 5] [--model ...]`, with the same trial options as `try`.
- **One cycle:** the results become regression cases (new ones join the suite); the top `--candidates` patterns each get one proposal, and a pattern without a usable proposal is skipped; each candidate is tried against the parent in turn.
- **Spend cap (required):** every proposal's model cost and every eval run's agent and ADR cost count, and a run whose cost is unknown counts as zero. The cap is checked after each run, so a cycle stops at most one run past it; the rest of the cycle is marked "stopped at cap", and cached parent runs are kept for next time.
- **Report:** `.adr/learn/cycles/<time>.json`, and a table with each pattern's outcome. Candidates that cleared every bar are listed with their `adr learn keep` command; the cycle never keeps one itself.
- Tested with a scripted agent and model only.

### 5.8 Learned-policy arm and results
- `adr eval` gains a "learned policy" arm (runs pinned to the adopted version) beside the hand-written one.
- **M5 results memo** (`docs/07-m5-results.md`): what was mined, proposed, adopted and rejected, plus the paired deltas on validation. It ends with the M2 scope decision, made against the learned policy:
  - The learned deterministic gate closes most of the gap: build M2 only for evidence-validity claims, the one kind deterministic checks can't settle, and move faster to M3.
  - A gap remains: build M2 in full.

**M5 exit gate:** the loop has run end to end at least once, and every candidate was judged on validation, never on held-out. The regression suite runs through replay with no live agent. The held-out manifest is frozen and untouched. A learned version that beats the hand-written policy beyond the interval is the hoped-for result. If none does, M5 still exits, and the memo records that the learned arm equals the baseline.

**Can run in parallel.** 5.0 and 5.1 first. Then 5.2 and 5.6 (both read records), and 5.3 with 5.4. 5.5 and 5.7 need those.

**Needed from outside the code:** a model-spend budget and disk space for SWE-bench images. Estimate, before the 1-seed check measures it: about 195 runs for one cycle of 5 candidates (baseline 45, tuning 75, about 2–3 survivors on validation 75), roughly $200–390 with a Sonnet agent, and about 16 hours of wall-clock time at 4 runs in parallel.

---

## M2: Model tiers and calibration

Goal: settle the claims deterministic checks can't, such as "this test exercises completion, not just acceptance" (the blog's example), with a model tier whose "supported" can be trusted. The bar is precision on supported, not coverage: a claim kind whose verifier can't reach the target stays deterministic-only, and its gap goes to the agent as a required check, as in M1.

Steps are ordered so the milestone can stop early with something useful: 2.1–2.5 alone give model-backed checks; 2.6–2.7 make them trustworthy and priced.

### 2.0 Held-out manifest
- Already frozen in 5.0. Nothing in M2 runs on it.

### 2.1 Model gateway, all roles (`adr/verify/gateway.py`, `adr/config.py`)
- Roles: decomposer (exists), judge, critic (config only until M4) and the LLM fallback for decisions. Each role has its own model, effort, timeout and token cap.
- Providers: Anthropic (exists) plus a generic OpenAI-compatible provider, so a judge from another model family is possible. The `anthropic:` only check in `ModelRole` goes.
- A response cache keyed by (role, prompt version, model, sha256 of the evidence packet), stored in the artifact store. Replays and calibration runs reuse answers instead of paying again, and tests run on recorded answers (cassettes) with no network.
- Every call is already recorded in `checks` (model, version, latency, cost); add the evidence-packet hash so a verdict can be reproduced.

### 2.2 Evidence packets (`adr/verify/evidence.py`)
- Builds what a model sees for one claim: the claim, its kind and the question; then selected artifacts as quoted, typed fields (test source read through the read-only runner, test output, diff hunks, file excerpts), each with its hash.
- Selectors live in the policy per template, e.g. "the test the ledger saw fail, its source, and the diff of files it imports".
- Size cap per packet and per artifact, with truncation marked rather than silent. Redaction runs before anything leaves the machine.
- Evidence is data: models answer only through structured output, and the packet never sits in the system prompt.

### 2.3 T2 decision models (`adr/verify/decision_models/`)
- `base.py`: the design's `DecisionModel` protocol and `Decision` model (choice, score, latency, cost, model).
- `llm_fallback.py` first: a gateway model forced to supported, refuted or uncertain plus a score. It unblocks everything else without vendor access.
- `jev.py`: first vendor backend, built against Jev's API once we have access and docs. Contract tests run against recorded responses; one opt-in live test runs when `ADR_JEV_TOKEN` is set.
- `openai_decisions.py`: second backend, same contract tests. Laya stays out until asked for.
- Config per backend: endpoint or region, the env var holding the token, model ID, latency budget, abstain threshold. Tokens are read from the environment or OS keychain only.

### 2.4 T3 judge (`adr/verify/judge.py`)
- Structured output: choice, score, a one-sentence reason, and the evidence hashes it relied on. A verdict citing a hash not in its packet, or citing none, is uncertain.
- Setup warns when the judge shares the agent's model family.
- Prompt versions live in code next to the judge and are pinned in the record, like the decomposer's.

### 2.5 Router ladder T0–T3 (`adr/verify/router.py`, catalog, next policy version)
- New catalog kinds with `runs: "model"`: `decide` (T2) and `judge` (T3), taking a question template and evidence selectors.
- The router climbs T0 → T1 → T2 → T3, and escalates only when the answer is uncertain and budget remains. Per claim kind, policy thresholds map scores to supported, refuted or uncertain (`router.thresholds`); until calibration exists the defaults keep model tiers at advise only.
- Deadline-aware: pre-action stays at T0–T1 (1.5 s) unless the measured T2 p95 fits; pre-completion may go to T3 (60 s). Model cost counts against the run's cap, which the risk gate already honours.
- The next policy version, built on the one M5 adopted, adds evidence-validity templates for bugfix and feature runs, e.g. "the reproducing test exercises the reported failure, not just acceptance", with check plans `[ledger, decide, judge]`. Claim confidence and `resolved_by` are recorded for every model verdict.

### 2.6 Labels and calibration (`adr/verify/calibration.py`, `adr/record/`, `adr/eval/`)
- A `labels` table (new migration): claim, label, source (oracle, human, AgentRewardBench), labeller, time. Outcome labels are written automatically from hidden-test results after each benchmark run.
- `adr label`: shows a claim and its evidence with the model's verdict hidden, takes one label, and keeps two labellers' answers apart. A third resolves disagreements. It reports Cohen's kappa per claim kind.
- An AgentRewardBench importer turns its expert-annotated trajectories into judge questions, so the judge can be calibrated before our labels exist.
- Calibration per (model, model version, claim kind): isotonic regression, or temperature scaling when data is thin; expected calibration error reported. Thresholds are chosen for 0.95 precision on supported, with a confidence interval. Calibration files are content-addressed and pinned per run like the policy.
- A model version change marks its calibration stale; the runtime treats that tier as advise-only until it is recalibrated.

### 2.7 Measured latency, cost and default budgets
- `adr models bench`: replays a fixed set of claims through each configured backend and reports p50/p95 latency, cost per claim, and abstention rate.
- Results in `docs/07-model-measurements.md`. Jev's 70–500 ms and OpenAI's 10× figures are checked here, not assumed.
- Default per-run cost cap and per-checkpoint tier limits are set from these numbers, in policy and in the config setup writes.

### 2.8 Full `/adr setup` (`plugin/commands/setup.md`, `adr/config.py`)
- System 1 (T2): Jev, OpenAI Decisions, or the LLM fallback, with the inputs from 2.3.
- System 2: decomposer, judge (with the same-family warning), critic (off until M4).
- Intervention level and cost cap, as in M1.
- One test call per model, showing its latency before saving; the config hash is pinned per run.

### 2.9 Benchmark arms and metrics (`adr/eval/`)
- New arms on the development set (our tasks): the learned deterministic gate (M5), plus T2, plus T2 and T3. Each runs at advise and at gate, at least 3 seeds.
- New metrics from the labels: verifier precision on supported per tier and claim kind, expected calibration error, abstention rate, false intervention rate. `adr report` shows each model verdict with its calibrated score.

**M2 status (2026-10-27).** The M2 code was built ahead of M5, by decision on 2026-10-27; M5 still comes before M2's exit gate.

| Step | Built | Still needed |
|---|---|---|
| 2.1 Gateway | Anthropic and OpenAI-compatible providers, a role per model (decomposer, judge, critic) with its own effort, timeout and token cap, a response cache, the evidence-packet hash on every check | – |
| 2.2 Evidence packets | Selectors, caps with marked truncation, redaction before anything leaves | – |
| 2.3 T2 decision models | LLM fallback; Jev (System One) and OpenAI Decisions backends built to their documented request shapes, with contract tests on recorded replies | Jev's data terms. Both backends answered live on 2026-10-29 (Jev `jev-latest`, serving `jev-1.14.0`, at `https://api.typesafe.ai`, 250–380 ms; OpenAI Decisions `gpt-6-luna`, 300–850 ms). Opt-in live tests run with ADR_JEV_TOKEN + ADR_JEV_ENDPOINT, or ADR_OPENAI_DECISIONS_TOKEN |
| 2.4 T3 judge | Cited-evidence rule, pinned prompt version, same-family warning in setup; answers live on Claude and current OpenAI models (fixed 2026-10-29) | – |
| 2.5 Router ladder | T0 → T3 within the budget at pre-completion, advise-only until calibrated; policy v7 evidence-validity claims, not required | Making them required once calibrated, for the exit gate's async-upload block |
| 2.6 Labels and calibration | Labels table, `adr label` (blind, kappa), oracle labels from the eval, AgentRewardBench importer, isotonic/temperature calibration measured on held-apart labels, content-addressed and pinned per run | The labels themselves: two or three labellers and about 200 claims per kind. Clearing 0.95 on the interval's lower bound takes about 73 correct held-apart "supported" verdicts per kind |
| 2.7 Measurements | `adr models bench` | Precision against labels in `adr models bench`, so both T2 backends can be scored on the same labelled packets. Running it with real models (a spend budget), writing `docs/07-model-measurements.md`, and setting default budgets from it |
| 2.8 Setup | Every role, the decision backend, `--test` latency calls | – |
| 2.9 Eval | Tier arms, oracle labels, model spend and calls in the summary | The paired development-set run, which needs the public tasks from 5.1 |

**Calibration budget (decided 2026-10-27).**
- **Spend:** $100 in total, all on model calls and agent runs.
- **Agent models:** a mix of Haiku 5 and Sonnet 5.5. Weaker agents fail more often, which gives the tiers real evidence-validity failures to learn from.
- **T2 decision model:** Jev or OpenAI Decisions, chosen by measurement (revised 2026-10-29). Both answer in under a second at a small fraction of an LLM call's cost, so the LLM fallback is dropped from the comparison and stays a backstop for users without either. The runs use one backend live; every labelled packet is then replayed through both, which costs cents, and the backend with the higher precision on supported wins, with latency and cost as tie-breakers. Jev's data terms must allow sending benchmark trajectories before Phase C sends it any.
- **T3 judge:** an OpenAI model, so it isn't from the agent's family.
- **Labellers:** decided later.

$100 makes the tiers run live and measured, and yields a pilot set of claims. It can't reach the 0.95 bar: that needs about 250 labelled evidence-validity claims, or about 73 correct "supported" verdicts held apart. So the tiers stay advise-only after it, and the bar needs a second budget and labellers.

| Phase | What | Runs | Spend cap |
|---|---|---|---|
| A | Live pilot: our 4 tasks with `gate+t2t3`, on Haiku and Sonnet, 3 seeds. Measures real T2/T3 latency and cost (`adr models bench`, run once with each T2 backend), writes `docs/07-model-measurements.md`, and sets default budgets | about 24 | $10 |
| B | Judge check: about 300 AgentRewardBench questions through `adr calibrate --arb --limit 300`, mixed across its four benchmarks. ECE and precision for the judge on web-task outcomes. Trajectories are about 4 MB each, so download `data/` and the sampled ones (about 1.2 GB), not the whole dataset | none | $15 |
| C | First development-set runs on SWE-bench Pro tasks (needs 5.0 and 5.1), Haiku and Sonnet, `gate+t2t3`. Stops at the cap: about 50–80 runs and as many claims to label. Once labelled, every packet is replayed through both T2 backends to pick one | about 50–80 | $70 |
| | Margin | | $5 |

Each phase runs with `--max-budget-usd` per run and a per-run `cost_cap_usd`, and stops at its cap. Phase A's measured costs replace the per-run estimates for B and C. The model tiers need `OPENAI_API_KEY` (the judge and OpenAI Decisions) and the TypeSafe key, as `ADR_JEV_TOKEN` or the env var named in setup, set in the environment; agent runs use the Claude Code login.

**M2 exit gate:** in a live Claude Code session, an evidence-validity claim is settled by T2 or T3 with a calibrated score, and the async-upload run is blocked because its test checks acceptance, not completion. For each claim kind with a model tier, precision on supported is at least 0.95 on held-apart labels with its interval reported, or that tier ships off for that kind. Measured latencies and default budgets are documented. The held-out manifest is frozen. The paired development-set run shows whether the model tiers add success over the learned deterministic gate; if they don't beyond the interval, they ship off by default (the design's kill criterion).

**Can run in parallel.** 2.1 with 2.2, and the labels table from 2.6. Then 2.3 (fallback first) with 2.4. 2.5 needs both. Jev's backend waits only on access, and the rest doesn't wait for it.

**Needed from outside the code:** Jev's data terms (access and the API work as of 2026-10-29); the names of two or three labellers; and a model-spend budget for calibration and the 3-seed arms.

---

## M7: Evidence for every required claim (started 2026-11-02, branch `m7-evidence-coverage`)

**Why.** `docs/07-architecture-and-gaps.html` says evidence-backed completion checking works for coding but is mostly advisory elsewhere, and that nothing checks during a run that every requirement has a claim. M7 closes both. The theme: every required claim gets evidence, or the agent or user is told plainly that it didn't.

**Decisions.** Both reach the agent through the harness; only `ask` reaches the user.
- **Block:** a deterministic check shows a gap the agent can fix alone (run the failing test, redo a step in order, re-enable a test). No ask.
- **Ask:** the agent can't resolve it alone: an ambiguous or contradictory request (including a requirement a follow-up seems to withdraw), an external or irreversible action that needs consent, the same block repeated past a cap with no progress, or a claim only an uncalibrated model settled where the stakes are high. Keep asks rare; each interrupts the user.
- **Advise:** everything else, including every verdict from an uncalibrated model. Record whether each advisory was followed.

### 7.1 What the tool log keeps (first, short)
- Read the adapter and artifact store. Confirm browser snapshots, page text and request/response bodies survive with their tool name.
- *Finding (2026-11-02):* `_action_result` stores `tool_response` as a string, or as JSON text for structured responses (`adr/adapters/claude_code/adapter.py`), and the daemon moves it to the artifact store. The text is kept; structure is flattened to JSON text, so it is parseable but not typed.
- *Also:* `Ledger.actions` records every tool call with its text (tool name and args) and its stored output hash, so a check can read any tool's output. Browser MCP tools are not in `_READ_TOOLS`, so they count as steps in `ran_before`; not yet an issue.
- Done: no adapter change is needed for 7.3.

### 7.2 Decision outcomes
- *Already built (found 2026-11-02):* `adr/intervene/guardrails.py` turns a repeat block with no new evidence into `ask_human` (when the level allows), caps consecutive blocks per claim and blocks per run, and the gate already asks for irreversible actions (`adr/runtime.py`). So the stuck-loop ask exists; what is missing is the rest of the rule.
- *Built 2026-11-02:* a follow-up that T2 says withdraws an earlier open claim still demotes it, and the stop now puts it to the user once (`ask_human`, delivered as a block below the ask level, with "ask the user whether they still want ..." as the feedback). Test: `test_an_earlier_claim_the_user_withdraws_stops_blocking`.
- *Built 2026-11-02:* when a claim an advisory named later settles as supported, a check row `tier=advisory, method=followed` is recorded. No row means the advice was not followed (yet). Test: `test_a_claim_settled_after_advice_is_recorded_as_followed`.
- *Left out:* asking for a high-stakes claim only an uncalibrated model settled. There is no definition of high stakes, and with no model calibrated it would fire on almost everything. Revisit after 7.5 shows how often the case occurs.
- Done when: both tests pass. They do.

### 7.3 Non-code checks over the tool log
- Normalize browser, fetch and `curl` results into typed evidence (page text; request with status and body).
- *Built 2026-11-02:* one general check kind, `tool_output_contains` (a regex over the latest matching call's output, `expect=false` for absence). It covers page text and status codes as text; typed `response_status` and `json_path_equals` stay out until a case needs them. The decomposer sees it automatically, since it picks from the whole catalog.
- *Built 2026-11-02:* the decomposer prompt (`decompose-3`) tells the model to use `tool_output_contains` for claims about what a page or response showed, with literal values from the request, and to word `do` as "open or fetch that page and read it". That `do` is the feedback when no matching call exists. ADR never calls tools itself.
- *Live runs, 2026-11-02* (local stdlib shop, the agent on curl, gate+d+t2, Sonnet 5.5 decomposer, Haiku 5.5 T2, about $0.1 each):
  - **Run 1 (`decompose-3`) failed.** The decomposer picked `tool_output_contains` and `ran_before` sensibly, but wrote patterns with the host (`curl.*127.0.0.1:8765/cart`). The agent kept the host in a shell variable (`$B/cart`), so nothing matched. A `then` pattern `/order` also matched `GET /order/1`, so the order claim was refuted and the agent was blocked twice for a step it had done correctly. It ended by refusing to repeat a write the hook demanded.
  - **Fix (`decompose-4`):** patterns match the path alone and must not match neighbouring paths (`/orders/\d+`, not `/order`).
  - **Run 2 passed.** Four claims (login, cart, order placed, order page lists mug and lamp) settled `supported` from the ledger with no model call and no block; the stop was allowed with one advisory on the model-only claim.
  - **Not solved:** "exactly these items and nothing else" is only checked as "mug present, lamp present"; absence of other items and the quantities rest on the model-only claim, which advises. The decomposer also wrote a loose status regex (`200|ok|...`). Three of five T2 relevance calls timed out, so those claims were unvetted. One run each; the same prompt may behave differently next time.
- *"Exactly" tightened, 2026-11-02:*
  - **New check `tool_output_items`:** the items found in a tool output (one per match of an `item` regex) must equal `expected` as a multiset: an extra item, a missing one or a wrong quantity refutes. Items are compared as sorted lower-case words with a plural "s" dropped, since the decomposer can't see the page's format. A pattern that finds nothing, or nothing in common with `expected`, leaves the check uncertain, never refuted. Prompt `decompose-5`.
  - **Router bug found by the live run and fixed:** `settle()` returned at the first decisive check, so a claim with `combine: all` was settled by its first check and the rest, including "nothing else", never ran. Now, for two or more ledger and ADR checks, one refuted check refutes the claim and all must support it. Model checks stay a fallback and don't hold a deterministic claim back. Test: `test_a_claim_that_combines_all_needs_every_deterministic_check`. This changes how every decomposer claim with several checks settles; the 808 existing tests pass, and no live task other than the shop has been run since.
  - **Live run 4:** the order-page claim carries `tool_output_items` (expected `mug x 2`, `lamp x 1`) and settled supported with it evaluated; four claims, no blocks. The refuting case (an extra item on the page) is covered by unit tests only, not a live run.
- *Live negative test, 2026-11-02* (the shop adds a stale desk to the order, visible only on the order page; 7 runs, about $0.12 each). It found four more faults before the case worked:
  - **The `item` regex named the expected items** (`mug|lamp`), so it could never see a desk. The check now refuses a pattern built from the expected words unless it has a class that matches any name (`\w`, `[a-z]`, `[^...]`, `.*`); prompt `decompose-6`. A heuristic.
  - **Anchored patterns** (`^` on a one-line page) found nothing. Prompt `decompose-7` says not to anchor. The check stays uncertain then, never refuted.
  - **Tags in the match** (`<li>1 x Desk`) broke the comparison. Items are now compared with tags stripped.
  - **A soundness bug in my router change:** with one check uncertain, `settle()` fell back to first-decisive-wins, so `mug` present settled "exactly" as supported while the page listed a desk. For a `combine: all` claim with two or more deterministic checks, only a refutation settles it in the fallback now. Test added; one old test that used the default `combine` for a fallback chain now says `combine: any`.
  - **Run 11 refuted the claim** on the unexpected `1 desk x` and the agent was blocked, then advised after the block cap.
  - **Noise risk, not fixed:** the same pattern also matched the page heading (`1 order` from `<h1>Order 1</h1>`), so a clean page might be refuted too. Not run on a clean page with this prompt. A generic item pattern trades missed extras for false extras; the fix is probably to scope the pattern to list entries, which only the decomposer can do for a page it hasn't seen.
- *Clean-page run (2026-11-02):* the same task without the trap, current prompt: five claims supported, no blocks, `$0.09`. Its item pattern didn't match the page heading, so the heading risk above is still untested for the other patterns the decomposer may write.
- *Independent review of this branch (2026-11-02), fixed:*
  - **Regex backtracking:** model-written `source`, `pattern` and `item` regexes ran unbounded, and `(a+)+$` stalled the check for seconds to minutes. Nested quantifiers are now rejected at validation (a heuristic that also drops a few harmless patterns).
  - **Waived checks under `combine: all`:** `no_tests_disabled` returns waived without git history, which left such a claim uncertain forever. Waived is now neutral; a plan where every check is waived is waived.
  - **The ledger-only pass** could mark a claim supported while its ADR checks hadn't run. In that pass a conjunctive claim can now be refuted but not supported.
  - **Empty or unreadable output:** an `item` pattern that matches empty adds nothing; a pruned or non-UTF-8 stored output leaves the check uncertain instead of raising.
- *Judge veto, decided 2026-11-02 and built:* for a `combine: all` claim whose deterministic checks all support it, the plan's model checks still run at the stop, and a calibrated T2 or T3 refutation overturns the claim. An uncalibrated tier advises as before. Test: `test_a_calibrated_judge_can_refute_a_claim_whose_checks_all_support_it`.
- *Review finding left open:* `tool_output_items` refutes when the same quantity is written two ways ("2 x Mug" against two "Mug" rows); not fixed. A claim's model checks are not run in the ledger-only pass, only at the stop.
- *Learning signal, built 2026-11-02:* the miner has a new pattern, `pattern_unmatched`: a required claim ended unsettled because its check's pattern found nothing to read, although the agent asserted the claim (an `<id>/agent/...` claim exists). It is keyed `<task type>/pattern_unmatched` and its rule is `decomposer.guidance`. The checks' wording is matched through `PATTERN_MISS_MARKERS` in `adr/verify/catalog.py`, and a test fails if a check's reason stops matching. On the real shop records it fires for run 1 (host in the pattern) and not for the fixed-prompt run. Not built: giving the proposer each example's regex beside the command the agent ran; and a way to try a guidance change, since the replay suite never runs the decomposer, so a candidate needs live runs in a decomposer arm.
- Done when: the shop task's order-page claim settles without a model, "exactly" included, and an extra item refutes it. Both met, the second only on run 11 and with that noise risk.

### 7.4 In-run coverage check
- The decomposer lists requirements; T2 judges per requirement whether a claim covers it; an uncovered one becomes a required claim.
- Run at task start in the background and again at the stop. Advise until calibrated.
- Log the misses against hidden-test outcomes to decide when it may block.
- Done when: it flags a requirement we deliberately leave uncovered.

### 7.5 Cited evidence for model-only claims
- At the stop, ask the agent to cite evidence for a claim only a model can settle, instead of silently advising. An interim measure until calibration.

**Outside M7, but it unblocks the proof.** The published-trajectory converter (R5 source 2), so T2 and T3 can reach calibration; SWE-bench Pro failure-task selection; the eval harness fixes (`docker export | tar`, image-pull retries, long runs outside the session); multi-turn, multi-step and non-code tasks in the eval suite.

**Risks.** T2 coverage verdicts may be noisy (advise-first limits the cost; we measure it). Literal-text checks miss fuzzy claims. None of it has run on real tasks yet.

---

## M3, M4 and M6 roadmap

The milestone diagram in the doc is embedded content I couldn't see, so these are inferred from the doc's text. Each item needs to be checked against that diagram.

- **M3: Coding benchmark and first report.** Runs once on the held-out manifest frozen in 5.0 (SWE-bench Pro plus a SWE-rebench window), with our own tasks reported separately as the development set. All arms from the blog, at least 3 seeds, McNemar's test and paired bootstrap, and a published report on success, harm, cost and latency.
- **M4: Critic, pentest and browsing.** `critic/` with the Objection contract and a single round, with valid objections feeding M5's miner and regression suite, the SDK adapter (Strix, Jev Ultrafast), CVE-Bench, the WebArena-Verified hard subset through BrowserGym, the `adr ui` viewer, and OTel export to LangSmith and Langfuse.
- **M6: Further adapters and candidate suites.** DeepSeek Harness and Codex adapters per the spike, plus scoping for the compliance and infra suites.

## Critical files (M0–M1)
- `adr/core/{events,verdict,claims,session,capability}.py`
- `adr/record/{store,artifacts,redact}.py`
- `adr/gate/rules.py`, `adr/claims/{decompose,graph,reconcile}.py`
- `adr/verify/{router.py,deterministic/}`, `adr/intervene/{compose,guardrails}.py`
- `adr/adapters/{claude_code,replay}/`, `plugin/`, `adr/cli.py`
- `adr/policy/default.yaml`, `docs/05-adapter-capability-matrix.md`

## Verification (M0–M1)
- `uv run pytest`: model round-trips, downgrade matrix, graph propagation (property tests), guardrails, parsers, and replaying the fixtures against snapshot records.
- `uv run lint-imports` enforces the adapter boundary.
- Fail-open: kill the daemon, then run `echo '<fixture>' | adr hook pre_action`. It should return allow and record the event as unchecked.
- End to end: install the plugin locally, run Claude Code on `eval/tasks/coding/async_upload`, and confirm that `/adr status` shows the graph, that a premature stop is blocked at gate level and only advised at advise level, and that `adr report` renders the run.
- Benchmark smoke test: `adr eval --suite coding --arms off,advise,gate --seeds 1` on 3 tasks finishes and writes paired results.

## Decisions on the open items (2026-10-25)
- **Own tasks.** We author them, and they are the development set: tuned against freely. *Updated 2026-10-26:* the development set is now mostly public tasks disjoint from held-out (see 5.1), with our authored tasks kept beside them.
- **Held-out set.** Public suites, not tasks we write: SWE-bench Pro as the primary held-out set, with SWE-rebench windows after each model's training cutoff as the contamination check. The held-out subset is chosen and frozen before any policy tuning, and its failures are never tuned against. Kaggle is not used; it has no repo-level coding tasks with hidden tests.
- **Decision models.** End users bring their own: `/adr setup` takes the endpoint, the env var holding the token, and the model ID, and keys never reach config or the record. Jev is the first T2 backend; the OpenAI Decisions API follows as a second backend behind the same interface. We still need our own Jev access, with terms that allow sending benchmark trajectories and publishing results, to measure latency and calibrate. The LLM fallback is the backstop if access is slow.
- **Labelling.** It is ground truth for calibrating the T2 and T3 verifiers. Outcome claims are labelled automatically by hidden tests. Evidence-validity and assumption claims are labelled blind by two engineers, with a third settling disagreements (Cohen's kappa reported), about 200 claims per kind. AgentRewardBench calibrates the judge until our own labels exist. Who the labellers are is still open; it is not needed before M2's calibration step.
- **IM8 code-fix eval set.** Not in the coding suite for now.
