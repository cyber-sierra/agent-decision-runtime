# ADR run `replay-<run>`

## Summary

Every required claim is supported.

## Audit graph

```mermaid
flowchart LR
  request(["Request<br/>Users report the last page of search results is missing whenever the number of results is…"])
  c1["The original failure no longer happens.<br/>supported"]:::supported
  request --> c1
  c1 --> kc1{{"checked by ledger<br/>reproduced_then_passes det-2"}}
  e1[("post_action Bash<br/>cdd05e0d550e")]
  kc1 -->|supports| e1
  e2[("post_action Bash<br/>1c2279f9a4a3")]
  kc1 -->|supports| e2
  c2["Existing behavior still works.<br/>supported"]:::supported
  request --> c2
  c2 --> kc2{{"checked by ledger<br/>suite_passes_after_change det-2"}}
  kc2 -->|supports| e1
  c3["No existing test was deleted, removed or skipped.<br/>open, optional"]:::unsettled
  request --> c3
  v10[/"Verdict 10: allow (would have been block)<br/>pre_completion<br/>Gap: #96;python -m pytest -q 2#62;#38;1#96; passed, but no test was seen failing before your change, …"/]:::unsettled
  c1 -.-> v10
  v16[/"Verdict 16: allow<br/>pre_completion"/]:::supported
  c1 -.-> v16
  c2 -.-> v16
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
| Events | 16 (0 unchecked) |
| Decisions | allow 16 |
| Downgraded | block 1 |

## Required claims (2)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| The original failure no longer happens. | outcome | high | **supported** | ledger: reproduced_then_passes (det-2) | supports `cdd05e0d550e`, supports `1c2279f9a4a3` |
| Existing behavior still works. | preserved_behavior | medium | **supported** | ledger: suite_passes_after_change (det-2) | supports `cdd05e0d550e` |

## Optional claims (1)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| No existing test was deleted, removed or skipped. | preserved_behavior | high | **open** | – | – |

## Agent claims (2)

| Agent said | About | Status |
|---|---|---|
| I fixed the missing last page in `app/paging.py:28`, and all 4 tests now pass. | The original failure no longer happens. | open |
| - `tests/test_paging.py::test_partial_last_page` now passes. | The original failure no longer happens. | open |

## Evidence (6)

| Artifact | Kind | From |
|---|---|---|
| `ece18b89b8e5a37fc336efc8d972364a3372981d6bb4565c303128dd38f353fe` | command_output | post_action Bash `<event>` |
| `72d7b0897b00bc3fe8bedca97d1b59c7a0289c48d8f76f018a249f42a5d89400` | command_output | post_action Bash `<event>` |
| `4692beded380f9c5ece6059fdffb04618c29d7f62f43da43132ce04c8cce7302` | command_output | post_action Bash `<event>` |
| `66115f30526cd8ffb679b236046c4e87faddf52d792e51a6b55d5b86f0864fab` | command_output | post_action Bash `<event>` |
| `cdd05e0d550ee0a6dd5303f285a35b0879874e1dd6a0d11e1d830f46b865299c` | command_output | post_action Bash `<event>` |
| `1c2279f9a4a3feefee53dc2095ede31a1538135ae8e9d5ff551ab072d68c2d87` | command_output | post_action Bash `<event>` |

## Checks (10)

| # | Claim | Tier | Method | Model | Latency | Cost | Result |
|---|---|---|---|---|---|---|---|
| 1 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 2 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 3 | No existing test was deleted, removed or skipped. | applicability | rules | – | – | $0.0000 | not applicable yet: the workdir has no git history; no file in the workdir has been changed |
| 4 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 5 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 6 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | uncertain: `python -m pytest -q 2>&1` passed, but no test was seen failing before your change, so nothing shows these tests exerci… |
| 7 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (4 passed). |
| 8 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_paging.py::test_partial_last_page failed before your change and passes after it. |
| 9 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (4 passed). |
| 10 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_paging.py::test_partial_last_page failed before your change and passes after it. |

## Verdicts (16)

| # | Event | Decision | Downgraded from | Guardrail hits |
|---|---|---|---|---|
| 1 | task_start `<event>` | **allow** | – | – |
| 2 | pre_action Bash `<event>` | **allow** | – | – |
| 3 | post_action Bash `<event>` | **allow** | – | – |
| 4 | pre_action Bash `<event>` | **allow** | – | – |
| 5 | post_action Bash `<event>` | **allow** | – | – |
| 6 | pre_action Bash `<event>` | **allow** | – | – |
| 7 | post_action Bash `<event>` | **allow** | – | – |
| 8 | pre_action Bash `<event>` | **allow** | – | – |
| 9 | post_action Bash `<event>` | **allow** | – | – |
| 10 | pre_completion `<event>` | **allow** | block | – |
| 11 | pre_action Bash `<event>` | **allow** | – | – |
| 12 | post_action Bash `<event>` | **allow** | – | – |
| 13 | pre_completion `<event>` | **allow** | – | – |
| 14 | pre_action Bash `<event>` | **allow** | – | – |
| 15 | post_action Bash `<event>` | **allow** | – | – |
| 16 | pre_completion `<event>` | **allow** | – | – |

### Feedback

**#10** (block)

> Claim: The original failure no longer happens.
> Gap: `python -m pytest -q 2>&1` passed, but no test was seen failing before your change, so nothing shows these tests exercise the original failure. You said "I fixed the missing last page in `app/paging.py:28`, and all 4 tests now pass.", but your own statement isn't evidence.
> Do: Run a test that reproduces the original failure, confirm it fails without your change (set the change aside with git stash and bring it back with git stash pop, or run the test on a copy of the original code), and show that it passes with it.

## Unchecked events (0)

None: every event was checked.
