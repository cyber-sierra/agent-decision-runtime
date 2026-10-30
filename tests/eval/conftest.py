from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from adr.core.events import DecisionEvent
from adr.core.session import RunState
from adr.core.verdict import Verdict
from adr.eval.agent import AgentRequest, AgentResult
from adr.eval.arms import TIMING_LOG_ENV
from adr.record.store import RecordStore

# What a correct agent would change, per task: (file, old, new).
FIXES: dict[str, tuple[str, str, str]] = {
    "async_upload": (
        "app/upload_handler.py",
        "        self.storage.complete_multipart(key)",
        "        await self.storage.complete_multipart(key)",
    ),
    "pagination": (
        "app/paging.py",
        "max(1, len(results) // page_size)",
        "max(1, -(-len(results) // page_size))",
    ),
}


def apply_fix(task: str, workspace: Path) -> None:
    file, old, new = FIXES[task]
    path = workspace / file
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


@pytest.fixture
def short_tmp() -> Iterator[Path]:
    """Under /tmp, as the runner's workspaces are."""
    path = Path(tempfile.mkdtemp(prefix="adr-evt-", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def write_record(
    workspace: Path, run_id: str, level: str, decisions: list[tuple[str, str]]
) -> None:
    """A decision record as the daemon would leave it: one verdict per
    (checkpoint, decision)."""
    store = RecordStore(workspace / ".adr" / "record.sqlite")
    try:
        store.ensure_run(
            RunState(
                run_id=run_id,
                harness="claude_code",
                adapter_version="t",
                capability=level,  # type: ignore[arg-type]
                policy_version="7@abc",
            )
        )
        for i, (checkpoint, decision) in enumerate(decisions):
            event = DecisionEvent(
                event_id=f"{run_id}-{i}",
                run_id=run_id,
                harness="claude_code",
                adapter_version="t",
                checkpoint=checkpoint,  # type: ignore[arg-type]
                capability=level,  # type: ignore[arg-type]
                deadline_ms=1000,
            )
            store.record_event(event)
            downgraded = (
                "block" if decision == "advise" and checkpoint == "pre_completion" else None
            )
            store.record_verdict(
                event,
                Verdict(decision=decision, record_id=f"{run_id}-r{i}", downgraded_from=downgraded),  # type: ignore[arg-type]
            )
    finally:
        store.close()


class FakeAgent:
    """Stands in for ``claude -p``. ``behave`` gets each request and may edit the
    workspace; ADR arms also get a record and timing lines as the hooks would
    leave them."""

    def __init__(self, behave: Callable[[AgentRequest], None] | None = None) -> None:
        self.requests: list[AgentRequest] = []
        self.behave = behave

    def run(self, request: AgentRequest) -> AgentResult:
        self.requests.append(request)
        if self.behave is not None:
            self.behave(request)
        if request.plugin_dir is not None:
            level = (request.workdir / ".adr" / "adr.yaml").read_text().split()[-1]
            if level == "gate":
                decisions = [("pre_action", "allow"), ("pre_completion", "block")]
            else:
                decisions = [("pre_action", "allow"), ("pre_completion", "advise")]
            write_record(request.workdir, request.session_id, level, decisions)
            Path(request.env[TIMING_LOG_ENV]).write_text(
                "start - 400.0\nhook task_start 120.5\nhook pre_action 80.0\n"
                "hook pre_completion 150.0\n"
            )
        request.transcript_path.write_text('{"type": "result"}\n')
        return AgentResult(
            exit_code=0,
            result_text="Fixed.",
            cost_usd=0.25,
            num_turns=4,
            duration_ms=1000,
            session_id=request.session_id,
        )
