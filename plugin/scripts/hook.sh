#!/bin/sh
# One ADR checkpoint for a Claude Code hook: `hook.sh <checkpoint>`, payload on
# stdin. Fails open: without adr installed it prints nothing, which Claude Code
# reads as "carry on" (session-start.sh tells the user once).
# ADR_BIN overrides which adr runs, e.g. a development virtualenv.
ADR="${ADR_BIN:-adr}"
command -v "$ADR" >/dev/null 2>&1 || exit 0
exec "$ADR" hook "$1"
