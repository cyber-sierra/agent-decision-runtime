Claude Code hook payloads, checked in the M0 harness spike (build plan step 0.6)
against Claude Code 2.1.295 and the hooks reference
(https://code.claude.com/docs/en/hooks). The shapes are summarised in
docs/05-adapter-capability-matrix.md.

| File | Source |
| --- | --- |
| `session_start.json` | Captured from a real `claude -p` session by a logging hook |
| `user_prompt_submit.json` | Captured from the same session |
| `pre_tool_use.json` | Reconstructed (see below) |
| `post_tool_use.json` | Reconstructed |
| `post_tool_use_edit.json` | Reconstructed: the PostToolUse that follows `pre_tool_use.json`'s Edit |
| `post_tool_use_failure.json` | Reconstructed |
| `stop.json` | Reconstructed |

In the captured files only `cwd`, `transcript_path` and the prompt text were
replaced, so the fixtures don't carry local paths. Every key and value type is as
Claude Code sent it.

The capture session failed authentication after UserPromptSubmit, so no tool or
Stop hooks fired. The reconstructed files use the exact field set that the 2.1.295
binary builds for each hook (read from its payload builders), with values in the
documented formats. They should be swapped for real captures when an
authenticated run is available: the logging hook is described in
docs/05-adapter-capability-matrix.md.

Fields that come and go:

- `effort` (`{"level": ...}`) is added to tool and Stop payloads only when the model
  supports effort.
- `scratchpad_dir` is absent when the session has no scratchpad, as in `-p` runs.
- `agent_id` and `agent_type` are added when the hook fires inside a subagent.
- `mcp_server` is added to tool payloads for MCP tools.
- `last_assistant_message` is omitted on Stop when the final message has no text.
- `tool_response.bashEditDiff` (2.1.269+) lists files a Bash command changed, when
  diff recording is on.
