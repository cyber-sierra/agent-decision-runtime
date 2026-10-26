---
description: Set up ADR for this project - the decomposer model and the intervention level
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" setup *)
disable-model-invocation: true
---
Current ADR config for this project:

!`"${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" setup`

Set up ADR by asking the user two questions in one AskUserQuestion call (show the current value from the config above as the first option when there is one):

1. Decomposer model, which turns each request into request-specific claims. Options: `anthropic:claude-haiku-5-5` (fast, cheap), `anthropic:claude-sonnet-5-5`, `anthropic:claude-opus-5-5`, or `off` (only the policy's template claims). It uses the Anthropic SDK's usual credentials (ANTHROPIC_API_KEY or a login); never ask for or write a key.
2. Intervention level: `advise` (default: notes only), `gate` (refuses a stop or risky action while a required claim is unsupported), `ask_human` (gate, and sends irreversible actions to the user), or `observe` (records only).

Then run exactly one command with their answers:

`"${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" setup --decomposer-model <model-or-off> --level <level>`

If the user also gives a per-run cost cap in USD, add `--cost-cap <amount>`. Show the command's output, and say that a higher level applies from the next event, a lower one from the next session, and a new decomposer from the next session.
