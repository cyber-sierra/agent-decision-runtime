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
request-specific claims at task start, choosing checks only from the catalog.
Pre-action checks (the risk gate) hold risky actions to the same claims, and the
Claude Code plugin in [plugin/](plugin/) wires it all into a session. The
default policy is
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

## Claude Code plugin

Install the `adr` command, then load the plugin:

```bash
uv tool install 'adr[anthropic] @ git+https://github.com/cyber-sierra/agent-decision-runtime'
claude --plugin-dir plugin        # from a checkout; or install it from a plugin marketplace
```

The plugin's hooks run `adr hook <checkpoint>`: UserPromptSubmit is task start,
PreToolUse is pre-action, PostToolUse and PostToolUseFailure are post-action, and
Stop is pre-completion. SessionStart starts the project's daemon, or tells you
`adr` is missing. Every hook fails open. Set `ADR_BIN` to run a different `adr`,
such as a development virtualenv's.

| Command | What it does |
| --- | --- |
| `/adr:status` | This session's claims and whether each is supported |
| `/adr:why` | The last verdict that was not a plain allow: claim, feedback, guardrail hits |
| `/adr:level [observe\|advise\|gate\|ask_human]` | Show or set the intervention level. Raising it applies from the next event; lowering it applies from the next session, so an agent can't lower its own level |
| `/adr:report` | This session's report as Markdown (needs `adr report`) |
| `/adr:setup` | Choose the decomposer model and the intervention level |

The level is advise by default: notes for the agent and a one-line status for you,
such as "ADR: 2 of 4 required claims supported". At gate, ADR refuses a stop or a
risky action while a required claim is unsupported, within the guardrails' limits.
The same commands work from a shell: `adr claims`, `adr why`, `adr level`, `adr setup`.

## Config

`/adr setup` and `adr level` write `.adr/adr.yaml`; the daemon reloads it when it
changes.

```yaml
intervention:
  claude_code: gate              # observe | advise (default) | gate | ask_human
decomposer:
  model: anthropic:claude-haiku-5-5
  effort: low
cost_cap_usd: 2.0                # per run
```

The decomposer is off unless a model is set. It uses the Anthropic SDK's usual
credentials; ADR never stores a key. The environment overrides the file:
`ADR_DECOMPOSER_MODEL`, `ADR_DECOMPOSER_EFFORT` and `ADR_COST_CAP_USD`.

ADR fails open: if the daemon is down or slow, `adr hook` answers allow and the
event is spooled to `.adr/spool/` and recorded as unchecked when the daemon next
runs. The `.adr/` directory is local and gitignored.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the dev loop.
