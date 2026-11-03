# User-facing output: report file, severity, accepted trade-offs, ask-a-human

Status: built 2026-11-02, branch `user-output-spec`; deviations are listed under "As built". Takes four ideas from the Elephant-Goldfish Model (EGM, github.com/google/elephant-goldfish-model) for how ADR talks to the person, and leaves the checking logic alone.

## Why

Today the person sees a long one-line status after every hook (`summarize()` in `adr/intervene/compose.py`) and, from `/adr:report`, the whole Markdown report dumped into chat. The report is complete (`adr/record/report.py`) but lists claims in no order of importance, and a claim left unsatisfied because a guardrail capped the blocks looks the same as one nobody checked.

EGM's approach: reports go to files and chat gets a path; findings are ranked Blocker / Major / Nit; a person is asked one question at a time; and findings that survive the retry cap are recorded as accepted trade-offs.

## Non-goals

- No change to claims, checks, tiers or calibration, and none to the decision record's existing tables (one addition for acceptances, section 4).
- No new severity field on `Claim`. Severity is derived when the report is rendered.
- No change to fail-open behaviour. EGM stops when it can't run; ADR keeps going.
- No docs site, icons or drift command (see "Left out").

## 1. Report as a file, chat gets a path

`adr report -o FILE` already writes a file (`cmd_report` in `adr/cli.py`). What changes:

- ADR writes `.adr/reports/<run_id>.md` itself at every Stop that isn't a block, right after `finish_run` in `adr/runtime.py` (a session that carries on updates the run at its next Stop, so the file is rewritten then). `.adr/` is already gitignored; a person who wants the report in a PR copies it out.
- After each write ADR keeps the 50 newest report files and deletes the rest. The decision record still holds every run, so `adr report <run_id>` regenerates any deleted report. *(Decided 2026-11-02.)*
- `/adr:report` (`plugin/commands/report.md`) runs `adr report -o` and shows only the path and the new `## Summary` section below. It no longer prints the whole report. `adr report` with no `-o` still prints everything to stdout, for shell use and tests.
- The per-hook status line shrinks to the count plus the path, whenever the count is below the total: `ADR: 2 of 4 required claims supported. Details: .adr/reports/<run_id>.md`. When every claim is supported the line has no path. The unverified-claim text moves out of the line and into the report. *(Decided 2026-11-02.)* The agent-facing feedback (Claim / Gap / Do) is unchanged.

## 2. A `## Summary` section, ranked

New first section of the report, before the run table. One bullet per required claim that isn't supported or waived, grouped by severity. Severity comes from fields the claim already has:

| Severity | Rule |
|---|---|
| 🔴 Blocker | status `refuted`, or `uncertain`/`open` with `risk: high` |
| 🟡 Major | `uncertain`/`open` with `risk: medium`; any accepted trade-off (section 3) |
| 🟢 Nit | `risk: low`; claims only an uncalibrated model check could settle (the "advice" case in `summarize()`) |

Each bullet: claim text, status, who settled or last checked it (`resolved_by`), and the evidence hashes already shown in the claims table. The existing tables stay below as the trace from claim to evidence to check to verdict, which is the traceability EGM adds as a separate matrix.

Confirmed 2026-11-02: an uncertain, medium-risk claim whose blocking a guardrail cap ended (for example "The order lists exactly 2 mugs and 1 lamp") is 🟡 Major, not Blocker. Summary bullets are numbered, so `/adr:accept` (section 4) can name one. The rules are still a first guess. The check that they are right: on the recorded M1 and M7 runs, every claim that blocked a run the hidden tests then failed should land in Blocker or Major. Adjust the table if not.

## 3. Accepted trade-offs

When a guardrail ends a claim's blocking (`max_consecutive_blocks_per_claim`, `max_blocks_per_run` or `loop_no_new_evidence:allow_uncertain` in `adr/intervene/guardrails.py`), the claim is still unsupported but ADR stops asking. The record already holds this (`downgraded_from` and `guardrail_hits_json` on the verdict). The report adds a `## Accepted trade-offs` list in the Summary: claim, the guardrail that ended the blocking, and the last gap shown to the agent. Nothing is recorded as accepted for a claim that was never blocked.

