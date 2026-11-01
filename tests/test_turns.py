"""R8: what the agent says between hooks, read from Claude Code's transcript and
recorded per turn with the claims it asserts and their status at that moment."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from adr.adapters.claude_code import ClaudeCodeAdapter
from adr.adapters.claude_code.adapter import read_turns
from adr.record.report import render_report
from adr.runtime import Runtime
from adr.verify.gateway import FakeModel
from tests.test_decomposer_runtime import Session


def _say(path: Path, text: str, uuid: str, partial: bool = False) -> None:
    entry = {
        "type": "assistant",
        "uuid": uuid,
        "message": {"content": [{"type": "text", "text": text}]},
    }
    with path.open("a") as f:
        f.write(json.dumps(entry) + ("" if partial else "\n"))


def _tool_call(path: Path) -> None:
    entry = {"type": "assistant", "uuid": "t", "message": {"content": [{"type": "tool_use"}]}}
    with path.open("a") as f:
        f.write(json.dumps(entry) + "\n" + json.dumps({"type": "user", "message": {}}) + "\n")


def test_read_turns_takes_only_new_complete_messages(tmp_path: Path) -> None:
    t = tmp_path / "t.jsonl"
    _say(t, "Looking at the upload code.", "a")
    _tool_call(t)
    _say(t, "Half written", "b", partial=True)
    turns, offset = read_turns(str(t), 0)
    assert [(x.message_id, x.text) for x in turns] == [("a", "Looking at the upload code.")]
    with t.open("a") as f:
        f.write("\n")  # the half-written line completes
    turns, offset = read_turns(str(t), offset)
    assert [x.message_id for x in turns] == ["b"]
    assert read_turns(str(t), offset) == ([], offset)
    t.write_text("")  # a new transcript at the same path is read from the start
    _say(t, "Fresh.", "c")
    assert [x.message_id for x in read_turns(str(t), offset)[0]] == ["c"]
    assert read_turns(str(tmp_path / "missing.jsonl"), 5) == ([], 5)


def test_the_adapter_passes_the_transcript_on() -> None:
    event = ClaudeCodeAdapter().translate(
        {"session_id": "s", "tool_name": "Bash", "transcript_path": "/x/t.jsonl"}, "pre_action"
    )
    assert event.transcript_path == "/x/t.jsonl"


def _hook(s: Session, transcript: Path, step: dict[str, Any]) -> Any:
    return s.send({**step, "transcript_path": str(transcript)})


def test_each_turn_is_recorded_once_with_what_it_asserted(runtime: Runtime, tmp_path: Path) -> None:
    t = tmp_path / "t.jsonl"
    s = Session(runtime, FakeModel({"claims": []}), tmp_path)
    s.start()
    # A test file and a change: the template claims' evidence is now possible.
    s.edit("tests/test_up.py", "def test_finishes():\n    pass\n")
    _say(t, "Found it: the handler never awaits the final part.", "1")
    _say(t, "Fixed, uploads now complete.", "2")  # said before any test ran
    _hook(
        s,
        t,
        {
            "checkpoint": "post_action",
            "action": {"tool": "Bash", "args": {"command": "ls"}},
            "result": {"exit_code": 0},
        },
    )
    _hook(
        s,
        t,
        {
            "checkpoint": "post_action",
            "action": {"tool": "Bash", "args": {"command": "ls"}},
            "result": {"exit_code": 0},
        },
    )
    rows = s.rt.store.turns_for_run("s")
    assert [(r["seq"], r["message_id"]) for r in rows] == [(1, "1"), (2, "2")]  # once each
    assert json.loads(rows[0]["asserted_json"]) == []
    [asserted] = json.loads(rows[1]["asserted_json"])
    assert asserted["claim"] == "s/original_failure_reproduced_then_passes"
    assert asserted["status"] == "uncertain" and asserted["hedged"] is False
    report = render_report(s.rt.store, "s")
    assert "## Turns (2)" in report and "Claims asserted before they were shown: 1." in report


def test_no_transcript_no_turns(runtime: Runtime, tmp_path: Path) -> None:
    s = Session(runtime, FakeModel({"claims": []}), tmp_path)
    s.start()
    s.bash("ls", "app", 0)
    assert s.rt.store.turns_for_run("s") == []
    assert "## Turns" not in render_report(s.rt.store, "s")


def test_a_line_longer_than_the_window_does_not_stall_reading(tmp_path: Path) -> None:
    t = tmp_path / "t.jsonl"
    huge = {"type": "user", "message": {"content": "x" * (600 * 1024)}}
    t.write_text(json.dumps(huge) + "\n")
    _say(t, "After the big output.", "z")
    offset, seen = 0, []
    for _ in range(10):
        turns, offset = read_turns(str(t), offset)
        seen += [x.message_id for x in turns]
    assert seen == ["z"] and offset == t.stat().st_size
