"""Claude Code adapter: hook payload in, native hook JSON out.

Payload and response shapes were confirmed in the M0 spike against the hooks
reference and Claude Code 2.1.295; see docs/05-adapter-capability-matrix.md and
tests/fixtures/hooks/claude_code/.

Hook wiring: UserPromptSubmit -> task_start, PreToolUse -> pre_action, PostToolUse
and PostToolUseFailure -> post_action (a tool that fails fires only the latter),
Stop -> pre_completion.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from adr.core.adapter import HookOutput, Turn
from adr.core.events import (
    DEFAULT_DEADLINE_MS,
    Action,
    ActionResult,
    Capability,
    Checkpoint,
    DecisionEvent,
    TaskContext,
)
from adr.core.verdict import Verdict

# The hook each checkpoint renders for when the payload does not name one.
_HOOK_EVENT: dict[Checkpoint, str] = {
    "task_start": "UserPromptSubmit",
    "pre_action": "PreToolUse",
    "post_action": "PostToolUse",
    "pre_completion": "Stop",
}
_FAILURE_EVENT = "PostToolUseFailure"
# Claude Code rejects hookSpecificOutput whose hookEventName is not the hook it ran
# for, so render only ever names one of these.
_NATIVE_EVENTS: dict[Checkpoint, tuple[str, ...]] = {
    "task_start": ("UserPromptSubmit",),
    "pre_action": ("PreToolUse",),
    "post_action": ("PostToolUse", _FAILURE_EVENT),
    "pre_completion": ("Stop",),
}

_PATH_ARGS = ("file_path", "path", "notebook_path")
_SHELL_TOOLS = ("Bash", "PowerShell")
_FILE_WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
_EXIT_CODE = re.compile(r"\AExit code (-?\d+)")
_TRANSCRIPT_TAIL_BYTES = 256 * 1024
# The ADR plugin's own slash commands (/runtime-verdict:status, ...) reach UserPromptSubmit
# like any prompt, but they are not tasks.
_OWN_COMMAND_PREFIX = "/runtime-verdict:"


def _target_paths(tool_input: dict[str, Any]) -> list[str]:
    return [str(tool_input[k]) for k in _PATH_ARGS if isinstance(tool_input.get(k), str)]


def _output_text(tool_response: Any) -> str | None:
    if tool_response is None:
        return None
    if isinstance(tool_response, str):
        return tool_response
    return json.dumps(tool_response, sort_keys=True, default=str)


def _action_result(payload: dict[str, Any]) -> ActionResult:
    if payload.get("hook_event_name") == _FAILURE_EVENT:
        # Shell failures start "Exit code N"; other tools send a bare message.
        error = str(payload.get("error") or "")
        match = _EXIT_CODE.match(error)
        return ActionResult(exit_code=int(match.group(1)) if match else None, output=error)
    response = payload.get("tool_response")
    tool = payload.get("tool_name")
    files_changed: list[str] = []
    if tool in _FILE_WRITE_TOOLS:
        files_changed = _target_paths(payload.get("tool_input") or {})
    elif isinstance(response, dict) and isinstance(response.get("bashEditDiff"), dict):
        # Best effort, and only when Claude Code records Bash diffs (2.1.269+).
        changed = response["bashEditDiff"].get("changedFiles")
        files_changed = [str(f) for f in changed] if isinstance(changed, list) else []
    exit_code = None
    # A shell command that exits non-zero fires PostToolUseFailure instead, so a
    # finished foreground command seen here exited 0.
    if (
        tool in _SHELL_TOOLS
        and isinstance(response, dict)
        and not response.get("interrupted")
        and not response.get("backgroundTaskId")
    ):
        exit_code = 0
    return ActionResult(
        exit_code=exit_code, output=_output_text(response), files_changed=files_changed
    )


def _last_assistant_text(transcript_path: str | None) -> str | None:
    """Fallback for Stop payloads without last_assistant_message, which Claude Code
    omits when the final message has no text. The transcript may lag the turn."""
    if not transcript_path:
        return None
    path = Path(transcript_path)
    try:
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - _TRANSCRIPT_TAIL_BYTES))
            lines = f.read().decode(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            text = _text_of(json.loads(line))
        except json.JSONDecodeError:
            continue
        if text:
            return text
    return None


def _text_of(entry: Any) -> str | None:
    """The text an assistant transcript entry holds, if any (tool calls hold none)."""
    message = entry.get("message") if isinstance(entry, dict) else None
    if entry.get("type") != "assistant" or not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content or None
    if isinstance(content, list):
        texts = [
            c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"
        ]
        return "\n".join(t for t in texts if t) or None
    return None


def read_turns(transcript_path: str, offset: int) -> tuple[list[Turn], int]:
    """Assistant messages with text added to the transcript since ``offset``. Only
    complete lines are read (Claude Code may be mid-write), at most one tail's
    worth per call; a transcript that shrank is read again from the start."""
    path = Path(transcript_path)
    try:
        size = path.stat().st_size
        if size < offset:
            offset = 0
        with path.open("rb") as f:
            f.seek(offset)
            data = f.read(_TRANSCRIPT_TAIL_BYTES)
    except OSError:
        return [], offset
    end = data.rfind(b"\n") + 1
    if end == 0 and len(data) == _TRANSCRIPT_TAIL_BYTES:
        # One line longer than the window (a big tool output): step past it. The
        # next read starts mid-line, and that fragment fails to parse and is skipped.
        return [], offset + len(data)
    turns = []
    for line in data[:end].decode(errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        text = _text_of(entry)
        if text:
            turns.append(Turn(str(entry.get("uuid") or ""), text))
    return turns, offset + end


def _agent_message(payload: dict[str, Any]) -> str | None:
    message = payload.get("last_assistant_message")
    if isinstance(message, str) and message:
        return message
    return _last_assistant_text(payload.get("transcript_path"))


class ClaudeCodeAdapter:
    name = "claude_code"
    version = "0.1.0"
    capabilities: dict[Checkpoint, Capability] = {
        # UserPromptSubmit additionalContext. Its block reason goes to the user only.
        "task_start": "advise",
        # PreToolUse deny: the reason is shown to Claude. ask: shown to the user.
        "pre_action": "ask_human",
        # PostToolUse decision=block puts the reason next to the tool result; the
        # tool has already run, so this gates the next step, not the action.
        "post_action": "gate",
        # Stop decision=block: the reason is shown to Claude and the turn goes on.
        "pre_completion": "gate",
    }

    def translate(self, payload: dict[str, Any], checkpoint: Checkpoint) -> DecisionEvent:
        if checkpoint not in self.capabilities:
            raise ValueError(f"Claude Code has no hook for checkpoint {checkpoint!r}")
        native_event = payload.get("hook_event_name")
        transcript = payload.get("transcript_path")
        tool_input = payload.get("tool_input") or {}
        prompt = str(payload.get("prompt", ""))
        action = (
            Action(
                tool=str(payload.get("tool_name", "")),
                args=tool_input,
                target_paths=_target_paths(tool_input),
            )
            if checkpoint in ("pre_action", "post_action")
            else None
        )
        return DecisionEvent(
            run_id=str(payload.get("session_id") or "unknown"),
            harness=self.name,
            adapter_version=self.version,
            checkpoint=checkpoint,
            capability=self.capabilities[checkpoint],
            task=(
                TaskContext(request=prompt, workdir=str(payload.get("cwd", "")))
                if checkpoint == "task_start" and not prompt.startswith(_OWN_COMMAND_PREFIX)
                else None
            ),
            action=action,
            result=_action_result(payload) if checkpoint == "post_action" else None,
            agent_message=_agent_message(payload) if checkpoint == "pre_completion" else None,
            native_event=native_event if isinstance(native_event, str) else None,
            transcript_path=transcript if isinstance(transcript, str) and transcript else None,
            deadline_ms=DEFAULT_DEADLINE_MS[checkpoint],
        )

    def allow(self, checkpoint: Checkpoint) -> HookOutput:
        return HookOutput()

    def turns(self, transcript_path: str, offset: int) -> tuple[list[Turn], int]:
        return read_turns(transcript_path, offset)

    def render(self, verdict: Verdict, event: DecisionEvent) -> HookOutput:
        out = self._render(verdict, event)
        if verdict.user_status:
            # systemMessage goes to the user only, on every hook ADR uses.
            note = out.get("systemMessage")
            out["systemMessage"] = f"{verdict.user_status}\n{note}" if note else verdict.user_status
        return HookOutput(stdout=json.dumps(out)) if out else self.allow(event.checkpoint)

    def _render(self, verdict: Verdict, event: DecisionEvent) -> dict[str, Any]:
        checkpoint = event.checkpoint
        hook_event = event.native_event
        if hook_event not in _NATIVE_EVENTS.get(checkpoint, ()):
            hook_event = _HOOK_EVENT[checkpoint]
        if verdict.decision == "allow":
            # Context informs Claude without intervening. Not at Stop, where
            # additionalContext would keep the turn going.
            if verdict.context and checkpoint != "pre_completion":
                return {
                    "hookSpecificOutput": {
                        "hookEventName": hook_event,
                        "additionalContext": verdict.context,
                    }
                }
            return {}
        if not verdict.feedback:
            return {}
        reason = verdict.feedback
        out: dict[str, Any]
        if verdict.decision == "advise" or hook_event == _FAILURE_EVENT:
            # PostToolUseFailure documents only additionalContext, and the tool has
            # already failed, so a block there is delivered as context too.
            if checkpoint == "pre_completion":
                # Stop's additionalContext would keep the turn going, which is a
                # block; advice at Stop goes to the user instead.
                out = {"systemMessage": f"ADR: {reason}"}
            else:
                out = {
                    "hookSpecificOutput": {"hookEventName": hook_event, "additionalContext": reason}
                }
        elif checkpoint == "pre_action":
            decision = "ask" if verdict.decision == "ask_human" else "deny"
            out = {
                "hookSpecificOutput": {
                    "hookEventName": hook_event,
                    "permissionDecision": decision,
                    "permissionDecisionReason": reason,
                }
            }
        else:
            out = {"decision": "block", "reason": reason}
        return out