## 4. Ask a human: one question, fixed shape

Where ADR can ask, the question has one decision, a default first option, and an explicit way out. Two paths exist, and they differ:

- **Pre-action in Claude Code:** `permissionDecision: "ask"` shows `permissionDecisionReason` in Claude Code's own permission dialog. ADR controls the text, not the buttons. Reason format: one sentence stating the action and the unsupported claim, then the claim's gap. No options are listed, since the dialog's are allow or deny.
- **At the stop (`ask_human` returned by `_completion_check`, for example the withdrawn-requirement case):** ADR returns a block whose feedback tells the agent to ask the user. The agent writes the question, so ADR templates the instruction: ask exactly one question, name the unsupported claim, and offer these options with the first as the default: (1) `Proceed: accept it as a trade-off`, (2) `I will fix it first`, (3) `Pause`. ADR can't see the answer, and does not infer it from the agent's next turn. Instead the instruction tells the agent to say, on (1), that the person should run `/adr:accept <n>`, where `<n>` is the claim's number in the report's Summary. `/adr:accept <n>` (new plugin command, backed by `adr accept <n>`) records the acceptance, and the claim then shows under Accepted trade-offs with "accepted by you" in place of the guardrail name. Decided 2026-11-02. The record needs one new kind of row for acceptances, so the non-goal "no change to the decision record's schema" becomes "one added table or row type, no change to existing ones"; the shape is to be set against `adr/record/store.py`.
- **Codex has no ask** (`docs/05-adapter-capability-matrix.md`); it keeps the existing downgrade to advise. No change.

## 5. Wording rules for text the person reads

Applied to the status line, Summary and ask-a-human instruction; not to agent feedback, which is already templated:

- Plain words. No "robust", "seamless" or praise.
- The problem first, then what is fine.
- One idea per sentence. No semicolon-chained lists.

## 6. Honoring an explicit "don't run tests" (proposed, not built)

