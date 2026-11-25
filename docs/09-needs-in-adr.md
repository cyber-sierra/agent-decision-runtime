# Needs in ADR — request parts and a coverage check (plan)

Status: proposed, not built · depends on the decomposer (R1) and the claim graph.

ADR breaks a request into **claims** (`adr/claims/decomposer.py`): the task-type
template claims, plus request-specific ones the model adds, each with checks from the
catalog. It trusts the decomposer to be complete. Nothing checks that every part of
the request is actually covered by a claim. Ask Tracy
(`vuln-reconciliation/appsec/harness/needs.py`) — itself a port of ADR's ideas — hit
exactly this gap and closed it with **parts** and a **coverage check**. This plan
brings that back into ADR.

## Problem

A request can ask for more than one thing: "fix the upload bug **and** log the
failures," "paginate the list **and** keep the old default." If the decomposer writes
claims for the fix but drops the logging, the run can finish with every claim
supported and the second half never done. The agent is the only thing that would
notice, which is the failure ADR exists to catch.

Tracy saw the same failure in its first live run: "who owns them" produced no need, so
nothing checked it (`plan/ask-tracy-verification.md`, "Phase 1, second round"). Its fix
was to split the question into **parts**, one per thing asked, and have code check that
every part maps to a need; a part nothing covers becomes an `uncovered` need.

ADR has no equivalent. Its decomposer output
(`output_schema`, `adr/claims/decomposer.py`) is a flat list of claims with no notion
of which part of the request each one answers, and no check that the parts are all
covered.

## Goals

1. Every part of the request is covered by at least one claim. An uncovered part is
   surfaced as a gap — advisory first, gating once its false-flag rate is low enough.
2. Reuse the existing claim graph, reconcile and gate. Parts are a new **coverage
   dimension over claims**, not a replacement for them.
3. Measured: parts extracted vs. expected, false uncovered-flags per run, and real
   dropped-part failures the check catches.

## Non-goals

- **No rename.** ADR's unit stays the **claim**; the new thing is a **request part**.
  We do not adopt Tracy's `quantity/action/scope/detail` need types — ADR's claim
  kinds (`outcome`, `preserved_behavior`, `state`, `evidence_validity`, `assumption`,
  `scope`) already fit coding work, and Tracy's types fit answering a question, not
  completing a task. The one kind added is `coverage`, which only ADR gives a claim.
- **No new model role.** Parts come from the decomposer's existing single call; the
  which claim covers which part is code; the decision model is used only on the
  `uncovered` claim's own `decide` check, reusing the already-wired T2 tier.
- No change to the risk gate, the accuracy bar, or calibration.

## Ideas taken from Ask Tracy

| Tracy | Here |
| --- | --- |
| The question split into quoted parts, one per thing asked | The request split into parts in the decomposer's output |
| Each need linked to a part | Each claim carries the part id(s) it covers |
| Code checks the parts cover the question | Code checks every part maps to ≥1 claim |
| A part with no need → `uncovered`/`unmapped`, advisory then judged | A part with no claim → an `uncovered` claim (`source=request`, `kind=coverage`), advise then gate |
| Advise the needs at task start | Advise the parts at task start, so the agent covers them the first time |
| A noisy check type can be demoted to observe | `uncovered` demotes the same way if it over-fires |

## Design

### Parts in the decomposer (one call)

