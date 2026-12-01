"""The request's parts are told to the agent once, as context beside an allow, so it
covers each the first time (docs/09). Context isn't an intervention."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from adr.eval.regression import intervened
from adr.runtime import Runtime
from adr.verify.gateway import FakeModel
from tests.test_decomposer_runtime import Session, _claim

TEST = ("test_passes_after_change", {"test": "test_upload_completes"})


def _decomposition(*parts: str) -> dict[str, Any]:
    return {
        "parts": [{"id": f"p{n}", "text": t} for n, t in enumerate(parts, 1)],
        "claims": [{**_claim("marks", [TEST]), "covers": ["p1"]}],
    }


def _session(runtime: Runtime, tmp_path: Path, model: FakeModel, level: str = "gate") -> Session:
    s = Session(runtime, model, tmp_path)
    s.rt = Runtime(
        runtime.store,
        runtime.artifacts,
        {"claude_code": level},
        decomposer_model=model,
        claims_in_background=False,
    )
    return s


def _task_start(s: Session) -> Any:
    from tests.test_decomposer_runtime import REQUEST

    return s.send(
        {"checkpoint": "task_start", "task": {"request": REQUEST, "workdir": str(s.workdir)}}
    )


def test_a_multi_part_request_tells_the_agent_its_parts_once(
    runtime: Runtime, tmp_path: Path
) -> None:
    s = _session(runtime, tmp_path, FakeModel(_decomposition("fix uploads", "log the failures")))
    verdict = _task_start(s)
    assert verdict.decision == "allow" and not intervened(verdict)
    assert verdict.context == (
        "ADR: this request asks for 2 things. Cover each before you stop:\n"
        "1. fix uploads\n2. log the failures"
    )
    s.bash("ls", "app", 0)
    later = s.rt.store.verdicts_for_run("s")[-1]["verdict_json"]
    assert '"context":null' in later.replace(" ", "")  # told once


def test_a_single_part_request_says_nothing(runtime: Runtime, tmp_path: Path) -> None:
    s = _session(runtime, tmp_path, FakeModel(_decomposition("fix uploads")))
    assert _task_start(s).context is None


def test_observe_mode_says_nothing(runtime: Runtime, tmp_path: Path) -> None:
    model = FakeModel(_decomposition("fix uploads", "log the failures"))
    s = _session(runtime, tmp_path, model, level="observe")
    assert _task_start(s).context is None


def test_parts_that_land_after_task_start_come_with_the_next_tool_result(
    runtime: Runtime, tmp_path: Path
) -> None:
    s = _session(runtime, tmp_path, FakeModel(_decomposition("fix uploads")))
    _task_start(s)
    # As if the background decomposition landed only now.
    s.rt._contexts["s"].parts_note = "ADR: this request asks for 2 things."
    verdict = s.send(
        {
            "checkpoint": "post_action",
            "action": {"tool": "Bash", "args": {"command": "ls"}},
            "result": {"exit_code": 0, "output": "app"},
        }
    )
    assert verdict.decision == "allow" and verdict.context == "ADR: this request asks for 2 things."
