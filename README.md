# ADR — Agent Decision Runtime

A local Python service that sits beside an agent harness. Thin adapters forward
decision events to it; it turns them into claims, settles each claim with the
cheapest reliable check, and answers allow, advise, block-with-feedback or
ask-a-human. Every verdict lands in a local decision record.

**Status: alpha (0.1.0), for Claude Code on macOS and Linux.**

- **It works in coding sessions.** ADR reads test runs (pytest, jest, go test) and
  file changes, and says what the agent claimed but hasn't shown.
- **It isn't proven to improve results yet.** The tasks tried so far also passed
  without ADR, and gating added about 17% to agent cost in a
  [small test](docs/06-m1-results.md).
- **Model checks only advise** until you calibrate them on your own runs. Only the
  deterministic checks can block.
- **Not supported:** other harnesses, and Windows (untested; ADR uses shell scripts
  and Unix sockets).

## Install

You need Claude Code, [uv](https://docs.astral.sh/uv/) and Python 3.12 or later.

```bash
uv tool install 'adr[anthropic] @ git+https://github.com/cyber-sierra/agent-decision-runtime'
claude plugin marketplace add cyber-sierra/agent-decision-runtime
claude plugin install adr@agent-decision-runtime
```

The `adr` package on PyPI is a different project, so don't `pip install adr`.

Start a new Claude Code session in your project. It should say "ADR on (level:
advise)". Then run `/adr:setup` to choose models, or skip it and use the
deterministic checks alone, which need no API key.

To uninstall, run `adr stop` in each project, then:

```bash
claude plugin uninstall adr@agent-decision-runtime
uv tool uninstall adr
```

Delete a project's `.adr/` directory to remove its record.

## Your data

- **On your machine:** the decision record is in the project's `.adr/`, with common
  secret formats redacted. ADR has no telemetry.
- **Sent to model providers:** nothing, until you choose a model in `/adr:setup`.
  After that, depending on the role, the provider you chose gets your prompt, the
  project's top-level file names, claims, the agent's messages, a list of changed
  files and commands, and evidence such as diffs, test source and test output.
- **Redaction** covers your prompts, evidence and the agent's messages before they are
  sent. It matches known patterns, so it can miss a secret.

## Commands

The plugin runs `adr hook <checkpoint>` when you send a prompt, before and after each
tool call, and when the agent stops. Every hook fails open: if ADR is missing, down or
slow, the agent carries on.

| Command | What it does |
| --- | --- |
| `/adr:status` | This session's claims and whether each is supported |
| `/adr:why` | The last verdict that was not a plain allow: claim, feedback, guardrail hits |
| `/adr:level [observe\|advise\|gate\|ask_human]` | Show or set the intervention level. Raising it applies from the next event; lowering it applies from the next session, so an agent can't lower its own level |
| `/adr:report` | This session's report as Markdown |
| `/adr:accept <n>` | Accept an unsupported claim as a trade-off, by its number in the report |
| `/adr:setup` | Choose the models, the intervention level and the cost cap |

The level is advise by default: notes for the agent and a one-line status for you,
such as "ADR: 2 of 4 required claims supported". At gate, ADR refuses a stop or a
risky action while a required claim is unsupported, within the guardrails' limits.
The same commands work from a shell: `adr claims`, `adr why`, `adr level`, `adr report`,
`adr accept`, `adr setup`.

## Config

`/adr:setup` and `adr level` write `.adr/adr.yaml`; the daemon reloads it when it
changes.

```yaml
intervention:
  claude_code: gate              # observe | advise (default) | gate | ask_human
decomposer:
  model: anthropic:claude-haiku-5-5
  effort: low
cost_cap_usd: 2.0                # per run
```

Every model role (`decomposer`, `critic`, `reconciler`, `decision`, `judge`) is off
unless set. Anthropic models use the Anthropic SDK's usual credentials, or the variable
named in `api_key_env`; ADR never stores a key. The environment overrides the file:
`ADR_DECOMPOSER_MODEL`, `ADR_DECOMPOSER_EFFORT` and `ADR_COST_CAP_USD`.

ADR fails open: if the daemon is down or slow, `adr hook` answers allow and the
event is spooled to `.adr/spool/` and recorded as unchecked when the daemon next
runs. The `.adr/` directory is local and gitignored.

The default policy is [adr/policy/default.yaml](adr/policy/default.yaml).

## Maintainer

ADR is owned by Cyber Sierra and maintained by Ragav Sridharan
([@ragav208](https://github.com/ragav208)). It is licensed under
[Apache-2.0](LICENSE).

## Develop

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/adr replay tests/fixtures/trajectories/*.jsonl
claude --plugin-dir plugin        # load the plugin from this checkout
```

Set `ADR_BIN` to run a different `adr`, such as this virtualenv's. See
[CONTRIBUTING.md](CONTRIBUTING.md) for the dev loop, and
[docs/03-system-design.md](docs/03-system-design.md) for the design.