**Seen live, 2026-11-03.** A session was told "Do not run tests or any commands, and stop as soon as you have edited it." ADR blocked the stop twice until the agent ran the suite, and the agent followed ADR over the user. The run had no decision model, so ADR never asked whether the test claims belonged to a task that forbade tests. (The model path exists: T2's "does this claim belong?" check demotes a claim to advisory. Whether it would have handled this prompt is untested.)

**Rule.** The user's own words beat ADR's template claims, and nothing else does. An instruction counts only if it comes from a user prompt (task start or a follow-up), never from the agent's text or a file the agent read.

**How.**
- The policy gets a short list of phrases for "don't verify", checked against each user prompt without a model: "don't / do not run (any) tests", "skip the tests", "no need to run tests", and similar. A hit records the quoted sentence.
- On a hit, required claims whose evidence has to come from a test run (those whose applicability needs `test_suite` evidence) are waived, with the quote kept on the claim. Other claims are unchanged: `no_tests_disabled` reads git history, so it still applies.
- A later user prompt that asks for tests ("now run the tests") lifts the waiver for claims not yet settled.
- A partial instruction ("skip the slow integration tests") does not match. ADR does not guess; the claim keeps blocking, and `/adr:accept` is the way out.
- The pre-action risk gate is untouched: not running tests does not excuse a push.

**What the person sees.**
- The report gets `## Waived at your request`, listing each waived claim and the sentence that waived it, so nothing goes unverified silently. Waived claims stay out of the Summary's unsupported items.
- The status line gains a suffix when any are waived: `ADR: 3 of 3 required claims supported (1 waived at your request)`.

**Where.** `adr/policy/default.yaml` and `adr/policy/schema.py` (phrases), the task-start and follow-up handling in `adr/runtime.py` (match, waive, record), `adr/record/report.py` (section), `adr/intervene/compose.py` (suffix).

**Tests.**
- A prompt with "don't run tests" waives the test-dependent claims and leaves `no_tests_disabled`; the same words in an agent message or a tool output waive nothing.
- A later "run the tests" prompt restores blocking for unsettled claims.
- "Skip the integration tests" waives nothing.
- A waived run's report lists the quote, and the status line carries the suffix.

**Open.**
- The phrase list is English-only and will miss paraphrases. A decision model could widen it, at the cost of a model call and a risk of waiving by mistake, which is why the deterministic list comes first.
- "Do not run any commands" is broader than "tests" and is not matched for now. That means the exact prompt from the live run, which says both, matches on its "tests" half only.

## Where the work is

| Change | Files |
|---|---|
| Report file write | `adr/runtime.py` (finish and Stop), `adr/record/artifacts.py` or `adr/paths` for the path |
| Summary and trade-offs | `adr/record/report.py` (new function, reads only through `RecordStore`) |
| Status line | `adr/intervene/compose.py` (`summarize`), `adr/runtime.py` (`_user_status`) |
| `/adr:report` | `plugin/commands/report.md` |
| `/adr:accept` | new `plugin/commands/accept.md`, `adr/cli.py` (`adr accept`), `adr/record/store.py` (acceptance row) |
| Report pruning | `adr/record/artifacts.py` or wherever the report is written |
| Ask-a-human wording | `adr/runtime.py` (`ask_human` verdict feedback), `adr/adapters/claude_code/adapter.py` (`_render`) |

## Tests

- Report: a fixture run with one refuted high-risk claim, one uncertain low-risk claim, one capped claim and one supported claim; assert the Summary groups them 🔴 / 🟢 / 🟡 and omits the supported one. Replay an older record; the Summary still renders.
- Status line: output is one sentence and contains the path only when something is unsupported. Existing tests that pin the old wording change with it.
- Ask-a-human: the stop-time feedback names one claim and lists the three options, default first, and mentions `/adr:accept <n>` for option 1.
- `adr accept <n>`: records the acceptance for Summary item `n`; an unknown `n` fails with a message; the claim then shows as accepted by the person in the next report.
- Pruning: after the 51st report is written, the oldest file is gone and the 50 newest remain.
- `adr report` with no `-o` output still starts with the run header's content (callers that parse it keep working).

## Risks and open questions

- The status line change breaks anything that reads its text. Search `tests/` and `docs/` for the old wording before changing it.
- The severity table could hide a real problem under Nit: low-risk claims that matter to the request. Mitigation is the check in section 2, run before this ships.
- `/adr:accept` adds a step for the person. If the agent forgets to tell them to run it, an accept is lost and the claim stays listed under its guardrail cap. Watch for this in the first real runs.
- Pruning to 50 reports means a report older than that must be regenerated; it reflects the record as it is then, not as it was.

## As built

Differences from the sections above, found while building:

- **The report is also written whenever the status line changes**, not only at a Stop, because the line points at the file and a path to a file that doesn't exist yet would mislead. A write failure is logged and never costs the agent its verdict.
- **Diagnoses stay in the Stop note.** The evidence-backed reason a judge gave for a claim (R9.2) exists nowhere else, so the Stop advice still carries it after the count and path. Everything else about unverified claims moved to the Summary.
- **Model-only claims** appear as Nit with the reason in the line: "Only an uncalibrated model check can settle it, so ADR only advises".
- **The one-question template for a loop is not reachable in Claude Code today.** Its Stop checkpoint is Gate, and a loop only goes to a person at ask_human (`docs/05-adapter-capability-matrix.md`). It is built and tested with the capability forced; it will matter for a harness that can ask at Stop. The case that does reach a person at Stop is the withdrawn requirement, so that question now has the same shape: one question, options "Yes, I still want it" and "No, drop it".
- **`adr report --summary`** is the flag `/adr:report` uses to write the file and print the path and Summary only.
- **An accepted claim stops blocking at the Stop check, and only there.** It counts as acknowledged: the stop gets advice (count and report path), never a block, even if the claim was refuted. The pre-action risk gate still holds risky actions to it, because accepting "finish without this" is not accepting "push without this". `adr accept` is a protected command, so the agent can't run it for itself.
- **The severity rules have not been checked against recorded runs.** The check in section 2 is still to do.

## Left out

Install through a plugin marketplace, a docs site, per-command icons, and a drift-style command that compares policy with outcomes. They are EGM's form rather than its output, and don't affect what a person learns from a run.
