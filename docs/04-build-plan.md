# ADR build plan: M0–M1 in detail, M2–M6 as a roadmap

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

## M2–M6 roadmap

The milestone diagram in the doc is embedded content I couldn't see, so these are inferred from the doc's text. Each item needs to be checked against that diagram.

- **M2: Model tiers and calibration.** Full model gateway, T2 decision-model interface (Jev, Laya, OpenAI Decisions, LLM fallback), T3 judge that must cite evidence hashes, `calibration.py` (isotonic/temperature scaling, ECE), measured vendor latencies, full `/adr setup`, AgentRewardBench judge calibration, start of the labelling protocol, default budgets set from measurements.
- **M3: Coding benchmark and first report.** SWE-bench Pro, a SWE-rebench window and our own tasks. All arms from the blog, at least 3 seeds, McNemar's test and paired bootstrap, and a published report on success, harm, cost and latency.
- **M4: Critic, pentest and browsing.** `critic/` with the Objection contract and a single round, the SDK adapter (Strix, Jev Ultrafast), CVE-Bench, the WebArena-Verified hard subset through BrowserGym, the `adr ui` viewer, and OTel export to LangSmith and Langfuse.
- **M5: Learning loop.** `policy/learner/` (mine, propose, try, gate, keep), held-out gating and a replay-based regression suite.
- **M6: Further adapters and candidate suites.** DeepSeek Harness and Codex adapters per the spike, plus scoping for the compliance and infra suites.

## Critical files (new)
- `adr/core/{events,verdict,claims,session,capability}.py`
- `adr/record/{store,artifacts,redact}.py`
- `adr/gate/rules.py`, `adr/claims/{decompose,graph,reconcile}.py`
- `adr/verify/{router.py,deterministic/}`, `adr/intervene/{compose,guardrails}.py`
- `adr/adapters/{claude_code,replay}/`, `plugin/`, `adr/cli.py`
- `adr/policy/default.yaml`, `docs/05-adapter-capability-matrix.md`

## Verification
- `uv run pytest`: model round-trips, downgrade matrix, graph propagation (property tests), guardrails, parsers, and replaying the fixtures against snapshot records.
- `uv run lint-imports` enforces the adapter boundary.
- Fail-open: kill the daemon, then run `echo '<fixture>' | adr hook pre_action`. It should return allow and record the event as unchecked.
- End to end: install the plugin locally, run Claude Code on `eval/tasks/coding/async_upload`, and confirm that `/adr status` shows the graph, that a premature stop is blocked at gate level and only advised at advise level, and that `adr report` renders the run.
- Benchmark smoke test: `adr eval --suite coding --arms off,advise,gate --seeds 1` on 3 tasks finishes and writes paired results.

## Open items carried forward (not blocking M0–M1)
- Who authors our own tasks.
- Decision-model access and terms.
- Who does the labelling.
- Whether the IM8 code-fix eval set feeds the coding suite.
