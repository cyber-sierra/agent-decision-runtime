from __future__ import annotations

import json
from pathlib import Path

import pytest

from adr.adapters.claude_code import ClaudeCodeAdapter
from adr.cli import FAIL_OPEN_STDOUT
from adr.core.events import Checkpoint
from adr.core.verdict import Verdict

HOOKS = Path(__file__).parents[1] / "fixtures" / "hooks" / "claude_code"
A = ClaudeCodeAdapter()


def _load(name: str) -> dict[str, object]:
    return json.loads((HOOKS / name).read_text())  # type: ignore[no-any-return]


def test_task_start() -> None:
    ev = A.translate(_load("user_prompt_submit.json"), "task_start")
    assert ev.run_id == "sess-abc" and ev.capability == "advise"
    assert ev.task is not None and ev.task.request.startswith("Files sometimes")
    assert ev.task.workdir == "/repo"


def test_pre_action() -> None:
    ev = A.translate(_load("pre_tool_use.json"), "pre_action")
    assert ev.action is not None and ev.action.tool == "Edit"
    assert ev.action.target_paths == ["/repo/app/upload_handler.py"]
    assert ev.deadline_ms == 1500


def test_post_action_carries_output() -> None:
    ev = A.translate(_load("post_tool_use.json"), "post_action")
    assert ev.result is not None and "1 passed" in (ev.result.output or "")


def test_stop_reads_last_assistant_message(tmp_path: Path) -> None:
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        "\n".join(
            json.dumps(e)
            for e in [
                {"type": "user", "message": {"role": "user", "content": "fix"}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Fixed."}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "x"}]}},
            ]
        )
    )
    payload = {**_load("stop.json"), "transcript_path": str(transcript)}
    assert A.translate(payload, "pre_completion").agent_message == "Fixed."


def test_no_plan_change_hook() -> None:
    with pytest.raises(ValueError):
        A.translate({}, "plan_change")


def _render(decision: str, checkpoint: Checkpoint) -> dict[str, object]:
    out = A.render(Verdict(decision=decision, feedback="Do X", record_id="r"), checkpoint)  # type: ignore[arg-type]
    assert out.exit_code == 0
    return json.loads(out.stdout) if out.stdout else {}


def test_render() -> None:
    assert _render("allow", "pre_action") == {}
    assert _render("block", "pre_action")["hookSpecificOutput"] == {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": "Do X",
    }
    ask = _render("ask_human", "pre_action")["hookSpecificOutput"]
    assert ask["permissionDecision"] == "ask"  # type: ignore[index]
    assert _render("block", "pre_completion") == {"decision": "block", "reason": "Do X"}
    assert _render("advise", "post_action")["hookSpecificOutput"] == {
        "hookEventName": "PostToolUse",
        "additionalContext": "Do X",
    }
    # Advise never sets permissionDecision: "allow" would skip the user's prompts.
    assert "permissionDecision" not in str(_render("advise", "pre_action"))
    assert "systemMessage" in _render("advise", "pre_completion")


@pytest.mark.parametrize(
    "checkpoint", ["task_start", "pre_action", "post_action", "pre_completion"]
)
def test_fail_open_matches_adapter_allow(checkpoint: Checkpoint) -> None:
    assert A.allow(checkpoint).stdout == FAIL_OPEN_STDOUT["claude_code"]
    assert A.allow(checkpoint).exit_code == 0
