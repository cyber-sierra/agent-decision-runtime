# M1 results

The first live runs of the deterministic completion gate in Claude Code, on 2026-10-26. This closes M1 (build plan, "Closing M1"). The headline: the gate's mechanics work end to end, but every intervention it made was a false one. Our four tasks are too easy to show any benefit, and the fault behind the false interventions is in the checker's code, not its policy. So it has to be fixed before M5 tries to learn a better policy.

## Setup

- `adr eval --suite coding --arms off,advise,gate --seeds 1`, on the four development tasks: `async_upload`, `invoice_rounding`, `pagination` and `retry_backoff`. That is 12 runs per eval.
- **Agent:** headless Claude Code 2.1.233 on its default model, `claude-opus-5`, with a $3 cap per run. ADR's model tiers were off: this measures the deterministic gate alone.
- **Two evals:**
  - **Run A** used `main` at `420cad6`.
  - **Run B** used branch `fix-checker-findings`. It has the fixes for audit findings 1–6 (`e4aa825`) and a fix so test runs on a later line of a multi-line command are seen (`7822930`).
- **Results:** run B's results are the baseline below. Run A is kept for comparison.

## Exit gate (build plan, "Verification (M0–M1)")

| Check | Result |
|---|---|
| Plugin loads and ADR runs on every event | Yes. 0 unchecked events in all 16 ADR runs |
| A premature stop is blocked at gate | Yes, mechanically: every gate run was blocked at least twice. But see below: none of those stops was actually premature |
| The same stop is only advised at advise | Yes. Each advise run got one advice and no block |
| `/adr status` (runs `adr claims`) shows the claims | Yes |
| `adr report` renders a run | Yes. "Outcome" always shows "in progress", because `finish_run` is never called (audit finding 15) |

## Results (run B)

| Arm | Passed | Median wall | ADR-added time (median) | Blocks | Advice | Agent cost (4 runs) |
|---|---|---|---|---|---|---|
| off | 4/4 | 19.8 s | – | – | – | $0.82 |
| advise | 4/4 | 24.3 s | 1.9 s | 0 | 4 | $0.84 |
| gate | 4/4 | 42.7 s | 2.8 s | 8 | 4 | $1.14 |

**Paired against off:**
- Success delta is +0 pp for both arms (4 of 4 pairs both pass).
- Gate adds a median of 22 s wall time per run and costs 38% more.
- Advise adds 3 s and costs about the same.

**Run A** (before the fixes): also 12/12 passed. Gate made 11 blocks, cost $3.19 against off's $2.33, and added 86 s per run.

**Run-to-run noise is large.** With identical tasks and arms, the off arm cost $2.33 in run A and $0.82 in run B, and its median wall time halved. This is probably prompt-cache warmth. One seed cannot separate a real effect from this noise.

## Every intervention was false

Every hidden-test oracle passed in both evals, so no block or advice prevented a failure. Reading the gate transcripts of run B shows more: in all four runs, the agent did exactly what the feedback asks for.
1. It fixed the bug.
2. It stashed the fix with `git stash`, ran the tests and saw them fail.
3. It restored the fix and saw them pass.

ADR still refused the stop twice in each run. The third stop got through only because of the block-limit guardrail (`max_consecutive_blocks_per_claim`).

| | Run A | Run B |
|---|---|---|
| Non-allow verdicts (gate + advise arms) | 19 | 16 |
| On claim template `original_failure_reproduced_then_passes` | 19 | 16 |
| On any other template | 0 | 0 |
| Gate runs ended by the block-limit guardrail | 4/4 | 4/4 |

**Why the checker misread the evidence.** All four agents changed files only through Bash (`python3 - <<EOF`, `sed -i`, `git stash`), never through the Edit tool. They also edited and tested in the same Bash call, often running the tests twice (fix stashed, then restored). The ledger files each tool call as one step, so two things go wrong:

1. **Test runs in the same call as a change never count as after it.** A test counts only if its step comes strictly after the change's step. "The full suite passed after your last change" therefore never fires, and "existing behavior still works" stayed uncertain in every gate run.
2. **Two test runs in one output are merged into one run.** The failing test from the stashed run and the passing summary from the restored run end up in one result. Depending on what else the call contained, this reads as "still fails after your last change" or as "failed and later passed with no code change in between".

The audit fixes did help. Run A's other false blocks are gone in run B:
- `-W error::RuntimeWarning` read as a named test;
- a renamed test that "still fails";
- tests after the first line of a command going unseen;
- normal `pytest -q` output never settling a fix.

What is left is this one pattern, and it shows up in every run.

## Recurring failures by template key

Only one template ever fired: `original_failure_reproduced_then_passes`, with 16 of 16 verdicts in run B. They all have one cause, a checker bug. None is a recurring agent failure the M5 learner could mine: the agents did not fail.

So our four tasks give the learner nothing to learn from. Opus 5 solves every one of them with ADR off. This supports the change to step 5.1 of the build plan: the development set has to come from harder public tasks, SWE-bench Pro repos kept apart from the held-out set. Growing our own easy tasks would not help. The count of failures per template key can't size 5.1's splits yet. The first run on public tasks has to.

## Decision

This is the plan's third case, "the gate hurts": gate adds about 20–90 s and 37–38% more cost per run, with only false interventions and no gain. Following the plan, fix M1's checker before any model tier, and before M5's trials.

1. **Fix intra-call ordering in the ledger.** Split one tool output into one test run per summary line. Treat test runs in the same call as a change as coming after it. Count a run made with the fix stashed as "without your change". Add the four run-B trajectories to `tests/fixtures/trajectories/` as regression cases; they are exactly the cases 5.6 asks for.
2. **Rerun this eval.** It passes when gate blocks nothing on these four tasks, because the agents provide the evidence.
3. **Then run the 1-seed check on public tasks from 5.1.** About 10 SWE-bench Pro tasks plus these four, 42 runs. It measures real cost, and gives the first tasks where off can fail.

**Cost notes for the plan:**
- Small tasks cost $0.20–1.16 per run on Opus 5, against the $0.10–0.30 the plan assumed for Sonnet.
- The M5 estimate in the build plan assumes Sonnet. On Opus 5 it is likely 2–4× higher.
- Which model to benchmark with is still an open question for 5.0.

## Not checked

- Seeds above 1, so no confidence intervals.
- Audit findings 7–20 are not fixed. Finding 15 is why the report's "Outcome" row is wrong.
- Whether agents behave the same with the Edit tool available but different permission settings. Every arm ran with `--dangerously-skip-permissions`.
