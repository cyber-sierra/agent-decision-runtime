"""The user's config applied to a live runtime: the level changes mid-run, and
the one-line user status appears only when it changes."""

from __future__ import annotations

import json
from pathlib import Path

from adr.adapters.claude_code import ClaudeCodeAdapter
from adr.core.verdict import Verdict
from adr.runtime import Runtime

HOOKS = Path(__file__).parent / "fixtures" / "hooks" / "claude_code"
REPORT = (
    f".adr/reports/{json.loads((HOOKS / 'user_prompt_submit.json').read_text())['session_id']}.md"
)
ADAPTER = ClaudeCodeAdapter()


def _send(rt: Runtime, checkpoint: str, fixture: str, **changes: object) -> Verdict:
    payload = {**json.loads((HOOKS / fixture).read_text()), **changes}
    return rt.handle(ADAPTER.translate(payload, checkpoint))  # type: ignore[arg-type]


def test_level_change_applies_to_a_running_run(runtime: Runtime) -> None:
    _send(runtime, "task_start", "user_prompt_submit.json")
    _send(runtime, "post_action", "post_tool_use_edit.json")  # a change: the template claims apply
    assert _send(runtime, "pre_completion", "stop.json").decision == "advise"

    runtime.configure(user_levels={"claude_code": "gate"})
    blocked = _send(runtime, "pre_completion", "stop.json")
    assert blocked.decision == "block"
    run_id = json.loads((HOOKS / "stop.json").read_text())["session_id"]
    assert runtime.store.get_run(run_id)["capability"] == "gate"  # type: ignore[index]

    # A lower level never reaches a running session: the agent can write the
    # config file too, and lowering its own level would let it stop unchecked.
    runtime.configure(user_levels={"claude_code": "observe"})
    _send(runtime, "post_action", "post_tool_use.json")  # new evidence: not a loop
    assert _send(runtime, "pre_completion", "stop.json").decision == "block"
    assert runtime.store.get_run(run_id)["capability"] == "gate"  # type: ignore[index]
    # It applies to the next session.
    fresh = _send(runtime, "pre_completion", "stop.json", session_id="next-session")
    assert fresh.decision == "allow"


def test_user_status_only_when_it_changes(runtime: Runtime) -> None:
    started = _send(runtime, "task_start", "user_prompt_submit.json")
    assert started.user_status is None  # no change yet, so no claim is required yet
    assert _send(runtime, "pre_action", "pre_tool_use.json").user_status is None
    # The edit brings the template claims in; the user hears it once.
    edited = _send(runtime, "post_action", "post_tool_use_edit.json")
    assert edited.user_status == f"ADR: 0 of 2 required claims supported. Details: {REPORT}"
    assert _send(runtime, "post_action", "post_tool_use.json").user_status is None
    # Always at a stop, so the user sees where the run ended.
    stop = _send(runtime, "pre_completion", "stop.json")
    assert stop.user_status == f"ADR: 0 of 2 required claims supported. Details: {REPORT}"
    rendered = json.loads(
        ADAPTER.render(
            stop, ADAPTER.translate(json.loads((HOOKS / "stop.json").read_text()), "pre_completion")
        ).stdout
    )
    assert rendered["systemMessage"].startswith(
        f"ADR: 0 of 2 required claims supported. Details: {REPORT}\nADR: "
    )


def test_observe_is_silent(runtime: Runtime) -> None:
    runtime.configure(user_levels={"claude_code": "observe"})
    verdicts = [
        _send(runtime, "task_start", "user_prompt_submit.json"),
        _send(runtime, "pre_completion", "stop.json"),
    ]
    assert all(v.user_status is None and v.decision == "allow" for v in verdicts)


def test_adr_commands_are_not_tasks(runtime: Runtime) -> None:
    command = _send(
        runtime, "task_start", "user_prompt_submit.json", prompt="/runtime-verdict:status"
    )
    assert command.decision == "allow" and command.user_status is None
    run_id = json.loads((HOOKS / "user_prompt_submit.json").read_text())["session_id"]
    assert runtime.store.latest_claims(run_id) == []
    # The real request that follows still gets its claims (required once a change
    # makes their evidence possible).
    started = _send(runtime, "task_start", "user_prompt_submit.json")
    assert started.user_status is None and runtime.store.latest_claims(run_id)
    edited = _send(runtime, "post_action", "post_tool_use_edit.json")
    assert edited.user_status == f"ADR: 0 of 2 required claims supported. Details: {REPORT}"
