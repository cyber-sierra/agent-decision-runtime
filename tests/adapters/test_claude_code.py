from __future__ import annotations

import json
from pathlib import Path

import pytest

from adr.adapters.claude_code import ClaudeCodeAdapter
from adr.cli import FAIL_OPEN_STDOUT
from adr.core.events import Checkpoint, DecisionEvent
from adr.core.verdict import Verdict

HOOKS = Path(__file__).parents[1] / "fixtures" / "hooks" / "claude_code"
A = ClaudeCodeAdapter()
CWD = "/home/dev/upload-service"


def _load(name: str) -> dict[str, object]:
    return json.loads((HOOKS / name).read_text())  # type: ignore[no-any-return]


def test_task_start() -> None:
    ev = A.translate(_load("user_prompt_submit.json"), "task_start")
    assert ev.run_id == "00fcc4c8-2bb4-4d0e-a48c-c02142325dd7" and ev.capability == "advise"
    assert ev.task is not None and ev.task.request.startswith("Files sometimes")
    assert ev.task.workdir == CWD
    assert ev.native_event == "UserPromptSubmit"


def test_pre_action() -> None:
    ev = A.translate(_load("pre_tool_use.json"), "pre_action")
    assert ev.action is not None and ev.action.tool == "Edit"
    assert ev.action.target_paths == [f"{CWD}/app/upload_handler.py"]
    assert ev.deadline_ms == 1500


def test_post_action_carries_output() -> None:
    ev = A.translate(_load("post_tool_use.json"), "post_action")
    assert ev.result is not None and "1 passed" in (ev.result.output or "")
    # A non-zero exit fires PostToolUseFailure, so a finished Bash call exited 0.
    assert ev.result.exit_code == 0
    assert ev.native_event == "PostToolUse"


def test_post_action_failure() -> None:
    ev = A.translate(_load("post_tool_use_failure.json"), "post_action")
    assert ev.native_event == "PostToolUseFailure"
    assert ev.result is not None and ev.result.exit_code == 1
    assert "1 failed" in (ev.result.output or "")


def test_post_action_files_changed() -> None:
    edit = {**_load("pre_tool_use.json"), "hook_event_name": "PostToolUse"}
    edit["tool_response"] = {"filePath": f"{CWD}/app/upload_handler.py"}
    ev = A.translate(edit, "post_action")
    assert ev.result is not None and ev.result.files_changed == [f"{CWD}/app/upload_handler.py"]
    assert ev.result.exit_code is None

    bash = _load("post_tool_use.json")
    bash["tool_response"] = {
        "stdout": "",
        "stderr": "",
        "interrupted": False,
        "isImage": False,
        "bashEditDiff": {"changedFiles": [f"{CWD}/a.py"], "files": [], "moreFiles": 0},
    }
    ev = A.translate(bash, "post_action")
    assert ev.result is not None and ev.result.files_changed == [f"{CWD}/a.py"]


def test_stop_uses_last_assistant_message() -> None:
    ev = A.translate(_load("stop.json"), "pre_completion")
    assert ev.agent_message is not None and ev.agent_message.startswith("Fixed: uploads")


def test_stop_falls_back_to_transcript(tmp_path: Path) -> None:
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
    del payload["last_assistant_message"]  # omitted when the last message has no text
    assert A.translate(payload, "pre_completion").agent_message == "Fixed."


def test_no_plan_change_hook() -> None:
    with pytest.raises(ValueError):
        A.translate({}, "plan_change")


def _event(checkpoint: Checkpoint, native_event: str | None = None) -> DecisionEvent:
    return DecisionEvent(
        run_id="r",
        harness=A.name,
        adapter_version=A.version,
        checkpoint=checkpoint,
        capability=A.capabilities[checkpoint],
        native_event=native_event,
        deadline_ms=1000,
    )


def _render(
    decision: str, checkpoint: Checkpoint, native_event: str | None = None
) -> dict[str, object]:
    verdict = Verdict(decision=decision, feedback="Do X", record_id="r")  # type: ignore[arg-type]
    out = A.render(verdict, _event(checkpoint, native_event))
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
    assert _render("block", "post_action") == {"decision": "block", "reason": "Do X"}
    assert _render("advise", "post_action")["hookSpecificOutput"] == {
        "hookEventName": "PostToolUse",
        "additionalContext": "Do X",
    }
    assert _render("advise", "task_start")["hookSpecificOutput"] == {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": "Do X",
    }
    # Advise never sets permissionDecision: "allow" would skip the user's prompts.
    assert "permissionDecision" not in str(_render("advise", "pre_action"))
    # Stop's additionalContext keeps the turn going, so advice there goes to the user.
    assert _render("advise", "pre_completion") == {"systemMessage": "ADR: Do X"}


@pytest.mark.parametrize("decision", ["advise", "block"])
def test_render_names_the_hook_that_fired(decision: str) -> None:
    # Claude Code rejects output naming a different hook, and PostToolUseFailure
    # documents only additionalContext.
    assert _render(decision, "post_action", "PostToolUseFailure") == {
        "hookSpecificOutput": {"hookEventName": "PostToolUseFailure", "additionalContext": "Do X"}
    }


def test_render_ignores_unknown_native_event() -> None:
    out = _render("advise", "post_action", "SomethingElse")
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"  # type: ignore[index]


@pytest.mark.parametrize(
    "checkpoint", ["task_start", "pre_action", "post_action", "pre_completion"]
)
def test_fail_open_matches_adapter_allow(checkpoint: Checkpoint) -> None:
    assert A.allow(checkpoint).stdout == FAIL_OPEN_STDOUT["claude_code"]
    assert A.allow(checkpoint).exit_code == 0


def test_context_on_an_allow_is_told_to_claude_but_not_at_stop() -> None:
    verdict = Verdict(
        decision="allow", context="ADR: this request asks for 2 things.", record_id="r"
    )
    out = json.loads(A.render(verdict, _event("task_start")).stdout)
    assert out["hookSpecificOutput"] == {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": "ADR: this request asks for 2 things.",
    }
    # Stop's additionalContext would keep the turn going.
    assert A.render(verdict, _event("pre_completion")) == A.allow("pre_completion")
