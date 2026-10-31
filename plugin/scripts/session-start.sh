#!/bin/sh
# SessionStart: start the project's ADR daemon if it isn't running, and tell the
# user in one line whether ADR is on, and to run /adr:setup if no models are
# chosen yet. Never blocks the session.
ADR="${ADR_BIN:-adr}"
INSTALL="uv tool install git+https://github.com/cyber-sierra/agent-decision-runtime (or pipx install the same URL)"
if ! command -v "$ADR" >/dev/null 2>&1; then
  printf '{"systemMessage": "ADR is off: the adr command is not on PATH. Install it with %s, then restart the session."}\n' "$INSTALL"
  exit 0
fi
project="${CLAUDE_PROJECT_DIR:-$PWD}"
if "$ADR" start --project "$project" >/dev/null 2>&1; then
  level=$("$ADR" level --project "$project" 2>/dev/null || echo advise)
  if [ -f "$project/.adr/adr.yaml" ]; then
    printf '{"systemMessage": "ADR on (level: %s). /adr:status shows claims; /adr:level changes the level."}\n' "$level"
  else
    # No config yet: every model role is off, so only the deterministic checks run.
    printf '{"systemMessage": "ADR on (level: %s), deterministic checks only: no models are set up for this project yet. Run /adr:setup to choose them (the decomposer, critic, decision model and judge) and the level."}\n' "$level"
  fi
else
  printf '{"systemMessage": "ADR daemon did not start, so checks are off for now (hooks fail open). See %s/.adr/daemon.log."}\n' "$project"
fi
exit 0
