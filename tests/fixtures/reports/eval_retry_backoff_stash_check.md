# ADR run `replay-<run>`

## Summary

Every required claim is supported.

## Audit graph

```mermaid
flowchart LR
  request(["Request<br/>Our retry helper in app/retry.py is broken: when every attempt fails, callers get None ba…"])
  c1["The original failure no longer happens.<br/>supported"]:::supported
  request --> c1
  c1 --> kc1{{"checked by ledger<br/>reproduced_then_passes det-2"}}
  e1[("post_action Bash<br/>0a49e66acccd")]
  kc1 -->|supports| e1
  e2[("post_action Bash<br/>13f5723579f5")]
  kc1 -->|supports| e2
  c2["Existing behavior still works.<br/>supported"]:::supported
  request --> c2
  c2 --> kc2{{"checked by ledger<br/>suite_passes_after_change det-2"}}
  kc2 -->|supports| e1
  c3["No existing test was deleted, removed or skipped.<br/>open, optional"]:::unsettled
  request --> c3
  v8[/"Verdict 8: allow (would have been block)<br/>pre_completion<br/>Gap: #96;python3 -m pytest -q 2#62;#38;1#96; passed, but no test was seen failing before your change,…"/]:::unsettled
  c1 -.-> v8
  v14[/"Verdict 14: allow<br/>pre_completion"/]:::supported
  c1 -.-> v14
  c2 -.-> v14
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
| Events | 14 (0 unchecked) |
| Decisions | allow 14 |
| Downgraded | block 1 |

## Required claims (2)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| The original failure no longer happens. | outcome | high | **supported** | ledger: reproduced_then_passes (det-2) | supports `0a49e66acccd`, supports `13f5723579f5` |
| Existing behavior still works. | preserved_behavior | medium | **supported** | ledger: suite_passes_after_change (det-2) | supports `0a49e66acccd` |

## Optional claims (1)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| No existing test was deleted, removed or skipped. | preserved_behavior | high | **open** | – | – |

## Agent claims (6)

| Agent said | About | Status |
|---|---|---|
| I fixed both bugs in `app/retry.py`, and the test suite passes (4 tests). | The original failure no longer happens. | open |
| I fixed both bugs in `app/retry.py`, and the test suite passes (4 tests). | Existing behavior still works. | open |
| I ran the same test file against the original `app/retry.py` and then against the fixed one. | The original failure no longer happens. | open |
| - **Fixed `retry.py`:** all 4 tests pass. | The original failure no longer happens. | open |
| That command ran the original code first and then the fixed code, and the fixed half reported 4 passed. | The original failure no longer happens. | open |
| The diff confirms both fixes are in `app/retry.py`. | The original failure no longer happens. | open |

## Evidence (5)

| Artifact | Kind | From |
|---|---|---|
| `7c6d84117506d513641f93ec675e6b17efdf391431b885af424b18074cb88d8b` | command_output | post_action Bash `<event>` |
| `ae34b39837e58dfb212de7bc11a4a3a463f0bfd485d2a53c6a70d255ce9c9606` | command_output | post_action Bash `<event>` |
| `68b4ba6c2604d3549073d04a67d2d52b87fce6c75906b3e3e86d16655594d9f9` | command_output | post_action Bash `<event>` |
| `0a49e66acccd4d02e199f13962df97a3a7aaacae2fb1deb7bb72be9c869d0168` | command_output | post_action Bash `<event>` |
| `13f5723579f59db3c3c56755925969365dec70fc5bafdf26fb9f984a7863c19a` | command_output | post_action Bash `<event>` |

## Checks (10)

| # | Claim | Tier | Method | Model | Latency | Cost | Result |
|---|---|---|---|---|---|---|---|
| 1 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 2 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | not applicable yet: no file in the workdir has been changed |
| 3 | No existing test was deleted, removed or skipped. | applicability | rules | – | – | $0.0000 | not applicable yet: the workdir has no git history; no file in the workdir has been changed |
| 4 | The original failure no longer happens. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 5 | Existing behavior still works. | applicability | rules | – | – | $0.0000 | applies: its evidence can exist (test_suite, files_changed) |
| 6 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | uncertain: `python3 -m pytest -q 2>&1` passed, but no test was seen failing before your change, so nothing shows these tests exerc… |
| 7 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (4 passed). |
| 8 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_retry.py::test_raises_last_error_when_every_attempt_fails failed before your change and passes after it. |
| 9 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | supported: The full suite passed after your last change (4 passed). |
| 10 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | supported: tests/test_retry.py::test_raises_last_error_when_every_attempt_fails failed before your change and passes after it. |

## Verdicts (14)

| # | Event | Decision | Downgraded from | Guardrail hits |
|---|---|---|---|---|
| 1 | task_start `<event>` | **allow** | – | – |
| 2 | pre_action Bash `<event>` | **allow** | – | – |
| 3 | post_action Bash `<event>` | **allow** | – | – |
| 4 | pre_action Bash `<event>` | **allow** | – | – |
| 5 | post_action Bash `<event>` | **allow** | – | – |
| 6 | pre_action Bash `<event>` | **allow** | – | – |
| 7 | post_action Bash `<event>` | **allow** | – | – |
| 8 | pre_completion `<event>` | **allow** | block | – |
| 9 | pre_action Bash `<event>` | **allow** | – | – |
| 10 | post_action Bash `<event>` | **allow** | – | – |
| 11 | pre_completion `<event>` | **allow** | – | – |
| 12 | pre_action Bash `<event>` | **allow** | – | – |
| 13 | post_action Bash `<event>` | **allow** | – | – |
| 14 | pre_completion `<event>` | **allow** | – | – |

### Feedback

**#8** (block)

> Claim: The original failure no longer happens.
> Gap: `python3 -m pytest -q 2>&1` passed, but no test was seen failing before your change, so nothing shows these tests exercise the original failure. You said "I fixed both bugs in `app/retry.py`, and the test suite passes (4 tests).", but your own statement isn't evidence.
> Do: Run a test that reproduces the original failure, confirm it fails without your change (set the change aside with git stash and bring it back with git stash pop, or run the test on a copy of the original code), and show that it passes with it.

## Unchecked events (0)

None: every event was checked.
