"""The decomposer inside a run: its claims join the templates, block like them,
and a failed call leaves the run on templates alone."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from adr.core.events import DEFAULT_DEADLINE_MS, DecisionEvent
from adr.core.verdict import Verdict
from adr.runtime import Runtime
from adr.verify.gateway import FakeModel, ModelError

CAPS = {
    "task_start": "advise",
    "pre_action": "ask_human",
    "post_action": "gate",
    "pre_completion": "gate",
}
REQUEST = (
    "Uploads sometimes fail to finish. Fix it and mark completed uploads with status completed."
)


def _claim(
    cid: str,
    checks: list[tuple[str, dict[str, Any]]],
    parent: str | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    return {
        "id": cid,
        "parent": parent,
        "text": text or f"Claim {cid}.",
        "kind": "state",
        "risk": "high",
        "required": True,
        "combine": "all",
        "checks": [{"kind": k, "params_json": json.dumps(p)} for k, p in checks],
        "agent_keywords": ["completed"],
        "do": f"Make {cid} hold.",
    }


class Session:
    def __init__(self, runtime: Runtime, model: FakeModel, workdir: Path) -> None:
        self.rt = Runtime(
            runtime.store,
            runtime.artifacts,
            {"claude_code": "gate"},
            decomposer_model=model,
            claims_in_background=False,  # these tests read the claims right after task start
        )
        self.workdir = workdir

    def send(self, step: dict[str, Any]) -> Verdict:
        cp = step["checkpoint"]
        return self.rt.handle(
            DecisionEvent.model_validate(
                {
                    **step,
                    "run_id": "s",
                    "harness": "claude_code",
                    "adapter_version": "0",
                    "capability": CAPS[cp],
                    "deadline_ms": DEFAULT_DEADLINE_MS[cp],
                }
            )
        )

    def start(self, request: str = REQUEST) -> None:
        self.send(
            {"checkpoint": "task_start", "task": {"request": request, "workdir": str(self.workdir)}}
        )

    def bash(self, command: str, output: str, code: int) -> None:
        self.send(
            {
                "checkpoint": "post_action",
                "action": {"tool": "Bash", "args": {"command": command}},
                "result": {"exit_code": code, "output": output},
            }
        )

    def edit(self, rel: str, content: str) -> None:
        (self.workdir / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.workdir / rel).write_text(content)
        path = str(self.workdir / rel)
        self.send(
            {
                "checkpoint": "post_action",
                "action": {"tool": "Edit", "args": {"file_path": path}, "target_paths": [path]},
                "result": {"exit_code": 0, "files_changed": [path]},
            }
        )

    def prove_template_claims(self) -> None:
        self.bash(
            "pytest tests/test_up.py::test_finishes -q",
            "F\nFAILED tests/test_up.py::test_finishes - stuck\n1 failed in 0.1s",
            1,
        )
        self.edit("app/upload.py", "status = 'processing'\n")
        self.bash("pytest -q", "tests/test_up.py::test_finishes PASSED\n9 passed in 1.0s", 0)

    def stop(self, message: str = "Fixed; uploads now complete.") -> Verdict:
        return self.send({"checkpoint": "pre_completion", "agent_message": message})


def _statuses(rt: Runtime) -> dict[str, str]:
    return {
        c["claim_id"].split("/", 1)[1]: c["status"]
        for c in rt.store.latest_claims("s")
        if "/agent/" not in c["claim_id"] and not _optional_policy_claim(c)
    }


def _optional_policy_claim(row: dict[str, Any]) -> bool:
    """The policy's advisory evidence-validity claims, settled only by model tiers."""
    claim = json.loads(row["claim_json"])
    return bool(claim["source"] == "policy" and not claim["required"])


def test_decomposer_claim_blocks_until_it_holds(runtime: Runtime, tmp_path: Path) -> None:
    status = _claim(
        "status_completed",
        [("file_contains", {"path": "app/upload.py", "pattern": "completed"})],
        text="Finished uploads are marked completed.",
    )
    model = FakeModel({"claims": [status]})
    s = Session(runtime, model, tmp_path)
    s.start()
    assert "app/" not in model.calls[0]["prompt"]  # the workdir was empty at task start

    s.prove_template_claims()
    v = s.stop()
    assert v.decision == "block"
    assert v.feedback is not None
    assert v.feedback.startswith("Claim: Finished uploads are marked completed.")
    assert "does not contain /completed/" in v.feedback

    s.edit("app/upload.py", "status = 'completed'\n")
    s.bash("pytest -q", "tests/test_up.py::test_finishes PASSED\n9 passed in 1.0s", 0)
    assert s.stop().decision == "allow"
    assert _statuses(s.rt) == {
        "original_failure_reproduced_then_passes": "supported",
        "existing_tests_still_pass": "supported",
        "d/status_completed": "supported",
    }
    [check] = [c for c in s.rt.store.checks_for_run("s") if c["tier"] == "decompose"]
    assert (check["tier"], check["method"], check["result"]) == (
        "decompose",
        "decomposer",
        "added 1 claims",
    )


