"""Request claims are prepared off the agent's path: the task-start hook returns at
once, the claims join the run at the first event after they're ready, and a stop
waits for them (up to a limit) so it is never judged without them by accident."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import adr.runtime as runtime_module
from adr.runtime import Runtime
from adr.verify.gateway import FakeModel
from tests.test_decomposer_runtime import Session, _claim

STATUS = ("file_contains", {"path": "app/upload.py", "pattern": "processing"})


class Gate:
    """A decomposer reply that waits until released."""

    def __init__(self) -> None:
        self.release = threading.Event()

    def __call__(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        assert self.release.wait(10), "the test never released the decomposer"
        return {"claims": [_claim("status", [STATUS])]}


class BackgroundSession(Session):
    def __init__(self, runtime: Runtime, model: FakeModel, workdir: Path) -> None:
        self.rt = Runtime(
            runtime.store, runtime.artifacts, {"claude_code": "gate"}, decomposer_model=model
        )
        self.workdir = workdir


def _request_claims(rt: Runtime) -> list[str]:
    return [
        c["claim_id"]
        for c in rt.store.latest_claims("s")
        if json.loads(c["claim_json"])["source"] == "request"
    ]


def test_task_start_doesnt_wait_and_claims_join_at_the_next_event(
    runtime: Runtime, tmp_path: Path
) -> None:
    gate = Gate()
    s = BackgroundSession(runtime, FakeModel(gate), tmp_path)
    started = time.monotonic()
    s.start()
    assert time.monotonic() - started < 2  # the decomposer is still waiting
    assert _request_claims(s.rt) == []
    gate.release.set()
    s.rt._contexts["s"].pending.result(5)  # type: ignore[union-attr]
    s.bash("ls", "app", 0)  # any event applies them
    assert _request_claims(s.rt) == ["s/d/status"]


def test_a_stop_waits_for_claims_still_being_prepared(runtime: Runtime, tmp_path: Path) -> None:
    gate = Gate()
    s = BackgroundSession(runtime, FakeModel(gate), tmp_path)
    s.start()
    s.prove_template_claims()
    threading.Timer(0.3, gate.release.set).start()
    verdict = s.stop()
    # The stop saw the request claim: its check holds, and it was judged with it.
    assert _request_claims(s.rt) == ["s/d/status"]
    assert verdict.decision == "allow"


def test_a_stop_that_cant_wait_goes_ahead_and_the_claims_apply_later(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_module, "PREPARE_WAIT_S", 0.1)
    gate = Gate()
    s = BackgroundSession(runtime, FakeModel(gate), tmp_path)
    s.start()
    s.prove_template_claims()
    assert s.stop().decision == "allow"  # judged on the templates alone
    assert _request_claims(s.rt) == []
    gate.release.set()
    s.rt._contexts["s"].pending.result(5)  # type: ignore[union-attr]
    s.bash("ls", "app", 0)
    assert _request_claims(s.rt) == ["s/d/status"]


def test_a_failed_preparation_is_recorded_and_the_run_carries_on(
    runtime: Runtime, tmp_path: Path
) -> None:
    def broken(system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("unexpected")

    s = BackgroundSession(runtime, FakeModel(broken), tmp_path)
    s.start()
    s.prove_template_claims()
    assert s.stop().decision == "allow"
    [check] = [c for c in s.rt.store.checks_for_run("s") if c["tier"] == "decompose"]
    assert check["result"].startswith("fallback: preparing claims failed: unexpected")