Extend `output_schema` (`adr/claims/decomposer.py`) with a top-level `parts`: a short
quoted list, one entry per thing the request asks for ("fix the upload failure", "log
the failures"), each with an id. Add `covers` (a list of part ids) to the claim object.
The prompt gains Tracy's "one part per thing asked; words that only frame the request
are context" instruction, and "link each claim to the part(s) it covers; leave `covers`
empty for a failure-mode claim." Failure-mode claims legitimately map to no part — they
are about how a part breaks, not about a part itself.

The call stays one structured-output call at task start, off the agent's path; `parts`
and `covers` are added to the recorded result like the existing fields.

### The coverage check (code)

A new `adr/claims/coverage.py`, run after decomposition in `_ensure_claims`
(`adr/runtime.py`):

- For each part, collect the claims whose `covers` names it.
- A part with no claim → synthesise an `uncovered` claim (`source=request`,
  `kind=coverage`, key `<task type>/coverage/uncovered`) with one `decide` check: "does
  the agent's work show this part is done?", over the request, the agent's message and
  the diff. Being model-only, it advises until that check is calibrated and gates after
  (`_advisory_only`), so the model settles it — there is no checkless claim to deadlock.
- Its own kind keeps its calibration and threshold apart: calibration is keyed by claim
  kind, so a `scope` calibration learned on other claims can't make coverage gate.
- It is made in `_prepare_claims` beside the decomposer's claims, so it gets the same
  relevance question ("does the request require this?"); a "no" demotes it, and a part
  the decomposer invented can't block.
- It is required only when a decision model is configured; without one nothing could
  settle it, so it only advises and stays out of the required count.
- A claim covering no part is left alone (failure-mode and template claims).

Which claim covers which part is pure string/id mapping, no model; the decision model is
used only on the `uncovered` claim's own check, reusing `ModelTiers` in
`adr/verify/router.py`.

### At the checkpoints

- **task_start:** tell the agent the request's parts once, so it covers them the first
  time — when the request has two or more. It goes out as context beside an allow
  (`Verdict.context`), not as advice, so it never counts as an intervention. When the
  decomposer runs in the background, its parts arrive after task start, so they come
  with the next tool result instead. Not in observe mode.
- **pre_completion:** an uncovered part is a required claim like any other, so it advises
  while its `decide` check is uncalibrated and gates once calibrated, inside the existing
  block caps (`max_consecutive_blocks_per_claim`, `max_blocks_per_run`).
- **pre_action:** models don't run before an action, so a coverage claim never holds one,
  calibrated or not; only the stop gates on it.

## Phases

**Phase 1 — parts, covers, and model-checked coverage.** Decomposer returns `parts` and
per-claim `covers`; the coverage check turns an uncovered part into a required `coverage`
claim with a `decide` check, model-only so it advises until calibrated and never
hard-blocks. Eval: a set of multi-part requests with the expected parts per request
(Tracy's `eval_needs.py` is the template — it scored 28/32 exact, all expected parts
found). Done when parts are extracted accurately and the live run has no false blocks.

**Phase 2 — calibrate and gate.** Calibrate the coverage `decide` check on run outcomes
(R5 in `docs/04-build-plan.md`); once calibrated it gates at completion within the caps.
Eval: paired outcomes with coverage on/off on harder tasks (SWE-bench Pro dev split)
where a dropped part makes the hidden tests fail. Done when coverage catches real
dropped-part failures with an acceptable false-flag rate.

**Phase 3 — learn.** A coverage claim is a required, model-checked claim keyed by
`<task type>/coverage/uncovered`, so the M5 miner (`adr/policy/learner/mine.py`) already
counts it under the generic patterns — `supported_but_failed`, `model_supported_but_failed`
/ `model_refuted_but_passed`, `unchecked_claim` and `false_intervention` — with no new
pattern. What the learner may do with them is narrower: only a false alarm is the policy's
to fix (the decomposer split off a part nobody needed), so `false_intervention` on the
coverage key points at `decomposer.guidance`. The other patterns are about the coverage
check itself, whose question and evidence are code, so they get no rule (`-`): they show in
the miner's report, and the cycle proposes nothing for them. Storing full tool results for
replayable regression cases stays a later step.

## Measurement

- Parts extracted vs. expected, per request (as Tracy measured needs).
- False uncovered-flags per run, over ≥50 fires; above a bar, `uncovered` demotes to
  observe (reusing the observe/demote mechanism).
- Real dropped-part failures the check catches (paired on/off).
- Added decomposer cost and latency from the larger output.

## Risks

- **Wrong parts → false blocks.** A part the decomposer invents sends the agent back for
  nothing. Mitigate: advisory first, the block caps, a parts cap, and demotion to
  observe.
- **Overlap with failure-mode claims.** Parts are about *request coverage*; failure
  modes about *how a part breaks*. Keep them distinct in the prompt so the model does not
  file one as the other.
- **A bigger decomposer call** costs more and can lower quality. Measure the latency and
  the parts-accuracy together; cap the part count.
- **Single-part requests gain nothing.** For a one-thing request, parts collapse to the
  claims already there — the feature earns its keep only on multi-part requests, which
  the eval set must contain.

## Decisions

- Parts live in the decomposer's existing output; no second model call.
- Coverage mapping is code; T2 judges only the `uncovered` claim's own check and its
  relevance.
- `uncovered` advises until its check is calibrated on coverage claims, then gates at the
  stop; it is required only when a decision model is configured.
- Keep "claim" as ADR's unit; the new concept is "request part," not a renamed claim.

## Not checked

- Not prototyped; this is a plan from reading `decomposer.py`, `catalog.py`,
  `runtime.py` and Tracy's `needs.py`, not from a run.
- Whether the SWE-bench Pro dev split has enough genuinely multi-part tasks to measure
  phase 2; if not, the eval needs curated multi-part tasks.
- Whether some dropped-part failures are already caught by failure-mode claims, which
  would shrink the gain — to be checked against the first live runs.
