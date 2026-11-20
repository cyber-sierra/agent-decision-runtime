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
  completing a task.
- **No new model role.** Parts come from the decomposer's existing single call; the
  coverage check is code. A borderline "does this claim cover this part?" may use the
  already-wired T2 decision model, advisory until calibrated.
- No change to the risk gate, the accuracy bar, or calibration.

## Ideas taken from Ask Tracy

| Tracy | Here |
| --- | --- |
| The question split into quoted parts, one per thing asked | The request split into parts in the decomposer's output |
| Each need linked to a part | Each claim carries the part id(s) it covers |
| Code checks the parts cover the question | Code checks every part maps to ≥1 claim |
| A part with no need → `uncovered`/`unmapped`, advisory then judged | A part with no claim → an `uncovered` claim (`source=request`, `kind=scope`), advise then gate |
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
- A part with no claim → synthesise an `uncovered` claim: `source=request`,
  `kind=scope`, `required` true, text naming the part, `do` = "the request asks for
  <part>; show it is done." It settles only when a claim covers the part (the agent
  added work and the next decomposition maps to it) or the agent shows it directly.
- A claim covering no part is left alone (failure-mode and template claims).

This is pure string/id mapping, no model. A borderline case — a claim whose text may or
may not cover a part — can be sent to the T2 decision model as one yes/no ("does this
claim's evidence cover this part?"), reusing `ModelTiers` in `adr/verify/router.py`;
like every model verdict it only advises until calibrated.

### At the checkpoints

- **task_start:** advise the agent of the parts, as ADR already advises claims, so it
  covers them the first time (`do` text lists the parts).
- **pre_completion:** an uncovered part is a gap, surfaced by the same path as any
  unsupported required claim (`adr/runtime.py` gap list). Advisory in phase 1; gating in
  phase 2, inside the existing block caps (`max_consecutive_blocks_per_claim`,
  `max_blocks_per_run`).

## Phases

**Phase 1 — parts + advisory coverage.** Decomposer returns `parts` and per-claim
`covers`; the code coverage check runs; uncovered parts show as advice and never block.
Eval: a set of multi-part requests with the expected parts per request (Tracy's
`eval_needs.py` is the template — it scored 28/32 exact, all expected parts found).
Done when parts are extracted accurately and the live run has no false blocks.

**Phase 2 — gate + model tiebreak.** Uncovered parts gate at completion within the caps;
a borderline part-coverage question may go to T2, advise until calibrated. Eval: paired
outcomes with coverage on/off on harder tasks (SWE-bench Pro dev split, R5 in
`docs/04-build-plan.md`) where a dropped part makes the hidden tests fail. Done when
coverage catches real dropped-part failures with an acceptable false-flag rate.

**Phase 3 — learn.** Feed `uncovered_but_passed` (flagged a part the run passed anyway)
and `covered_but_failed` (every part covered, hidden tests failed) into the M5 miner
(`adr/policy/learner/mine.py`), so the learner can tune the parts prompt and the
coverage threshold through the policy, under the existing trial-and-keep cycle.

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
- Coverage is code-first; T2 only for borderline mapping, advisory until calibrated.
- `uncovered` advises until its false-flag rate clears the bar, then gates.
- Keep "claim" as ADR's unit; the new concept is "request part," not a renamed claim.

## Not checked

- Not prototyped; this is a plan from reading `decomposer.py`, `catalog.py`,
  `runtime.py` and Tracy's `needs.py`, not from a run.
- Whether the SWE-bench Pro dev split has enough genuinely multi-part tasks to measure
  phase 2; if not, the eval needs curated multi-part tasks.
- Whether some dropped-part failures are already caught by failure-mode claims, which
  would shrink the gain — to be checked against the first live runs.
