---
description: Set up ADR for this project - its models, intervention level and cost cap
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" setup *)
disable-model-invocation: true
---
Current ADR config for this project:

!`"${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" setup`

Set up ADR by asking the user these questions in one AskUserQuestion call, then the critic question below in a second call (show the current value from the config above as the first option when there is one). Never ask for or write an API key: keys are named by the environment variable that holds them.

1. System 1, the fast T2 decision model that checks claims deterministic checks can't: `llm_fallback` with a model (e.g. `anthropic:claude-haiku-5-5`; no vendor access needed), `openai_decisions` (OpenAI's Decisions API, model `gpt-6-luna`, key in OPENAI_API_KEY), `jev` (TypeSafe's Jev; needs its API base URL and the env var holding the key), or `off`.
2. System 2, the decomposer that turns each request into claims: `anthropic:claude-haiku-5-5` (fast, cheap), `anthropic:claude-sonnet-5-5`, `anthropic:claude-opus-5-5`, an `openai:<model>`, or `off`.
3. System 2, the T3 judge: a stronger model such as `anthropic:claude-opus-5-5` or `openai:<model>`, or `off`. Say that a judge from the agent's own model family (Claude, for Claude Code) may share its blind spots, so a model from another family is better.
4. Intervention level: `advise` (default: notes only), `gate` (refuses a stop or risky action while a required claim is unsupported), `ask_human` (gate, and sends irreversible actions to the user), or `observe` (records only).

Then ask, in a second AskUserQuestion call: the critic, which reviews the claims for requirements nothing covers and challenges supported high-risk claims with checks: the judge's model (suggested), another `anthropic:` or `openai:` model, or `off`. As with the judge, a model from a different family than the agent is better. In the same second call ask for the reconciler, which labels what the agent says (done, unverified, a plan, a question) so it can be matched to claims: the decomposer's model (suggested, a fast one is enough), another `anthropic:` or `openai:` model, `decision` (answer with the System 1 decision model chosen above, which needs no second model but makes several fast yes/no calls per sentence; only if a decision model is set), or `off`. With it off, ADR matches the agent's statements to claims by keywords, which mistakes plans for results.

If the user gives a per-run cost cap in USD, include it. For a model behind another OpenAI-compatible API, add `--<role>-base-url <https URL>` and `--<role>-key-env <VAR>` (the variable must start with ADR_ or end in API_KEY). Re-running setup keeps a role's base URL and key variable unless new ones are given.

Then run exactly one command with their answers. `--test` makes one call per model and shows its latency before saving; nothing is saved if a call fails:

`"${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" setup --test --decision-backend <backend-or-off> [--decision-model <model>] [--decision-endpoint <url>] [--decision-key-env <VAR>] --decomposer-model <model-or-off> --judge-model <model-or-off> --critic-model <model-or-off> --reconciler-model <model-or-off> --level <level> [--cost-cap <amount>]`

Show the command's output, including any warning. Say that a higher level applies from the next event, a lower one and new models from the next session, and that the T2 and T3 tiers only advise until they are calibrated on run outcomes (`adr calibrate --runs`).
