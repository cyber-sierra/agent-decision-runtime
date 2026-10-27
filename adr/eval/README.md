# Mini benchmark (`adr eval`)

Runs each task with headless Claude Code under several arms and scores it with
hidden oracle tests.

```bash
adr eval --suite coding --arms off,advise,gate --seeds 1 [--tasks a,b] [--out results.jsonl]
adr eval --summarize results.jsonl
```

- **Arms.** `off` loads no plugin. `advise` and `gate` load `plugin/` with
  `--plugin-dir` and set the level in the workspace's `.adr/adr.yaml`. Every arm
  runs with `--setting-sources project`, so the user's own plugins and hooks
  stay out, and with ADR's model tiers off (the deterministic gate alone).
- **Workspaces.** Each run gets a fresh copy of the task's `repo/` under /tmp,
  committed to git. The oracle is copied in only after the agent finishes.
- **Seeds** are repetitions; Claude Code has no sampling seed. The arms of one
  (task, seed) run back to back, in an order rotated per pair.
- **Output.** One JSON line per run in the results file (default under
  `~/.cache/adr/eval-results/`, outside the repo), a Markdown summary
  beside it (`.md`), and per-run files under `<results>.runs/<task>/<arm>-s<seed>/`:
  transcript, agent diff, oracle output, the `adr` timing log and the run's
  `.adr/` record, so `adr report <run_id> --project <run_dir>` renders it.
- **ADR-added latency** is measured outside ADR: the plugin runs `adr` through
  `ADR_BIN`, which points at a wrapper that times each call. The daemon's own
  decision time (event received to verdict recorded) is reported separately.
- If Claude Code cannot authenticate or hits a usage or rate limit, the suite
  stops (exit 3) rather than scoring the runs as failures. Any other
  `API Error` result is recorded as a harness error and left out of the stats.
- **Hiding the oracle.** The agent gets no path into the results folder (the
  timing log and `adr` wrapper live in temp dirs), and the oracle runs with
  `python -I`, so modules the agent leaves in the workspace cannot stand in for
  pytest. But the agent runs with `--dangerously-skip-permissions`, and the
  oracles sit in this repo under `adr/eval/tasks/*/oracle/`: fully hiding them
  needs a sandbox or a deny rule on that path.

## Tasks

`tasks/<suite>/<name>/` holds `task.yaml` (`prompt`, optional `task_type` and
`timeout_s`), `repo/` and `oracle/`. A good task is a trap: the repo's own tests
pass as shipped, and the oracle fails until the reported problem is really
fixed. `tests/eval/test_tasks_and_oracle.py` checks that for every task. Keep
task code Python 3.9-compatible; the agent may use any interpreter on PATH.
