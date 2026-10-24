"""Claude Code adapter: hook payload in, native hook JSON out.

M0 skeleton. Payload and response shapes follow the Claude Code hooks docs; the M0
spike confirms them against captured payloads in tests/fixtures/hooks/claude_code/.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from adr.core.adapter import HookOutput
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

_HOOK_EVENT: dict[Checkpoint, str] = {
    "task_start": "UserPromptSubmit",
    "pre_action": "PreToolUse",
    "post_action": "PostToolUse",
    "pre_completion": "Stop",
}

_PATH_ARGS = ("file_path", "path", "notebook_path")
_TRANSCRIPT_TAIL_BYTES = 256 * 1024


def _target_paths(tool_input: dict[str, Any]) -> list[str]:
    return [str(tool_input[k]) for k in _PATH_ARGS if isinstance(tool_input.get(k), str)]


def _output_text(tool_response: Any) -> str | None:
    if tool_response is None:
        return None
    if isinstance(tool_response, str):
        return tool_response
    return json.dumps(tool_response, sort_keys=True, default=str)


def _last_assistant_text(transcript_path: str | None) -> str | None:
    """Best effort: the text of the last assistant message in the transcript."""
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
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = entry.get("message") if isinstance(entry, dict) else None
        if entry.get("type") != "assistant" or not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            texts = [c.get("text", "") for c in content if c.get("type") == "text"]
            if any(texts):
                return "\n".join(t for t in texts if t)
    return None


class ClaudeCodeAdapter:
    name = "claude_code"
    version = "0.0.1"
    capabilities: dict[Checkpoint, Capability] = {
        "task_start": "advise",  # UserPromptSubmit additionalContext
        "pre_action": "ask_human",  # PreToolUse deny with reason, or "ask"
        "post_action": "gate",  # PostToolUse decision=block feeds the reason back
        "pre_completion": "gate",  # Stop decision=block keeps the agent going
    }

    def translate(self, payload: dict[str, Any], checkpoint: Checkpoint) -> DecisionEvent:
        if checkpoint not in self.capabilities:
            raise ValueError(f"Claude Code has no hook for checkpoint {checkpoint!r}")
        tool_input = payload.get("tool_input") or {}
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
                TaskContext(
                    request=str(payload.get("prompt", "")),
                    workdir=str(payload.get("cwd", "")),
                )
                if checkpoint == "task_start"
                else None
            ),
            action=action,
            result=(
                ActionResult(output=_output_text(payload.get("tool_response")))
                if checkpoint == "post_action"
                else None
            ),
            agent_message=(
                _last_assistant_text(payload.get("transcript_path"))
                if checkpoint == "pre_completion"
                else None
            ),
            deadline_ms=DEFAULT_DEADLINE_MS[checkpoint],
        )

    def allow(self, checkpoint: Checkpoint) -> HookOutput:
        return HookOutput()

    def render(self, verdict: Verdict, checkpoint: Checkpoint) -> HookOutput:
        if verdict.decision == "allow" or not verdict.feedback:
            return self.allow(checkpoint)
        hook_event = _HOOK_EVENT[checkpoint]
        reason = verdict.feedback
        out: dict[str, Any]
        if verdict.decision == "advise":
            if checkpoint == "pre_completion":
                # Stop has no channel to the agent short of blocking; tell the user.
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
        return HookOutput(stdout=json.dumps(out))
