# Adapter capability matrix

Output of the M0 harness spike (build plan step 0.6). It fills in the capability matrix from "Harness adapter layer" in [03-system-design.md](03-system-design.md), with a source for each cell, and records where the SDK adapter would wrap tool calls in Strix and Jev Ultrafast.

Checked on 2026-10-24. Levels follow the design: **observe** (ADR sees the event), **advise** (ADR adds a note to the agent's context), **gate** (ADR denies an action or refuses a stop, and its reason reaches the agent), **ask human** (gate, plus routing to a person).

## Matrix

| Adapter | Task start | Pre-action | Post-action | Pre-completion | Status |
| --- | --- | --- | --- | --- | --- |
| Claude Code | Advise: `UserPromptSubmit` `additionalContext` [[cc-ups]](https://code.claude.com/docs/en/hooks#userpromptsubmit) | Ask human: `PreToolUse` `permissionDecision` `deny` (reason to Claude) or `ask` (reason to the user) [[cc-pre]](https://code.claude.com/docs/en/hooks#pretooluse-decision-control) | Gate (feedback only, the tool already ran): `PostToolUse` `decision: "block"` puts the reason next to the result. Failed tools fire `PostToolUseFailure` instead, which takes `additionalContext` only [[cc-post]](https://code.claude.com/docs/en/hooks#posttooluse) [[cc-fail]](https://code.claude.com/docs/en/hooks#posttoolusefailure) | Gate: `Stop` `decision: "block"` with `reason` keeps the turn going [[cc-stop]](https://code.claude.com/docs/en/hooks#stop) | Reference adapter. Shapes confirmed |
| Codex | Gate: `UserPromptSubmit` `decision: "block"` with `reason`; advise with `additionalContext` [[cx-docs]](https://learn.chatgpt.com/docs/hooks) [[cx-ups]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/schema/generated/user-prompt-submit.command.output.schema.json) | Gate: `PreToolUse` `permissionDecision: "deny"` with `permissionDecisionReason`; the model sees "Tool call blocked by PreToolUse hook: {reason}". No ask human: `ask` is rejected and the call goes ahead [[cx-rt]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/core/src/hook_runtime.rs#L225-L256) [[cx-parse]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/src/engine/output_parser.rs#L369-L470) | Gate (feedback only): `PostToolUse` `decision: "block"` replaces the tool result with the reason; advise with `additionalContext` [[cx-docs]](https://learn.chatgpt.com/docs/hooks) [[cx-post]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/schema/generated/post-tool-use.command.output.schema.json) | Gate: `Stop` `decision: "block"` with a required `reason` starts a continuation [[cx-docs]](https://learn.chatgpt.com/docs/hooks) [[cx-stop]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/schema/generated/stop.command.output.schema.json) | Third adapter. Near-identical to Claude Code; hooks are stable and on by default |
| DeepSeek Harness | Gate and advise through the native `agent/pre-step` decision (`reject` or `enter` with messages); the Claude Code hook bridge drops the reject reason [[ds-bridge]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/experimental/hooks-claude-code/src/index.ts#L222-L351) | Ask human: native `tools/pre-execute` returns `deny` with a model-facing reason, or `ask`, which goes to the approval service and denies if none answers [[ds-contracts]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/core/tools/src/contracts.ts#L348-L370) | Gate (feedback only): `tools/post-execute` `block` turns feedback into an error result; `accept` can add context or replace content [[ds-contracts]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/core/tools/src/contracts.ts#L348-L370) | Gate: `agent/turn-stopping`; the bridge steers the agent with the reason as a user message. No loop guard yet [[ds-bridge]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/experimental/hooks-claude-code/src/index.ts#L222-L351) [[ds-life]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/docs/agent-lifecycle.md) | Second adapter. Developer preview; native plugin preferred over the experimental bridge |
| Python SDK client | Gate | Gate | Gate | Gate | We build it. Wrap points for Strix and Jev Ultrafast below |
| Replay | Observe | Observe | Observe | Observe | Built in M0 |

## Claude Code

Sources: the hooks reference ([code.claude.com/docs/en/hooks](https://code.claude.com/docs/en/hooks)), and the payload builders and output parser in the Claude Code 2.1.295 binary. Real `SessionStart` and `UserPromptSubmit` payloads were captured from a `claude -p` session with a logging hook. That session then failed authentication (an expired CLI login), so the tool and Stop fixtures are reconstructed from the binary's field lists; see [the fixtures README](../tests/fixtures/hooks/claude_code/README.md).

### Payloads

Every hook gets `session_id`, `transcript_path`, `cwd` and `hook_event_name`. Most add `prompt_id` and `permission_mode`. Tool and Stop hooks add `effort` when the model supports it. `agent_id` and `agent_type` appear inside subagents, which share the parent's `session_id`.

| Hook | Event-specific fields | ADR checkpoint |
| --- | --- | --- |
| `SessionStart` | `source` (`startup`, `resume`, `clear`, `compact`, `fork`), optional `model`, `agent_type`, `session_title`. No `permission_mode` in the capture | Starts the daemon (`adr start --quiet`); not a checkpoint |
| `UserPromptSubmit` | `prompt`, optional `session_title` | `task_start` |
| `PreToolUse` | `tool_name`, `tool_input`, `tool_use_id`, `mcp_server` for MCP tools | `pre_action` |
| `PostToolUse` | `tool_name`, `tool_input`, `tool_response`, `tool_use_id`, `duration_ms`. Fires only when the tool succeeded | `post_action` |
| `PostToolUseFailure` | `tool_name`, `tool_input`, `tool_use_id`, `error`, `is_interrupt`, `duration_ms`. Shell failures start `Exit code N` | `post_action` |
| `Stop` | `stop_hook_active`, `last_assistant_message`, `background_tasks`, `session_crons` | `pre_completion` |

[[cc-common]](https://code.claude.com/docs/en/hooks#common-input-fields) [[cc-ss]](https://code.claude.com/docs/en/hooks#sessionstart-input)

### Responses ADR relies on

| Need | Response | Who sees the text | Source |
| --- | --- | --- | --- |
| Deny a tool call | `hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason}` | Claude | [[cc-pre]](https://code.claude.com/docs/en/hooks#pretooluse-decision-control) |
| Ask the user | same with `permissionDecision: "ask"` | The user, in the permission prompt. Claude sees it only when a `-p` run denies for lack of a prompt | [[cc-pre]](https://code.claude.com/docs/en/hooks#pretooluse-decision-control) |
| Advise before a tool call | `hookSpecificOutput.additionalContext` on `PreToolUse`: supported, delivered next to the tool result | Claude | [[cc-pre]](https://code.claude.com/docs/en/hooks#pretooluse-decision-control) [[cc-ctx]](https://code.claude.com/docs/en/hooks#add-context-for-claude) |
| Feed back after a tool call | top-level `decision: "block"` and `reason`, or `hookSpecificOutput.additionalContext` | Claude. `block` doesn't undo the tool; `updatedToolOutput` can replace the output Claude sees | [[cc-post]](https://code.claude.com/docs/en/hooks#posttooluse) |
| Feed back after a failed tool | `hookSpecificOutput: {hookEventName: "PostToolUseFailure", additionalContext}` | Claude | [[cc-fail]](https://code.claude.com/docs/en/hooks#posttoolusefailure) |
| Refuse a stop | top-level `decision: "block"` and `reason` (reason required) | Claude; the turn continues | [[cc-stop]](https://code.claude.com/docs/en/hooks#stop) |
| Advise at task start | `hookSpecificOutput.additionalContext` on `UserPromptSubmit`, or plain stdout | Claude. A `block` reason goes to the user only | [[cc-ups]](https://code.claude.com/docs/en/hooks#userpromptsubmit) |
| Tell the user | top-level `systemMessage` | The user only | [[cc-json]](https://code.claude.com/docs/en/hooks#json-output) |

### What changed in the adapter

The M0 skeleton was written from older docs. The spike changed `adr/adapters/claude_code/adapter.py` as follows:

1. **Failed tool calls.** `PostToolUse` fires only on success; a failure fires `PostToolUseFailure` with `error` and no `tool_response`. The adapter now maps both to `post_action`, reads `exit_code` from the `Exit code N` line, and the hook config must register `adr hook post_action` under both events. A successful foreground Bash call is recorded as exit code 0.
2. **Hook name in responses.** Claude Code throws "Hook returned incorrect event name" when `hookSpecificOutput.hookEventName` isn't the hook that ran ([[cc-bin]](#sources)), so render needs to know which native hook fired. `DecisionEvent` gained an optional `native_event` field, and `HarnessAdapter.render` now takes the event rather than the checkpoint. A block on `PostToolUseFailure` is delivered as `additionalContext`, the only field that event documents.
3. **Stop's final message.** `Stop` carries `last_assistant_message`, and the docs warn that the transcript can lag the turn. The adapter reads that field and falls back to the transcript only when it is missing, which happens when the last message has no text.
4. **Changed files.** `ActionResult.files_changed` is filled from `tool_input.file_path` for `Write`, `Edit`, `MultiEdit` and `NotebookEdit`, and from `tool_response.bashEditDiff.changedFiles` for Bash (2.1.269+, best effort, public beta).

Kept as before: advice at `Stop` goes out as `systemMessage`. `Stop` now accepts `hookSpecificOutput.additionalContext` as "non-error feedback", but it keeps the turn going, which makes it a block rather than advice. It could replace `decision: "block"` for gentler wording in the transcript.

### Limits worth knowing

- Stop hooks are capped at 8 consecutive continuations; the count resets when Claude calls a tool (`CLAUDE_CODE_STOP_HOOK_BLOCK_CAP` raises it). `stop_hook_active` is true on a continuation. [[cc-stop]](https://code.claude.com/docs/en/hooks#stop)
- `UserPromptSubmit` command hooks time out after 30 s by default, other events after 600 s. A timed-out `UserPromptSubmit` hook's context is dropped and the prompt goes through. [[cc-ups]](https://code.claude.com/docs/en/hooks#userpromptsubmit)
- `additionalContext`, `systemMessage` and plain stdout are capped at 10,000 characters; anything longer is saved to a file and only a 2,000-character preview reaches Claude. [[cc-json]](https://code.claude.com/docs/en/hooks#json-output)
- Exit code 2 also blocks on `PreToolUse`, `UserPromptSubmit` and `Stop`, but ADR fails open and always exits 0 with JSON. [[cc-exit]](https://code.claude.com/docs/en/hooks#exit-code-2-behavior-per-event)
- Hooks also fire inside subagents, with `agent_id` set; `SubagentStop` is the subagent's pre-completion and is not wired yet.
- Packaging: hooks go in `~/.claude/settings.json`, `.claude/settings.json`, `.claude/settings.local.json`, managed policy, or a plugin's `hooks/hooks.json`. A plugin is the natural way to ship ADR. [[cc-loc]](https://code.claude.com/docs/en/hooks#hook-locations)

## Codex

Read at `openai/codex` commit `970111f`. Docs: [learn.chatgpt.com/docs/hooks](https://learn.chatgpt.com/docs/hooks) (`developers.openai.com/codex/hooks` redirects there).

Codex copied Claude Code's hook design, so the Claude Code adapter's translate and render carry over almost unchanged.

- **Events:** `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PermissionRequest`, `PostToolUse`, `PreCompact`, `PostCompact`, `SubagentStart`, `SubagentStop`, `Stop`, `Interrupt`, `SessionEnd`. Hooks are stable and on by default (feature `hooks`, legacy alias `codex_hooks`).
- **Common payload:** `session_id`, `turn_id`, `cwd`, `transcript_path`, `model`, `permission_mode`, `hook_event_name`, optional `agent_id` and `agent_type`. Then `prompt` (UserPromptSubmit); `tool_name`, `tool_input`, `tool_use_id` (PreToolUse); plus `tool_response` (PostToolUse); `last_assistant_message`, `stop_hook_active` (Stop). [[cx-schema]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/schema/generated)
- **Responses:** universal `continue`, `stopReason`, `suppressOutput`, `systemMessage`, `decision`, `reason`. `PreToolUse` takes `hookSpecificOutput.permissionDecision` (`allow` or `deny`), `permissionDecisionReason`, `additionalContext` and `updatedInput` (with `allow` only); `continue: false` is rejected there. `PostToolUse` takes `additionalContext`, not `updatedMCPToolOutput`.
- **No ask human from a hook.** `permissionDecision: "ask"` fails the hook with "unsupported permissionDecision:ask" and the call proceeds [[cx-parse]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/src/engine/output_parser.rs#L369-L470). `PermissionRequest` can allow or deny, but only fires when Codex was going to ask anyway. The Codex adapter should therefore declare `pre_action: "gate"` and render `ask_human` as `deny`.
- **Coverage:** tool hooks cover shell (`Bash`), `exec_command`, `apply_patch` (matcher aliases `Edit` and `Write`) [[cx-names]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/core/src/tools/hook_names.rs), MCP tools and other local function tools. Hosted tools such as web search aren't covered, and `write_stdin` doesn't re-run `PreToolUse`. The docs call tool hooks "a useful guardrail, not a complete enforcement boundary".
- **Handlers:** `command` and `mcpTool` run; `prompt` and `agent` are skipped. An `mcpTool` handler calls a tool on an MCP server directly, which could let Codex reach the ADR daemon without a shell-out [[cx-disc]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/src/engine/discovery.rs#L729-L800).
- **Trust:** hooks outside managed config must be reviewed in `/hooks`, and trust is pinned to a hash, so a changed hook is skipped until trusted again.
- **Packaging:** `hooks.json` or `[hooks]` in `config.toml`, under `~/.codex/` and `<repo>/.codex/` (all layers load); managed hooks in `requirements.toml`. Plugins (root `plugin.json`, marketplaces via `codex plugin marketplace add`) can ship `hooks/hooks.json`, but plugins with lifecycle hooks are not eligible for the public plugin directory [[cx-plugins]](https://developers.openai.com/codex/plugins/build/). The legacy `notify` program is observe-only [[cx-notify]](https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/src/legacy_notify.rs).

## DeepSeek Harness

The official project is [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness) (dsh), read at commit `22ddee3`. It is an MIT-licensed developer preview built on the Cordis plugin framework ("everything is a plugin"). `HenryZ838978/deepseek-harness` is an unrelated community repo.

There are two ways in:

1. **A native Cordis plugin** listening to the agent and tool events. This is the strongest route, and the recommended one for ADR's adapter:
   - `agent/pre-step` returns `reject` or `enter(messages)`.
   - `tools/pre-execute` returns `allow`, `deny` (with a model-facing `reason`), `cancel` or `ask` (with a `reason`). `ask` runs only after the approval service answers `allowed-once`, and otherwise denies. Input rewriting is deliberately excluded. [[ds-contracts]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/core/tools/src/contracts.ts#L348-L370) [[ds-pipeline]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/docs/tool-execution-pipeline.md)
   - `tools/post-execute` returns `accept` (optionally replacing content and adding `additionalContexts`) or `block` (feedback becomes an error result). [[ds-contracts]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/core/tools/src/contracts.ts#L348-L370)
   - `agent/turn-stopping` is a serial terminal checkpoint at a natural stop. [[ds-life]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/docs/agent-lifecycle.md)
2. **Experimental hooks.json bridges**, `@deepseek-ai/dsh-hooks-claude-code` and `@deepseek-ai/dsh-hooks-codex`, which run Claude Code or Codex style command hooks [[ds-proto]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/experimental/hook-protocol/README.md). They would let the Claude Code adapter run on dsh unchanged, with these gaps:
   - Only `command` handlers run.
   - `transcript_path` is always empty, and `stop_hook_active` is always false.
   - The `UserPromptSubmit` block reason isn't passed on.
   - `updatedInput` is ignored, and `continue: false` has no effect.
   - A blocking Stop hook steers the agent with the reason as a new user message, with no cap on forced continuations (`TODO(stop-loop-guard)`), so ADR must cap its own Stop blocks.
   - Everything under `packages/experimental` ships switched off and may be withdrawn. [[ds-bridge]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/experimental/hooks-claude-code/src/index.ts#L222-L351)

**Packaging:** plugins are npm, Git, tarball or local-path packages with a bundle manifest. They install with `dsh plugin add <spec>` or the web UI, and are discovered through the GitHub topic `dsh-plugin` [[ds-pm]](https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/client/ui-plugin-manager/README.md). The home directory is `$DSH_HOME` or `~/.dsh`. A bridge is mounted as a plugin config entry pointing at a `hooks.json` file.

## Strix and Jev Ultrafast (for the SDK adapter)

Both are Python. Neither has a hook system that can deny, so the SDK adapter wraps their code.

### Strix

[usestrix/strix](https://github.com/usestrix/strix) v1.7.0 (commit `14cc948`). Strix no longer runs its own tool server: each agent is an OpenAI Agents SDK `SandboxAgent` (`openai-agents==0.19.0`), and the SDK executes the tools.

- **Loop:** `_run_cycle()` calls `Runner.run_streamed(...)` ([execution.py#L756-L800](https://github.com/usestrix/strix/blob/14cc948c36e90517a774cf32bdfe5d8cd3605b62/strix/core/execution.py#L756-L800)), with a `RunConfig` that sets the Docker sandbox and `tool_not_found_behavior="return_error_to_model"` ([runner.py#L412-L429](https://github.com/usestrix/strix/blob/14cc948c36e90517a774cf32bdfe5d8cd3605b62/strix/core/runner.py#L412-L429)).
- **Tools:** `_BASE_TOOLS` and `register_agent_tools()` ([factory.py#L620-L703](https://github.com/usestrix/strix/blob/14cc948c36e90517a774cf32bdfe5d8cd3605b62/strix/agents/factory.py#L620-L703)). `build_strix_agent()` already wraps every `FunctionTool` ([factory.py#L711-L807](https://github.com/usestrix/strix/blob/14cc948c36e90517a774cf32bdfe5d8cd3605b62/strix/agents/factory.py#L711-L807)).
- **Where calls execute:** in the SDK, `_execute_single_tool_body()` runs input guardrails, then `on_tool_start`; `_invoke_tool_and_run_post_invoke()` calls the tool, runs output guardrails, then `on_tool_end` ([tool_execution.py#L1808-L1953](https://github.com/openai/openai-agents-python/blob/v0.19.0/src/agents/run_internal/tool_execution.py#L1808-L1953)). The call itself is `FunctionTool.on_invoke_tool(ctx, arguments)` ([tool.py#L2047-L2075](https://github.com/openai/openai-agents-python/blob/v0.19.0/src/agents/tool.py#L2047-L2075)). Shell tools run in the sandbox; proxy, reporting, notes and MCP tools run on the host.
- **Completion:** `finish_scan` for the root agent ([finish/tool.py#L138](https://github.com/usestrix/strix/blob/14cc948c36e90517a774cf32bdfe5d8cd3605b62/strix/tools/finish/tool.py#L138)) and `agent_finish` for subagents ([agents_graph/tools.py#L610](https://github.com/usestrix/strix/blob/14cc948c36e90517a774cf32bdfe5d8cd3605b62/strix/tools/agents_graph/tools.py#L610)). `_finish_tool_use_behavior` ends the run only when the tool's output has `success` and `scan_completed` or `agent_completed` ([factory.py#L600-L618](https://github.com/usestrix/strix/blob/14cc948c36e90517a774cf32bdfe5d8cd3605b62/strix/agents/factory.py#L600-L618)).
- **Existing hooks:** `RunHooks` (`ReportUsageHooks`, [hooks.py#L158](https://github.com/usestrix/strix/blob/14cc948c36e90517a774cf32bdfe5d8cd3605b62/strix/core/hooks.py#L158)) observe only. SDK tool guardrails can: `ToolGuardrailFunctionOutput.reject_content(message)` skips the call and returns the message as the tool result ([tool_guardrails.py#L92](https://github.com/openai/openai-agents-python/blob/v0.19.0/src/agents/tool_guardrails.py#L92)). Strix doesn't use them yet.

**Wrap points:** pre- and post-action by wrapping `on_invoke_tool` on every tool after `build_strix_agent` (which covers child agents too), or by attaching `tool_input_guardrails` and `tool_output_guardrails`. A denial returned as a string reaches the model as the tool result. Pre-completion by wrapping `finish_scan` and `agent_finish`: returning `{"success": false, "error": "<reason>"}` keeps the agent looping.

### Jev Ultrafast

[browser-use/jev-ultrafast](https://github.com/browser-use/jev-ultrafast) (commit `1231850`), a fast browser agent. It has no tool calls in the LLM sense: the model picks an operation from an action table the code builds, and the code drives Chrome over CDP.

- **Loop:** class `Agent`, whose `command()` handles `tick`, `predict` and `act` ([agent.py#L12-L174](https://github.com/browser-use/jev-ultrafast/blob/1231850a0bf1a0c0341fe408ef1668dbbfdfac46/jev_ultrafast/agent.py#L12-L174)). The decision is `choose()`, which calls the hosted model ([model.py#L81-L149](https://github.com/browser-use/jev-ultrafast/blob/1231850a0bf1a0c0341fe408ef1668dbbfdfac46/jev_ultrafast/model.py#L81-L149)).
- **Where actions execute:** `state["browser"].act(action, page, text=text)` ([agent.py#L117](https://github.com/browser-use/jev-ultrafast/blob/1231850a0bf1a0c0341fe408ef1668dbbfdfac46/jev_ultrafast/agent.py#L117)), which calls `Browser.act` and `browser_operation()` ([browser.py#L100-L194](https://github.com/browser-use/jev-ultrafast/blob/1231850a0bf1a0c0341fe408ef1668dbbfdfac46/jev_ultrafast/browser.py#L100-L194)). It runs locally, with no sandbox.
- **Feedback to the model:** only a `history` entry per step (`action`, `kind`, `text`, `page_changed`, last 10 steps) ([agent.py#L121-L148](https://github.com/browser-use/jev-ultrafast/blob/1231850a0bf1a0c0341fe408ef1668dbbfdfac46/jev_ultrafast/agent.py#L121-L148), [model.py#L112](https://github.com/browser-use/jev-ultrafast/blob/1231850a0bf1a0c0341fe408ef1668dbbfdfac46/jev_ultrafast/model.py#L112)).
- **Completion:** the model picks `DONE` or `BLOCKED`, handled in `act` ([agent.py#L93-L100](https://github.com/browser-use/jev-ultrafast/blob/1231850a0bf1a0c0341fe408ef1668dbbfdfac46/jev_ultrafast/agent.py#L93-L100)). There is no finish tool, and there are no hooks or callbacks.

**Wrap points:** pre- and post-action around `Browser.act` or `Agent.command("act")`. Pre-completion on the `DONE` branch: set the state back to ready so the loop predicts again. A denial can't reach the model through an API; it would have to go in as a synthetic history entry, and three unchanged pages in a row mark the run blocked ([agent.py#L153-L158](https://github.com/browser-use/jev-ultrafast/blob/1231850a0bf1a0c0341fe408ef1668dbbfdfac46/jev_ultrafast/agent.py#L153-L158)). So Jev supports **gate** for ADR's own enforcement, but the reason reaches the model only as **advise** at best.


## Unverified

- **Claude Code tool and Stop payloads were not captured live.** The CLI login had expired, so `pre_tool_use.json`, `post_tool_use.json`, `post_tool_use_failure.json` and `stop.json` are rebuilt from the 2.1.295 binary's payload builders and the docs. The response behaviour (deny reason reaching Claude, Stop block continuing the turn) is confirmed from docs and the binary's output parser, not from a live run.
- **Claude Code:** a top-level `decision: "block"` on `PostToolUseFailure`. The parser accepts it for every event, but the docs list only `additionalContext` for that event, so the adapter doesn't use it.
- **Claude Code:** whether a successful Bash `PostToolUse` always means exit code 0 (the adapter assumes so for foreground commands, based on non-zero exits firing `PostToolUseFailure`).
- **Codex:** whether a `UserPromptSubmit` block reason reaches the model or only the user; whether `mcpTool` hook handlers follow command-hook decision semantics; whether Codex caps Stop continuations; whether plugin hooks load in the CLI or only in Codex desktop.
- **DeepSeek Harness:** what the default web UI does with an `ask`; that a native plugin can do everything the bridges do and more (inferred from types, not built). Nothing was run.
- **Strix:** that wrapping in `build_strix_agent` covers children made by `make_child_factory` (inferred). Nothing was run.
- **Jev Ultrafast:** the synthetic-history denial is a workaround inferred from the code, not tested.

## Re-running the Claude Code capture

With an authenticated `claude` CLI, point `--settings` at a file that registers one logging command for `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure` and `Stop` (matcher `*` for the tool events). The command saves its stdin to `<event>-<n>.json` and prints nothing. Then run, in a scratch directory with a small `hello.py`:

```bash
claude -p --model haiku --settings spike-settings.json --allowedTools "Bash,Edit,Read" --permission-mode acceptEdits "Run \`ls /definitely-missing-dir\` with Bash, then \`echo ok\`, then use Edit to change \"hi\" to \"hello\" in hello.py. Reply: done."
```

Replace `cwd`, `transcript_path` and the prompt in the captures, keep every other key, and drop them into `tests/fixtures/hooks/claude_code/`.

## Sources

- [cc-common] Common input fields: https://code.claude.com/docs/en/hooks#common-input-fields
- [cc-ss] SessionStart input: https://code.claude.com/docs/en/hooks#sessionstart-input
- [cc-ups] UserPromptSubmit input and decision control: https://code.claude.com/docs/en/hooks#userpromptsubmit
- [cc-pre] PreToolUse decision control: https://code.claude.com/docs/en/hooks#pretooluse-decision-control
- [cc-post] PostToolUse input and decision control: https://code.claude.com/docs/en/hooks#posttooluse
- [cc-fail] PostToolUseFailure: https://code.claude.com/docs/en/hooks#posttoolusefailure
- [cc-stop] Stop input and decision control: https://code.claude.com/docs/en/hooks#stop
- [cc-ctx] Add context for Claude: https://code.claude.com/docs/en/hooks#add-context-for-claude
- [cc-json] JSON output: https://code.claude.com/docs/en/hooks#json-output
- [cc-exit] Exit code 2 behavior per event: https://code.claude.com/docs/en/hooks#exit-code-2-behavior-per-event
- [cc-loc] Hook locations: https://code.claude.com/docs/en/hooks#hook-locations
- [cc-bin] Claude Code 2.1.295 binary: the hook output parser throws "Hook returned incorrect event name: expected '…' but got '…'" when `hookSpecificOutput.hookEventName` differs from the hook that ran
- [cx-docs] Codex hooks docs: https://learn.chatgpt.com/docs/hooks
- [cx-schema] Codex hook input and output schemas: https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/schema/generated
- [cx-ups] https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/schema/generated/user-prompt-submit.command.output.schema.json
- [cx-post] https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/schema/generated/post-tool-use.command.output.schema.json
- [cx-stop] https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/schema/generated/stop.command.output.schema.json and https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/src/events/stop.rs
- [cx-rt] Deny message shown to the model: https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/core/src/hook_runtime.rs#L225-L256
- [cx-parse] Output parsing, including the rejected `ask`: https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/src/engine/output_parser.rs#L369-L470
- [cx-names] Tool names and matcher aliases: https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/core/src/tools/hook_names.rs
- [cx-disc] Handler discovery, including `mcpTool`: https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/src/engine/discovery.rs#L729-L800
- [cx-notify] Legacy notify: https://github.com/openai/codex/blob/970111f6cb62cc02fe36a82ea7d71b37a2889c97/codex-rs/hooks/src/legacy_notify.rs
- [cx-plugins] Codex plugins: https://developers.openai.com/codex/plugins/build/
- [ds-contracts] Pre and post tool decisions: https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/core/tools/src/contracts.ts#L348-L370
- [ds-pipeline] Tool execution pipeline: https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/docs/tool-execution-pipeline.md
- [ds-life] Agent lifecycle and `agent/turn-stopping`: https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/docs/agent-lifecycle.md and https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/core/agent/src/runtime-types.ts
- [ds-bridge] Claude Code hook bridge: https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/experimental/hooks-claude-code/src/index.ts#L222-L351
- [ds-proto] Hook protocol: https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/experimental/hook-protocol/README.md
- [ds-pm] Plugin manager: https://github.com/deepseek-ai/deepseek-harness/blob/22ddee3792402c3e70ec5f86a63c3e3e895a2f60/packages/client/ui-plugin-manager/README.md
