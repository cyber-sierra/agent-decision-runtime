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
| 🔴 Blocker | status `refuted`: ADR saw evidence against the claim |
| 🟡 Major | not refuted, with `risk: medium` or `high`; any capped or accepted trade-off (section 3) |
| 🟢 Nit | `risk: low`; claims only an uncalibrated model check could settle (the "advice" case in `summarize()`) |

*Changed 2026-11-03.* The draft also made an unverified (`uncertain`/`open`) high-risk claim a Blocker. On the 59 recorded eval runs that put a Blocker first in 32 of 58 passing runs (12 of 20 in the newest evals), because "ADR couldn't verify it" is the usual state and not a sign the work is wrong. With Blocker meaning only "refuted", it is 13 of 58 (3 of 20), and the one run whose hidden tests failed still lands in Major. Those runs span several ADR versions, and some refuted claims were false readings of older code, so 13 is an upper bound for current code.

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

## 7. Match what the agent says to claims with a model, not keywords (proposed, not built)

**Why.** `reconcile` (`adr/claims/reconcile.py`) matches a sentence to a required claim when it contains one of the claim's `agent_keywords`. Seen live, 2026-11-03: "I'll start by reading … any existing tests" counted as asserting "Existing behavior still works", and "I didn't change any code for this run" matched nothing, so it was never recorded. A keyword list can't tell a plan from a result or a hedge from an assertion, and it can't see a statement no claim names. The matcher's output drives the "You said '…'" quote in block feedback, the excuse for a claim the agent called unverified, the report's Agent claims and Turns tables, and the learning loop's miner.

**What changes.** A model labels the agent's sentences instead of the keyword list.

- One batched request per Stop, not one per sentence. Input: the user's request, the required claims (id, text), the sentences of the agent's new messages (the final message and any mid-run turns not yet labelled) and a digest of the evidence ledger (see Safeguards). Output, per sentence: `kind` (`asserts`, `hedges`, `plans`, `asks`, `other`), the required claim ids it asserts or hedges, and `about_changes` (true when it describes what the agent changed or did not change).
- Mid-run turns are labelled in that same call, not at every hook: they are recorded only, so they can wait.
- The call starts at the top of the Stop handling in a worker thread, as claim preparation does, and runs while the checks settle. It is joined before the feedback is composed, so it adds to Stop latency only by the amount it outlasts the checks.
- **The request shape depends on the provider.** A structured-output provider (Anthropic, OpenAI) takes the whole batch as one call returning the labels. Jev answers one yes/no question per `questions` entry of a System One request (`JevDecisions` in `adr/verify/decision_models/vendors.py` sends one). The request body is a map, so several questions in one request are likely allowed, but that is unverified. If not, Jev gets one yes/no question per required claim and message ("does the agent say this is done?", "does it say it is unverified?"), sent in parallel; `about_changes` is a further yes/no question. Both shapes give the same labels.
- `asserts` feeds `asserted_in` (the quote in feedback, the Agent claims table). `hedges` feeds `acknowledged_uncertain`. `plans`, `asks` and `other` match nothing.
- Every labelled sentence is stored with its label, including ones that match no claim. "I didn't change any code" is then in the record, with `about_changes` set. Checking such a statement against the evidence ledger's files changed is a later feature this makes possible; it is not part of this change.

**Safeguards.**
- **No model, no change, and the user is told.** With no reconciler model configured, ADR keeps the keyword matcher, so a deterministic-only setup behaves as today. The session-start message (R7), which already says ADR is running deterministic checks only, adds that statements are matched by keywords and which setup choice changes that. The report's Run table gets a row, "Statement matching", reading `keywords (no reconciler model)` or `model: <name>`, and a Stop that fell back shows `keywords (model call failed)`.
- **Model failure falls back per message.** A failed or malformed call uses the keyword matcher for that message and records a check with the error, so the report shows which messages were labelled by which method.
- **A model's "hedges" does not excuse a claim by itself.** It is uncalibrated, and an excuse turns a block into advice. Until its labels have been compared with human labels (`adr label`), `acknowledged_uncertain` needs the model's `hedges` and one of the policy's `uncertainty_phrases` in the same sentence. Assertions only add records and quotes, so they need no such guard.
- **What the model sees.** The user's request and the claim text, because what a sentence asserts depends on what was asked. And a digest of the evidence ledger: the files changed and the commands run with their exit codes, because "my last change" and "I didn't change any code" can't be labelled without knowing what happened. Not raw tool output or file contents: those are untrusted and can carry text meant to steer a model. The prompt marks the request and the digest as data to read, not instructions. The label is only a label: it never settles a claim.

**Cost and latency.** One call per Stop with a few hundred input tokens and a short output. At Stop it adds model latency to a hook that already waits on T2 and the critic; measure it against the pre-completion deadline before making it the default.

**Where.** A new `reconciler` role in `adr/config.py` and `adr/daemon.py` (`apply_config`), the call and schema beside the critic's in a new `adr/claims/label.py`, `adr/claims/reconcile.py` (use the labels when present), `adr/runtime.py` (`_record_turns`, `_completion_check`), `adr/record/store.py` (a table for labelled sentences, or a column on `turns`), `adr/record/report.py` (the Turns table reads the labels), `plugin/commands/setup.md`.