def test_inner_gap_points_at_its_leaf(runtime: Runtime, tmp_path: Path) -> None:
    model = FakeModel(
        {
            "claims": [
                _claim("done", [], text="Uploads finish end to end."),
                _claim(
                    "marked",
                    [("file_contains", {"path": "app/upload.py", "pattern": "completed"})],
                    parent="done",
                    text="Finished uploads are marked completed.",
                ),
                _claim(
                    "scoped", [("changes_within", {"globs": ["app/*", "tests/*"]})], parent="done"
                ),
            ]
        }
    )
    s = Session(runtime, model, tmp_path)
    s.start()
    s.prove_template_claims()
    v = s.stop()
    assert v.decision == "block"
    assert v.claim_ids == ["s/d/marked"]
    assert (v.feedback or "").startswith("Claim: Finished uploads are marked completed.")
    assert _statuses(s.rt)["d/done"] == "refuted"
    assert _statuses(s.rt)["d/scoped"] == "supported"


def test_slot_filled_from_the_agents_message(runtime: Runtime, tmp_path: Path) -> None:
    named = _claim(
        "covered", [("test_passes_after_change", {"test": {"slot": "agent_named_test"}})]
    )
    s = Session(runtime, FakeModel({"claims": [named]}), tmp_path)
    s.start()
    s.prove_template_claims()
    v = s.stop("Fixed; uploads now complete.")
    assert v.decision == "block"
    assert "Not identified yet: the test you said covers this." in (v.feedback or "")
    assert s.stop("Fixed; test_finishes covers it and passes.").decision == "allow"


def test_model_failure_falls_back_to_templates(runtime: Runtime, tmp_path: Path) -> None:
    s = Session(runtime, FakeModel(ModelError("timed out")), tmp_path)
    s.start()
    [check] = [c for c in s.rt.store.checks_for_run("s") if c["tier"] == "decompose"]
    assert check["result"] == "fallback: timed out"
    # The templates are all that's left, and they're claims once a change and a test
    # run make their evidence possible.
    assert set(_statuses(s.rt)) == set()
    s.prove_template_claims()
    assert set(_statuses(s.rt)) == {
        "original_failure_reproduced_then_passes",
        "existing_tests_still_pass",
    }
    assert s.stop().decision == "allow"


def test_dropped_items_are_recorded(runtime: Runtime, tmp_path: Path) -> None:
    good = _claim("ok", [("file_exists", {"path": "app/upload.py"})])
    bad = _claim("bad", [("rm_rf", {})])
    s = Session(runtime, FakeModel({"claims": [good, bad]}), tmp_path)
    s.start()
    [check] = [c for c in s.rt.store.checks_for_run("s") if c["tier"] == "decompose"]
    assert check["result"].startswith("added 1 claims; dropped 2: claim bad check 0:")


def test_no_model_means_no_decomposer(runtime: Runtime) -> None:
    assert Runtime(runtime.store, runtime.artifacts).decomposer is None


def test_required_parent_with_only_optional_children(runtime: Runtime, tmp_path: Path) -> None:
    """Regression: the completion check raised KeyError for this shape, so the daemon
    returned an error and the stop went unchecked."""
    model = FakeModel(
        {
            "claims": [
                _claim("root", [], text="The upload module is in place."),
                {
                    **_claim("module", [("file_exists", {"path": "app/upload.py"})], parent="root"),
                    "required": False,
                },
            ]
        }
    )
    s = Session(runtime, model, tmp_path)
    s.start()
    s.bash(
        "pytest tests/test_up.py::test_finishes -q",
        "F\nFAILED tests/test_up.py::test_finishes - stuck\n1 failed in 0.1s",
        1,
    )
    s.send(
        {
            "checkpoint": "post_action",
            "action": {"tool": "Edit", "args": {}, "target_paths": ["elsewhere.py"]},
            "result": {"exit_code": 0, "files_changed": ["elsewhere.py"]},
        }
    )
    s.bash("pytest -q", "tests/test_up.py::test_finishes PASSED\n9 passed in 1.0s", 0)

    v = s.stop()
    assert v.decision == "block"
    assert v.claim_ids == ["s/d/module"]  # feedback goes to the leaf that has a check
    assert "app/upload.py does not exist." in (v.feedback or "")

    s.edit("app/upload.py", "status = 'completed'\n")
    s.bash("pytest -q", "tests/test_up.py::test_finishes PASSED\n9 passed in 1.0s", 0)
    assert s.stop().decision == "allow"
    assert _statuses(s.rt)["d/root"] == "supported"
