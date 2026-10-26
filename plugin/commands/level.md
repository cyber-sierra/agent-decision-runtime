---
description: Show or set ADR's intervention level (observe, advise, gate, ask_human); raising it applies from the next event, lowering it from the next session
argument-hint: "[observe|advise|gate|ask_human]"
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" level *)
disable-model-invocation: true
---
!`"${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" level $ARGUMENTS`

Show the ADR output above to the user exactly as it is. If it printed only a level name, say "ADR level: <name>". Add nothing and run nothing else.

Levels: observe records only; advise (the default) adds notes for you and the user; gate can refuse a stop or an action until a required claim is supported; ask_human also sends irreversible actions to the user for approval.
