# ADR — Agent Decision Runtime

A local Python service that sits beside an agent harness. Thin adapters forward
decision events to it; it turns them into claims, settles each claim with the
cheapest reliable check, and answers allow, advise, block-with-feedback or
ask-a-human. Every verdict lands in a local decision record.

- Design: [docs/03-system-design.md](docs/03-system-design.md)
- Build plan: [docs/04-build-plan.md](docs/04-build-plan.md)

**Status: M1, offline slice.** On top of M0 (contracts, decision record, daemon,
fail-open hook, replay adapter): required claims from the policy's templates, an
evidence ledger parsed from test output (pytest, jest, go test), a catalog of
typed deterministic checks with slots (adr/verify/catalog.py) including
read-only checks ADR runs itself, and a completion check with Claim / Gap / Do
feedback and bounded blocking. An optional LLM decomposer adds
request-specific claims at task start, choosing checks only from the catalog;
pre-action checks (the risk gate) and the Claude Code plugin packaging come
next. The default policy is
[adr/policy/default.yaml](adr/policy/default.yaml).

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

The decomposer is off unless a model is configured (until `/adr setup` exists):

```bash
pip install -e '.[anthropic]'
export ADR_DECOMPOSER_MODEL=anthropic:claude-opus-5-5   # credentials: the SDK's usual sources
export ADR_DECOMPOSER_EFFORT=low                        # optional; default low
```

ADR fails open: if the daemon is down or slow, `adr hook` answers allow and the
event is spooled to `.adr/spool/` and recorded as unchecked when the daemon next
runs. The `.adr/` directory is local and gitignored.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the dev loop.
