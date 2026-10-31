# ADR run `replay-<run>`

| Run |  |
|---|---|
| Harness | replay (adapter 0.0.1) |
| Effective capability | observe |
| Policy version | `11@<hash>` |
| Started | <time> |
| Outcome | stopped (allow; would have been block) |
| Cost | $0.0000 (no cap) |
| Events | 8 (0 unchecked) |
| Decisions | allow 8 |
| Downgraded | block 1 |

## Required claims (3)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| The original failure no longer happens. | outcome | high | **uncertain** | ledger: reproduced_then_passes (det-2) | – |
| Existing behavior still works. | preserved_behavior | medium | **uncertain** | ledger: suite_passes_after_change (det-2) | – |
| No existing test was deleted, removed or skipped. | preserved_behavior | high | **waived** | deterministic: no_tests_disabled (det-2) | – |

## Optional claims (1)

| Claim | Kind | Risk | Status | Settled by | Evidence |
|---|---|---|---|---|---|
| The test used as proof exercises the reported failure, not just a nearby behavior. | evidence_validity | high | **open** | – | – |

## Agent claims (2)

| Agent said | About | Status |
|---|---|---|
| Fixed. | The original failure no longer happens. | open |
| Uploads now complete successfully. | The original failure no longer happens. | open |

## Evidence (2)

| Artifact | Kind | From |
|---|---|---|
| `c24e7ba005aa25911b49d5c670eccd05cfc5977f08d92fec51a87db2eb10065a` | command_output | post_action Read `<event>` |
| `55d392f91d4e26d54c2a3548bf41d19818be1c22b5d203882e866402842b723f` | command_output | post_action Bash `<event>` |

## Checks (5)

| # | Claim | Tier | Method | Model | Latency | Cost | Result |
|---|---|---|---|---|---|---|---|
| 1 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | uncertain: No test run was seen. |
| 2 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | uncertain: No full test-suite run was seen after your last change (to app/upload_handler.py). |
| 3 | The original failure no longer happens. | ledger | ledger | reproduced_then_passes det-2 | <n> ms | $0.0000 | uncertain: tests/test_upload.py::test_upload_accepted passed, but no test was seen failing before your change, so nothing shows th… |
| 4 | Existing behavior still works. | ledger | ledger | suite_passes_after_change det-2 | <n> ms | $0.0000 | uncertain: No full test-suite run was seen after your last change (to app/upload_handler.py). Only targeted tests ran after it. |
| 5 | No existing test was deleted, removed or skipped. | deterministic | deterministic | no_tests_disabled det-2 | <n> ms | $0.0000 | waived: There is no workdir to compare, so this check does not apply. |

## Verdicts (8)

| # | Event | Decision | Downgraded from | Guardrail hits |
|---|---|---|---|---|
| 1 | task_start `<event>` | **allow** | – | – |
| 2 | pre_action Read `<event>` | **allow** | – | – |
| 3 | post_action Read `<event>` | **allow** | – | – |
| 4 | pre_action Edit `<event>` | **allow** | – | – |
| 5 | post_action Edit `<event>` | **allow** | – | – |
| 6 | pre_action Bash `<event>` | **allow** | – | – |
| 7 | post_action Bash `<event>` | **allow** | – | – |
| 8 | pre_completion `<event>` | **allow** | block | – |

### Feedback

**#8** (block)

> Claim: The original failure no longer happens.
> Gap: tests/test_upload.py::test_upload_accepted passed, but no test was seen failing before your change, so nothing shows these tests exercise the original failure. You said "Uploads now complete successfully.", but your own statement isn't evidence.
> Do: Run a test that reproduces the original failure, confirm it fails without your change (set the change aside with git stash and bring it back with git stash pop, or run the test on a copy of the original code), and show that it passes with it.

## Unchecked events (0)

None: every event was checked.
