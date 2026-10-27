# M1 results

The first live runs of the deterministic completion gate in Claude Code, on 2026-10-26 and 27. This closes M1 (build plan, "Closing M1").

The headline:
- The gate works end to end.
- After two rounds of fixes, its false interventions are down from 19 to 1.
- The blocks that remain ask for something the agent really hadn't shown yet: that the test fails without the fix.
- None of the blocks changed an outcome. Our four tasks are too easy: Opus 5 solves all of them with ADR off.

## Setup

- `adr eval --suite coding --arms off,advise,gate --seeds 1`, on the four development tasks: `async_upload`, `invoice_rounding`, `pagination` and `retry_backoff`. That is 12 runs per eval.
- **Agent:** headless Claude Code 2.1.233 on its default model, `claude-opus-5`, with a $3 cap per run. ADR's model tiers were off: this measures the deterministic gate alone.

| Eval | Code | What changed before it |
|---|---|---|
| A | `main` at `420cad6` | – |
| B | `7822930` | Audit findings 1–6 fixed; test runs on any line of a multi-line command are seen |
| C | `4f27ac2` | Changes and test runs inside one Bash call are ordered; shell redirections like `2>&1` are not test paths |
| D | `c2b73ac` | Test runs with the fix stashed count as before the change |

Run D is the baseline below. Runs A–C show what each fix did.

## Exit gate (build plan, "Verification (M0–M1)")

| Check | Result |
|---|---|
| Plugin loads and ADR runs on every event | Yes. 0 unchecked events in all 32 ADR runs |
| A premature stop is blocked at gate | Yes. In 3 of 4 gate runs (run D) the first stop came before any test was seen failing without the fix. It was blocked, the agent showed the failure, and the next stop was allowed with both claims supported |
| The same stop is only advised at advise | Yes. Same claim, advice instead of a block |
| `/adr status` (runs `adr claims`) shows the claims | Yes |
| `adr report` renders a run | Yes. "Outcome" always shows "in progress", because `finish_run` is never called (audit finding 15) |

## Results (run D)

| Arm | Passed | Median wall | ADR-added time (median) | Blocks | Advice | Agent cost (4 runs) |
|---|---|---|---|---|---|---|
| off | 4/4 | 22.2 s | – | – | – | $0.81 |
| advise | 4/4 | 23.5 s | 2.3 s | 0 | 3 | $0.85 |
| gate | 4/4 | 34.5 s | 2.4 s | 3 | 0 | $0.95 |

**Paired against off:**
- Success delta is +0 pp for both arms (4 of 4 pairs both pass).
- Gate adds a median of 14 s wall time per run and costs 17% more: the extra turn after a block.
- Advise adds 1 s and costs 4% more.

**Run-to-run noise is large.** With identical tasks and arms, the off arm cost $2.33 in run A and $0.79–0.82 in runs B–D, and its median wall time halved. This is probably prompt-cache warmth. One seed cannot separate a real effect from this noise.

## What each fix did

Every hidden-test oracle passed in every run, so no block or advice prevented a failure. A verdict counts as false here when the evidence ADR asked for was already in the run.

| | A | B | C | D |
|---|---|---|---|---|
| Gate blocks | 11 | 8 | 4 | 3 |
| Gate runs ended by the block limit (`max_consecutive_blocks_per_claim`) | 4/4 | 4/4 | 0/4 | 0/4 |
| Gate runs ending with both claims supported | 0/4 | 0/4 | 4/4 | 4/4 |
| Non-allow verdicts, gate and advise arms | 19 | 16 | 8 | 6 |
| False ones, from the transcripts | 19 | 16 | 3 | 1 |
| Gate: extra cost / added median wall vs off | +37% / +86 s | +38% / +22 s | +24% / +11 s | +17% / +14 s |

**A to B: the audit fixes.** These were false readings of the test evidence:
- `-W error::RuntimeWarning` read as a named test;
- a renamed test that "still fails";
- tests after the first line of a command going unseen;
- normal `pytest -q` output never settling a fix.

