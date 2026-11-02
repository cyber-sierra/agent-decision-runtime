---
description: ADR's report for this session, written to a file
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" report *)
disable-model-invocation: true
---
!`"${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" report "${CLAUDE_SESSION_ID}" --summary`

Show the ADR output above to the user as it is (it is Markdown). Add nothing and run nothing else.
