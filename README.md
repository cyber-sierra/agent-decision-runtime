# ADR — Agent Decision Runtime

A local Python service that sits beside an agent harness. Thin adapters forward
decision events to it; it turns them into claims, settles each claim with the
cheapest reliable check, and answers allow, advise, block-with-feedback or
ask-a-human. Every verdict lands in a local decision record.

- Design: [docs/03-system-design.md](docs/03-system-design.md)
- Build plan: [docs/04-build-plan.md](docs/04-build-plan.md)

**Status: M0.** Contracts, decision record, daemon, fail-open hook and replay
adapter. The pipeline currently allows every event and records it.

## Quick start

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/adr start                      # daemon for this project, on .adr/adr.sock
echo '{"session_id":"s1","tool_name":"Read","tool_input":{"file_path":"x"}}' \
  | .venv/bin/adr hook pre_action        # what a Claude Code hook runs
.venv/bin/adr status s1
.venv/bin/adr replay tests/fixtures/trajectories/*.jsonl
.venv/bin/adr stop
```

ADR fails open: if the daemon is down or slow, `adr hook` answers allow and the
event is spooled to `.adr/spool/` and recorded as unchecked when the daemon next
runs. The `.adr/` directory is local and gitignored.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the dev loop.
