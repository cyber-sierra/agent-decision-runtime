#!/bin/sh
# Runs an adr command for a slash command: `run.sh <subcommand> [session_id] ...`.
# Always exits 0, because a failing command aborts the whole slash command and
# the message is more useful to the user than the abort.
ADR="${ADR_BIN:-adr}"
if ! command -v "$ADR" >/dev/null 2>&1; then
  echo "ADR is not installed: the adr command is not on PATH."
  echo "Install it with: uv tool install 'runtime-verdict[anthropic] @ git+https://github.com/cyber-sierra/agent-decision-runtime'"
  exit 0
fi
sub="$1"
shift
case "$sub" in
  claims | why | report)
    # The session id is the run id. Older Claude Code versions pass the
    # ${CLAUDE_SESSION_ID} placeholder through unexpanded; adr then uses the
    # project's latest run.
    run="${1:-}"
    [ $# -gt 0 ] && shift
    case "$run" in '$'*) run="" ;; esac
    if [ "$sub" = report ] && ! "$ADR" report --help >/dev/null 2>&1; then
      echo "This adr version has no \`adr report\` yet. Upgrade adr, or use /runtime-verdict:status and /runtime-verdict:why."
      exit 0
    fi
    if [ -n "$run" ]; then set -- "$run" "$@"; fi
    ;;
  accept)
    # `run.sh accept <session_id> <n>`: the session id is the run to accept in.
    run="${1:-}"
    [ $# -gt 0 ] && shift
    n="${1:-}"
    [ $# -gt 0 ] && shift
    case "$run" in '$'*) run="" ;; esac
    if [ -n "$run" ]; then set -- "$n" --run "$run" "$@"; else set -- "$n" "$@"; fi
    ;;
esac
"$ADR" "$sub" "$@" 2>&1
exit 0
