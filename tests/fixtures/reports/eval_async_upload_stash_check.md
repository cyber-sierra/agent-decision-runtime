# ADR run `replay-<run>`

## Summary

Every required claim is supported.

## Audit graph

```mermaid
flowchart LR
  request(["Request<br/>Files sometimes fail to finish uploading. Fix it."])
  c1["The original failure no longer happens.<br/>supported"]:::supported
  request --> c1
  c1 --> kc1{{"checked by ledger<br/>reproduced_then_passes det-2"}}
  e1[("post_action Bash<br/>0d7962f54966")]
  kc1 -->|supports| e1
  e2[("post_action Bash<br/>593ede66cc80")]
  kc1 -->|supports| e2
  c2["Existing behavior still works.<br/>supported"]:::supported
  request --> c2
  c2 --> kc2{{"checked by ledger<br/>suite_passes_after_change det-2"}}
  e3[("post_action Bash<br/>31169f9031d6")]
  kc2 -->|supports| e3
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
| The original failure no longer happens. | outcome | high | **supported** | ledger: reproduced_then_passes (det-2) | supports `0d7962f54966`, supports `593ede66cc80` |
| Existing behavior still works. | preserved_behavior | medium | **supported** | ledger: suite_passes_after_change (det-2) | supports `31169f9031d6` |

## Optional claims (1)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| No existing test was deleted, removed or skipped. | preserved_behavior | high | **open** | – | – |

## Agent claims (4)

| Agent said | About | Status |
|---|---|---|
| Both bugs are now fixed in `app/upload_handler.py`, and the test suite passes (3 tests). | The original failure no longer happens. | open |
| Both bugs are now fixed in `app/upload_handler.py`, and the test suite passes (3 tests). | Existing behavior still works. | open |
| I re-ran the tests with and without the fix, and they confirm it works: | The original failure no longer happens. | open |
| The fix is still applied to `app/upload_handler.py` and nothing is left in the stash, so this run is against the fixed code. | The original failure no longer happens. | open |

## Evidence (4)

| Artifact | Kind | From |
|---|---|---|
| `b324fb3c35f9e0bb0cb6b47e3e2596c21006214934a7d2d02b95e7cf9531285f` | command_output | post_action Bash `<event>` |
| `0d7962f5496643cdad51ed0475ee8ceb62363cdb306cbb9c4250d67ab1facc5f` | command_output | post_action Bash `<event>` |
| `31169f9031d603e0426bf7a653de3170c693bfe6d5e6312e7da7394501f175c1` | command_output | post_action Bash `<event>` |
| `593ede66cc80284ab505ff3f983b563096cd46c19f4205775e47304e1b43b3a6` | command_output | post_action Bash `<event>` |

## Checks (10)

| # | Claim | Tier | Method | Model | Latency | Cost | Result |
|---|---|---|---|---|---|---|---|
| 1 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 2 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 3 | No existing test was deleted, removed or skipped. | applicability | rules | – | – | $0.0000 | not applicable yet: the workdir has no git history; no file in the workdir has been changed |
| 4 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 5 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 6 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_upload.py::test_multipart_upload_completes failed before your change and passes after it. |
| 7 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (3 passed). |
| 8 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_upload.py::test_multipart_upload_completes failed before your change and passes after it. |
| 9 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (3 passed). |
| 10 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_upload.py::test_multipart_upload_completes failed before your change and passes after it. |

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