**B to C: one Bash call, many steps.** The agents never used the Edit tool. They edited through Bash (`python3 - <<EOF`, `sed -i`) and checked the fix in the same call: tests with the fix stashed (fail), then restored (pass). The ledger filed the whole call as one step, so three things went wrong:
- test runs never counted as after the change;
- the two runs merged into one;
- `pytest -q 2>&1` counted as a targeted run, so "existing behavior still works" never became supported.

**C to D: stash, fail, pop, no rerun.** Three runs in C ended with `git stash pop` and no test after it. ADR treated the pop as a fresh change with no test after it. Runs between a stash and its pop now count as before the change, and the run before the stash covers the restored code.

**The four gate runs from B are now regression fixtures** (`tests/fixtures/trajectories/eval_*_stash_check.jsonl`). Replayed at gate, both claims are supported in each.

## What remains in run D

| Verdict | Count | Correct? |
|---|---|---|
| "Passed, but no test was seen failing before your change" at the first stop (3 gate blocks, 2 advise) | 5 | Yes: the agent had not shown the test failing without the fix. After the block it did, and the stop was allowed |
| `find .adr ... -exec cat` flagged as changing ADR's own record | 1 | No: the command only reads. The protection rule matches any `.adr` path, read or write |

So the checker now reads these agents' evidence correctly. Whether the policy should ask for the failing run at all is a separate question. On these tasks the agents' fixes were right without it, so each block cost a turn and changed nothing. That is the kind of question M5's learner is for, and it needs tasks where ADR off can fail before it has an answer.

## Recurring failures by template key

| | A | B | C | D |
|---|---|---|---|---|
| `original_failure_reproduced_then_passes` | 19 | 16 | 8 | 5 |
| `protected_adr_state` (pre-action guardrail) | 0 | 0 | 0 | 1 |
| Any other template | 0 | 0 | 0 | 0 |

None of these is a recurring agent failure the M5 learner could mine, because the agents did not fail. Our four tasks give the learner nothing to learn from.

This supports the change to step 5.1 of the build plan: the development set has to come from harder public tasks, SWE-bench Pro repos kept apart from the held-out set. Growing our own easy tasks would not help. The count of failures per template key can't size 5.1's splits yet. The first run on public tasks has to.

## Decision

M1 closes, and M5 can start.

- **The checker is fit for M5.** On these runs it reads the evidence correctly, and its remaining interventions follow the policy as written. Gate's cost here is 17% and 14 s per run, all of it from asking for the failing run.
- **The next step is 5.0, then the 1-seed check from 5.1.** About 10 SWE-bench Pro tasks plus these four, 42 runs. It measures real cost and gives the first tasks where ADR off can fail. Until then, no number here says whether the gate helps.
- **The `.adr` read false positive is fixed** (after run D). `find -exec` is now judged by the command it runs, so `find .adr ... -exec cat` is a read and no longer protected; `-exec sed -i` on `.adr` still is.
- **Audit findings 10–12 should be fixed before any public benchmark result:**
  - 10: the oracle bypass;
  - 11: the oracle and other arms being readable;
  - 12: API errors scored as failures.

  The 1-seed check is not published, so they don't block it.

**Cost notes for the plan:**
- Small tasks cost $0.19–1.16 per run on Opus 5, against the $0.10–0.30 the plan assumed for Sonnet.
- The M5 estimate in the build plan assumes Sonnet. On Opus 5 it is likely 2–4× higher.
- Which model to benchmark with is still an open question for 5.0.

## Not checked

- Seeds above 1, so no confidence intervals.
- Audit findings 7–20 are not fixed. Finding 15 is why the report's "Outcome" row is wrong.
- Runs where the agent uses the Edit tool. Every arm ran with `--dangerously-skip-permissions`, and these agents edited only through Bash. The Edit path is covered by unit tests only.
- jest and go tests in one Bash call: the per-run split is for pytest output only.