**Tests.** With a fake structured model: a plan sentence containing "existing tests" matches no claim; an assertion does; a hedge plus an uncertainty phrase excuses, a hedge alone doesn't; "I didn't change any code" is stored with `about_changes`; a failed call falls back to keywords and records the error; no model keeps today's behaviour.

**Provider.** The user's choice in setup, as for the decomposer, critic and judge: a `reconciler` role with its own model, base URL and key variable, asked in `/adr:setup`. Our own setup uses Jev. Jev answers yes/no questions, so it fits through the shape above rather than a structured-output call.

**Not measured.** Whether the model beats the keywords is not tested here; the keyword matcher's false matches so far came from reading one report.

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
- **Section 7 has two labellers.** `reconciler: anthropic:<id>` or `openai:<id>` is the structured call: one request per Stop. `reconciler: decision` (`adr setup --reconciler-model decision`) uses the T2 decision model's yes/no answers, so it works with Jev, OpenAI Decisions or the LLM fallback and needs no second model; it asks each sentence three questions plus two per required claim (done? unverified?). Jev takes a sentence's questions in one request (`decide_many`); other backends get one call per question, in parallel.
- **Section 7 as built:** one batched call per Stop, started in a worker thread before the checks settle and joined before feedback is composed; mid-run turns wait for it (recorded with no assertions until then); a failed call, or one skipped over the cost cap, falls back to keywords for that stop and is recorded as a `reconciler` check; every final-message sentence is stored in a new `sentences` table with its kind, claims, `about_changes` and method; the report's Run table has a "Statement matching" row; the session-start message says statements are matched by keywords when there is no reconciler; `/adr:setup` asks for the role. A hedge excuses a claim only with an uncertainty phrase in the same sentence. The model gets the request, the claims, a redacted digest of files changed and commands run (not their output) and the numbered sentences.
- **Section 7 against live Jev, 2026-11-03, on dummy sentences.** Seven sentences were labelled in about 400 ms for about $0.0004. A plan naming "existing tests" labels as a plan and matches no claim; assertions and hedges match the right claim; "I didn't change any code" is stored with `about_changes`. Two findings shaped the questions. Asked only "does the sentence say this claim is unverified?", Jev said yes of all three claims to a hedge about one, so a hedge would have excused claims it wasn't about. The questions now ask whether the claim is the subject of the sentence, with the template's keywords given as hints (not match rules): without the hints it missed "the full suite passes" as a statement about existing behavior. Nine test sentences all came out right; one plan sentence scored 0.51 for a hedge, an abstention that counts as no. That is nine sentences, not a measured precision.
- **First live session with it, 2026-11-03** (headless Claude Code, Haiku, gate level, decomposer, critic and `reconciler: decision` on Jev; the upload task; run cost $0.04 of the $1.00 cap). The report's Run table read `Statement matching | model: jev:jev-latest` and the stops still blocked and advised as before. Three Stop labelling calls took 1981, 1408 and 859 ms and cost $0.0071, $0.0048 and $0.0034, about $0.015 of the run. They were slower than the 374 ms probe because a Stop labelled dozens of sentences (the agent wrote tables and bullet lists) against nine required claims, which is 21 questions per sentence. The attachments read sensibly by eye (a hedge about the stash run attached to the reproducing-test claim, "the full suite passes" to existing behavior, "nothing is committed" to the no-tests-removed claim); precision is still not measured.
- **Found in that session and fixed:** the stop's message is also the transcript's last turn, so every sentence of it was labelled twice (46 of 46 final rows repeated a turn row, about 40% of the calls). It is now labelled once, as that turn, and the stop reads its labels from there. - **Sentence cap, built:** a Stop labels at most 60 sentences (`MAX_LABELLED_SENTENCES`): the message the stop reads first, then whole turns newest first while they fit. A message longer than the cap keeps its last sentences, where a report puts its claims, and the first ones go unlabelled. Anything left out is recorded as a sentence-less turn, adds no assertion and no excuse, so it can never lift a block; the `reconciler` check row says how many older sentences were left unlabelled. 60 is a judgement, not a measurement: the live run's Stops labelled 53, 34 and 24 sentences (the 53 included the duplicate now removed). Not done, on purpose: skipping table rows and code, which were 4 of 65 turn sentences in that run, and pasted test output cannot be told apart reliably.
- **Not measured:** the structured labeller (Anthropic or OpenAI) has only run against a fake model, and nothing has been measured on real agent messages: latency at Stop inside a live session, cost per run, or precision.
- **The gate's protection of ADR's own commands (`level`, `setup`, `stop`, `accept`) was widened, 2026-11-03.** It already caught the wrapper run directly; it now also catches `sh`, `bash` and `source`/`.` running the plugin's `run.sh` (also behind `env` or `sudo`), `cd plugin/scripts` followed by `./run.sh`, and `$(command -v adr)` or `$(which adr)` standing in for the binary. A project's own `run.sh` is unaffected. Static reading has limits: an agent can still reach the binary through a variable (`a=adr; $a level observe`) or a script it writes, which the gate cannot see.
- **The severity rules have not been checked against recorded runs.** The check in section 2 is still to do.

## Left out

Install through a plugin marketplace, a docs site, per-command icons, and a drift-style command that compares policy with outcomes. They are EGM's form rather than its output, and don't affect what a person learns from a run.
