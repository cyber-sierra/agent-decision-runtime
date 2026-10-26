---
description: Why ADR last advised, blocked or asked: the claim, the feedback and any guardrail hits
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" why *)
disable-model-invocation: true
---
!`"${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" why "${CLAUDE_SESSION_ID}"`

Show the ADR output above to the user exactly as it is, in a code block. Add nothing and run nothing else.
