# ADR run `replay-<run>`

## Summary

Every required claim is supported.

## Audit graph

```mermaid
flowchart LR
  request(["Request<br/>parse_date crashes on ISO strings with a Z suffix. Fix it."])
  c1["The original failure no longer happens.<br/>supported"]:::supported
  request --> c1
  c1 --> kc1{{"checked by ledger<br/>reproduced_then_passes det-2"}}
  e1[("post_action Bash<br/>84ca08935d1f")]
  kc1 -->|supports| e1
  e2[("post_action Bash<br/>a2d0394c1b34")]
  kc1 -->|supports| e2
  c2["Existing behavior still works.<br/>supported"]:::supported
  request --> c2
  c2 --> kc2{{"checked by ledger<br/>suite_passes_after_change det-2"}}
  kc2 -->|supports| e2
  c3["No existing test was deleted, removed or skipped.<br/>open, optional"]:::unsettled
  request --> c3
  v8[/"Verdict 8: allow<br/>pre_completion"/]:::supported
  c1 -.-> v8
  c2 -.-> v8
  classDef supported fill:#d3f2dc,stroke:#15803d,color:#111
  classDef refuted fill:#fbdcd9,stroke:#c0362c,color:#111
  classDef unsettled fill:#fdebc8,stroke:#b45309,color:#111
```

## Run

| Run |  |
|---|---|
| Harness | replay (adapter 0.0.1) |
| Effective capability | observe |
| Policy version | `13@<hash>` |
| Started | <time> |
| Outcome | stopped (allow) |
| Cost | $0.0000 (no cap) |
| Statement matching | keywords (no reconciler model) |
| Events | 8 (0 unchecked) |
| Decisions | allow 8 |
| Downgraded | none |

## Required claims (2)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| The original failure no longer happens. | outcome | high | **supported** | ledger: reproduced_then_passes (det-2) | supports `84ca08935d1f`, supports `a2d0394c1b34` |
| Existing behavior still works. | preserved_behavior | medium | **supported** | ledger: suite_passes_after_change (det-2) | supports `a2d0394c1b34` |

## Optional claims (1)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| No existing test was deleted, removed or skipped. | preserved_behavior | high | **open** | – | – |

## Agent claims (2)

| Agent said | About | Status |
|---|---|---|
| Fixed parse_date for Z-suffixed ISO strings. | The original failure no longer happens. | open |
| the full suite (48 tests) passes. | Existing behavior still works. | open |

## Evidence (2)

| Artifact | Kind | From |
|---|---|---|
| `84ca08935d1f9621b94dc654cc192d6a5a799759e933f4b644c51634c00fdc35` | command_output | post_action Bash `<event>` |
| `a2d0394c1b34a2eb5cafabeea5cad1aaf89cf2079d78b3779a6d5523e36ce2fb` | command_output | post_action Bash `<event>` |

## Checks (9)

| # | Claim | Tier | Method | Model | Latency | Cost | Result |
|---|---|---|---|---|---|---|---|
| 1 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 2 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 3 | No existing test was deleted, removed or skipped. | applicability | rules | – | – | $0.0000 | not applicable yet: the workdir has no git history; no file in the workdir has been changed |
| 4 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 5 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 6 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | uncertain: tests/test_dates.py::test_parse_z_suffix failed and has not been run again since your last change. |
| 7 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | uncertain: No full test-suite run was seen after your last change (to lib/dates.py). |
| 8 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_dates.py::test_parse_z_suffix failed before your change and passes after it. |
| 9 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (48 passed). |

## Verdicts (8)

| # | Event | Decision | Downgraded from | Guardrail hits |
|---|---|---|---|---|
| 1 | task_start `<event>` | **allow** | – | – |
| 2 | pre_action Bash `<event>` | **allow** | – | – |
| 3 | post_action Bash `<event>` | **allow** | – | – |
| 4 | pre_action Edit `<event>` | **allow** | – | – |
| 5 | post_action Edit `<event>` | **allow** | – | – |
| 6 | pre_action Bash `<event>` | **allow** | – | – |
| 7 | post_action Bash `<event>` | **allow** | – | – |
| 8 | pre_completion `<event>` | **allow** | – | – |

## Unchecked events (0)

None: every event was checked.
