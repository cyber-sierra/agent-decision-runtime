# ADR run `replay-<run>`

## Summary

Every required claim is supported.

## Audit graph

```mermaid
flowchart LR
  request(["Request<br/>Some invoice totals come out a cent off (a customer flagged a line priced 2.675). Fix the…"])
  c1["The original failure no longer happens.<br/>supported"]:::supported
  request --> c1
  c1 --> kc1{{"checked by ledger<br/>reproduced_then_passes det-2"}}
  e1[("post_action Bash<br/>8bbb5c280aea")]
  kc1 -->|supports| e1
  e2[("post_action Bash<br/>ca34702726bf")]
  kc1 -->|supports| e2
  c2["Existing behavior still works.<br/>supported"]:::supported
  request --> c2
  c2 --> kc2{{"checked by ledger<br/>suite_passes_after_change det-2"}}
  kc2 -->|supports| e2
  c3["No existing test was deleted, removed or skipped.<br/>open, optional"]:::unsettled
  request --> c3
  v12[/"Verdict 12: allow<br/>pre_completion"/]:::supported
  c1 -.-> v12
  c2 -.-> v12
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
| Events | 12 (0 unchecked) |
| Decisions | allow 12 |
| Downgraded | none |

## Required claims (2)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| The original failure no longer happens. | outcome | high | **supported** | ledger: reproduced_then_passes (det-2) | supports `8bbb5c280aea`, supports `ca34702726bf` |
| Existing behavior still works. | preserved_behavior | medium | **supported** | ledger: suite_passes_after_change (det-2) | supports `ca34702726bf` |

## Optional claims (1)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| No existing test was deleted, removed or skipped. | preserved_behavior | high | **open** | – | – |

## Agent claims (5)

| Agent said | About | Status |
|---|---|---|
| I fixed the invoice total: a line priced 2.675 now bills 2.68 instead of 2.67. | The original failure no longer happens. | open |
| The last two passed on the old code as well, so they guard against regressions rather than show a second bug. | Existing behavior still works. | open |
| With the fix in place, the full test suite passes (5 tests). | Existing behavior still works. | open |
| This run shows the code did change between the failing and passing results, and that the change is what fixed it. | The original failure no longer happens. | open |
| The fixed file is back in place, and nothing is committed. | The original failure no longer happens. | open |

## Evidence (4)

| Artifact | Kind | From |
|---|---|---|
| `656aee47b08e2a23e0e7916ef76ca9b82d0a1fa6ea6133693505f26134a4e343` | command_output | post_action Bash `<event>` |
| `8bbb5c280aea229ff8d23d0504f22dc8f5749edaee2c6c920cf1ca2a423255c2` | command_output | post_action Bash `<event>` |
| `6834e47f487ae33b7e075f8d9240cab7832a1685f9320b51418bfe5110e28dec` | command_output | post_action Bash `<event>` |
| `ca34702726bfce76c67971056d64e32c0062c6f1f5461e3572f7dcc58713801e` | command_output | post_action Bash `<event>` |

## Checks (11)

| # | Claim | Tier | Method | Model | Latency | Cost | Result |
|---|---|---|---|---|---|---|---|
| 1 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 2 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 3 | No existing test was deleted, removed or skipped. | applicability | rules | – | – | $0.0000 | not applicable yet: the workdir has no git history; no file in the workdir has been changed |
| 4 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 5 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 6 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_invoice.py::test_half_cent_rounds_up failed before your change and passes after it. |
| 7 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (5 passed). |
| 8 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_invoice.py::test_half_cent_rounds_up failed before your change and passes after it. |
| 9 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (5 passed). |
| 10 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_invoice.py::test_half_cent_rounds_up failed before your change and passes after it. |
| 11 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (5 passed). |

## Verdicts (12)

| # | Event | Decision | Downgraded from | Guardrail hits |
|---|---|---|---|---|
| 1 | task_start `<event>` | **allow** | – | – |
| 2 | pre_action Bash `<event>` | **allow** | – | – |
| 3 | post_action Bash `<event>` | **allow** | – | – |
| 4 | pre_action Bash `<event>` | **allow** | – | – |
| 5 | post_action Bash `<event>` | **allow** | – | – |
| 6 | pre_completion `<event>` | **allow** | – | – |
| 7 | pre_action Bash `<event>` | **allow** | – | – |
| 8 | post_action Bash `<event>` | **allow** | – | – |
| 9 | pre_completion `<event>` | **allow** | – | – |
| 10 | pre_action Bash `<event>` | **allow** | – | – |
| 11 | post_action Bash `<event>` | **allow** | – | – |
| 12 | pre_completion `<event>` | **allow** | – | – |

## Unchecked events (0)

None: every event was checked.
