---
description: Accept an unsupported claim as a trade-off, by its number in the report's Summary
argument-hint: "<n>"
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" accept *)
disable-model-invocation: true
---
!`"${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" accept "${CLAUDE_SESSION_ID}" $ARGUMENTS`

Show the ADR output above to the user exactly as it is. Add nothing and run nothing else.
