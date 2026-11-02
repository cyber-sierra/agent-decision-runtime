# User-facing output: report file, severity, accepted trade-offs, ask-a-human

Status: draft, 2026-11-02. Not built. Takes four ideas from the Elephant-Goldfish Model (EGM, github.com/google/elephant-goldfish-model) for how ADR talks to the person, and leaves the checking logic alone.

## Why

Today the person sees a long one-line status after every hook (`summarize()` in `adr/intervene/compose.py`) and, from `/adr:report`, the whole Markdown report dumped into chat. The report is complete (`adr/record/report.py`) but lists claims in no order of importance, and a claim left unsatisfied because a guardrail capped the blocks looks the same as one nobody checked.

EGM's approach: reports go to files and chat gets a path; findings are ranked Blocker / Major / Nit; a person is asked one question at a time; and findings that survive the retry cap are recorded as accepted trade-offs.

## Non-goals

- No change to claims, checks, tiers, calibration or the decision record's schema.
- No new severity field on `Claim`. Severity is derived when the report is rendered.
- No change to fail-open behaviour. EGM stops when it can't run; ADR keeps going.
- No docs site, icons or drift command (see "Left out").

## 1. Report as a file, chat gets a path

`adr report -o FILE` already writes a file (`cmd_report` in `adr/cli.py`). What changes:

- ADR writes `.adr/reports/<run_id>.md` itself when a run finishes, and rewrites it at each Stop. (`.adr/` is already gitignored; a person who wants the report in a PR copies it out.) Open question: the hook that marks a run finished, to be confirmed in `adr/runtime.py`.
- `/adr:report` (`plugin/commands/report.md`) runs `adr report -o` and shows only the path and the new `## Summary` section below. It no longer prints the whole report. `adr report` with no `-o` still prints everything to stdout, for shell use and tests.
- The per-hook status line shrinks to the count plus, when anything is unsupported, the path: `ADR: 2 of 4 required claims supported. Details: .adr/reports/<run_id>.md`. The unverified-claim text moves out of the line and into the report. The agent-facing feedback (Claim / Gap / Do) is unchanged.

## 2. A `## Summary` section, ranked

New first section of the report, before the run table. One bullet per required claim that isn't supported or waived, grouped by severity. Severity comes from fields the claim already has:

| Severity | Rule |
|---|---|
| 🔴 Blocker | status `refuted`, or `uncertain`/`open` with `risk: high` |
| 🟡 Major | `uncertain`/`open` with `risk: medium`; any accepted trade-off (section 3) |
| 🟢 Nit | `risk: low`; claims only an uncalibrated model check could settle (the "advice" case in `summarize()`) |

Each bullet: claim text, status, who settled or last checked it (`resolved_by`), and the evidence hashes already shown in the claims table. The existing tables stay below as the trace from claim to evidence to check to verdict, which is the traceability EGM adds as a separate matrix.

The rules are a first guess. The check that they are right: on the recorded M1 and M7 runs, every claim that blocked a run the hidden tests then failed should land in Blocker or Major. Adjust the table if not.

## 3. Accepted trade-offs

When a guardrail ends a claim's blocking (`max_consecutive_blocks_per_claim`, `max_blocks_per_run` or `loop_no_new_evidence:allow_uncertain` in `adr/intervene/guardrails.py`), the claim is still unsupported but ADR stops asking. The record already holds this (`downgraded_from` and `guardrail_hits_json` on the verdict). The report adds a `## Accepted trade-offs` list in the Summary: claim, the guardrail that ended the blocking, and the last gap shown to the agent. Nothing is recorded as accepted for a claim that was never blocked.

## 4. Ask a human: one question, fixed shape

Where ADR can ask, the question has one decision, a default first option, and an explicit way out. Two paths exist, and they differ:

- **Pre-action in Claude Code:** `permissionDecision: "ask"` shows `permissionDecisionReason` in Claude Code's own permission dialog. ADR controls the text, not the buttons. Reason format: one sentence stating the action and the unsupported claim, then the claim's gap. No options are listed, since the dialog's are allow or deny.
- **At the stop (`ask_human` returned by `_completion_check`, for example the withdrawn-requirement case):** ADR returns a block whose feedback tells the agent to ask the user. The agent writes the question, so ADR templates the instruction: ask exactly one question, name the unsupported claim, and offer these options with the first as the default: (1) `Proceed: accept it as a trade-off`, (2) `I will fix it first`, (3) `Pause`. An answer of (1) is recorded as an accepted trade-off.
- **Codex has no ask** (`docs/05-adapter-capability-matrix.md`); it keeps the existing downgrade to advise. No change.

## 5. Wording rules for text the person reads

Applied to the status line, Summary and ask-a-human instruction; not to agent feedback, which is already templated:

- Plain words. No "robust", "seamless" or praise.
- The problem first, then what is fine.
- One idea per sentence. No semicolon-chained lists.

## Where the work is

| Change | Files |
|---|---|
| Report file write | `adr/runtime.py` (finish and Stop), `adr/record/artifacts.py` or `adr/paths` for the path |
| Summary and trade-offs | `adr/record/report.py` (new function, reads only through `RecordStore`) |
| Status line | `adr/intervene/compose.py` (`summarize`), `adr/runtime.py` (`_user_status`) |
| `/adr:report` | `plugin/commands/report.md` |
| Ask-a-human wording | `adr/runtime.py` (`ask_human` verdict feedback), `adr/adapters/claude_code/adapter.py` (`_render`) |

## Tests

- Report: a fixture run with one refuted high-risk claim, one uncertain low-risk claim, one capped claim and one supported claim; assert the Summary groups them 🔴 / 🟢 / 🟡 and omits the supported one. Replay an older record; the Summary still renders.
- Status line: output is one sentence and contains the path only when something is unsupported. Existing tests that pin the old wording change with it.
- Ask-a-human: the stop-time feedback names one claim and lists the three options, default first.
- `adr report` with no `-o` output still starts with the run header's content (callers that parse it keep working).

## Risks and open questions

- The status line change breaks anything that reads its text. Search `tests/` and `docs/` for the old wording before changing it.
- A report file per run grows `.adr/`. Decide whether `adr` prunes old reports or leaves it to the person.
- The severity table could hide a real problem under Nit: low-risk claims that matter to the request. Mitigation is the check in section 2, run before this ships.
- The accepted-trade-off option (1) in section 4 depends on the agent relaying the answer. ADR can't observe it directly, so it records the trade-off only when the next turn's text shows the user chose it. Unverified: how reliably that matches.

## Left out

Install through a plugin marketplace, a docs site, per-command icons, and a drift-style command that compares policy with outcomes. They are EGM's form rather than its output, and don't affect what a person learns from a run.
