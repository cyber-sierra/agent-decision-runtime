from __future__ import annotations

import subprocess
from pathlib import Path

from adr.core.events import Action, ActionResult, DecisionEvent
from adr.verify.deterministic.ledger import Ledger
from adr.verify.evidence import ITEM_CAP, EvidenceSource, build_packet

FAIL = "FAILED tests/test_a.py::test_b - boom\n1 failed, 1 passed in 0.1s"


def _ledger(output: str) -> Ledger:
    ledger = Ledger()
    ledger.add(
        DecisionEvent(
            run_id="r",
            harness="replay",
            adapter_version="0",
            checkpoint="post_action",
            capability="observe",
            deadline_ms=1000,
            action=Action(tool="Bash", args={"command": "pytest tests/test_a.py"}),
            result=ActionResult(exit_code=1, output_refs=["out1"]),
        ),
        output,
    )
    return ledger


def _repo(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(
        "def test_a():\n    assert True\n\n\ndef test_b():\n    assert upload() == 'done'\n"
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "x"],
        cwd=tmp_path,
        check=True,
    )
    (tmp_path / "app.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "app.py"], cwd=tmp_path, check=True)
    return tmp_path


def test_packet_selects_typed_hashed_evidence(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    source = EvidenceSource(
        ledger=_ledger(FAIL),
        workdir=repo,
        request="Fix the upload",
        agent_message="Fixed. password=hunter22",
        read_artifact={"out1": FAIL}.__getitem__,
    )
    packet = build_packet(
        "The reproducing test exercises the failure",
        "evidence_validity",
        "Does the test exercise completion?",
        [
            "request",
            "reproducing_test_source",
            "reproducing_test_output",
            "agent_message",
            "last_test_output",
        ],
        source,
    )
    by_kind = {i.kind: i for i in packet.items}
    assert by_kind["reproducing_test_source"].text.startswith("def test_b():")
    assert "test_a" not in by_kind["reproducing_test_source"].text  # only that function
    assert by_kind["reproducing_test_output"].text == FAIL
    assert "hunter22" not in by_kind["agent_message"].text  # redacted before it leaves
    assert by_kind["last_test_output"].hash == by_kind["reproducing_test_output"].hash  # same text
    assert (
        packet.hash
        == build_packet(
            packet.claim, packet.claim_kind, packet.question, [i.kind for i in packet.items], source
        ).hash
    )


def test_missing_evidence_and_caps_are_marked(tmp_path: Path) -> None:
    source = EvidenceSource(ledger=Ledger(), workdir=tmp_path, request="x" * (ITEM_CAP + 50))
    packet = build_packet(
        "c", "outcome", "q", ["request", "diff", "reproducing_test_source"], source
    )
    assert packet.missing == ["diff", "reproducing_test_source"]
    [item] = packet.items
    assert item.truncated and item.text.endswith("[truncated: 50 more characters]")


def test_file_selector_stays_inside_the_workdir(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello")
    source = EvidenceSource(ledger=Ledger(), workdir=tmp_path)
    packet = build_packet("c", "outcome", "q", ["file:a.txt", "file:../etc/passwd"], source)
    assert [i.text for i in packet.items] == ["hello"]
    assert packet.missing == ["file:../etc/passwd"]
