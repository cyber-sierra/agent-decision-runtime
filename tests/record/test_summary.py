from __future__ import annotations

import json
from pathlib import Path

import pytest

from adr.cli import main
from adr.core import paths
from adr.core.claims import Claim, EvidenceRef
from adr.core.events import DecisionEvent
from adr.core.session import RunState
from adr.core.verdict import Verdict
from adr.intervene.compose import ask_the_user
from adr.record.report import (
    render_report,
    render_summary,
    summary_items,
    write_report,
)
from adr.record.store import RecordStore


@pytest.fixture
def store(tmp_path: Path) -> RecordStore:
    s = RecordStore(tmp_path / "r.sqlite")
    s.ensure_run(
        RunState(run_id="r", harness="claude_code", adapter_version="1", capability="gate")
    )
    return s


def _claim(cid: str, status: str, risk: str = "medium", **kw: object) -> Claim:
    return Claim(
        id=cid,
        run_id="r",
        text=f"claim {cid}",
        kind="outcome",
        source="request",
        required=True,
        risk=risk,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        template_key=f"t/{cid}",
        **kw,  # type: ignore[arg-type]
    )


def _cap(store: RecordStore, claim_id: str, hit: str, gap: str = "No test ran.") -> None:
    verdict = {"claim_ids": [claim_id]}
    store._conn.execute(
        "INSERT INTO verdicts (record_id, event_id, run_id, decision, downgraded_from, feedback,"
        " guardrail_hits_json, verdict_json, recorded_at) VALUES (?, 'e', 'r', 'advise', 'block',"
        " ?, ?, ?, 'now')",
        (f"v-{claim_id}", f"Claim: x\nGap: {gap}\nDo: y", json.dumps([hit]), json.dumps(verdict)),
    )


def _fixture_run(store: RecordStore) -> None:
    for c in (
        _claim("ok", "supported", "high"),
        _claim("low", "uncertain", "low"),
        _claim("capped", "uncertain", "medium"),
        _claim("refuted", "refuted", "low"),
        _claim("high", "uncertain", "high"),
    ):
        store.record_claim(c)
    _cap(store, "capped", "max_consecutive_blocks_per_claim")


def test_summary_ranks_unsupported_claims_and_leaves_out_supported_ones(store: RecordStore) -> None:
    _fixture_run(store)
    items = summary_items(store, "r")
    assert [(i["n"], i["claim"]["id"], i["severity"]) for i in items] == [
        (1, "refuted", "blocker"),  # only evidence against a claim is a Blocker
        (2, "capped", "major"),
        (3, "high", "major"),  # unverified, high risk: Major, not Blocker
        (4, "low", "nit"),
    ]
    text = render_summary(store, "r")
    assert "claim ok" not in text
    assert text.index("🔴 Blocker") < text.index("🟡 Major") < text.index("🟢 Nit")
    assert "1. claim refuted (refuted)" in text


def test_a_capped_claim_is_listed_as_an_accepted_trade_off_with_its_last_gap(
    store: RecordStore,
) -> None:
    _fixture_run(store)
    text = render_summary(store, "r")
    assert (
        "- 2. claim capped (blocking ended by `max_consecutive_blocks_per_claim`)."
        " Last gap shown: No test ran." in text
    )
    # Only capped or accepted claims are trade-offs: a claim nobody blocked is not.
    assert "claim low (" not in text.split("Accepted trade-offs")[1]


def test_a_capped_leaf_caps_the_claim_it_belongs_to(store: RecordStore) -> None:
    store.record_claim(_claim("whole", "uncertain"))
    store.record_claim(_claim("leaf", "uncertain", parents=["whole"]))
    _cap(store, "leaf", "max_blocks_per_run")
    assert [i["guardrail"] for i in summary_items(store, "r") if i["claim"]["id"] == "whole"] == [
        "max_blocks_per_run"
    ]


def test_every_claim_supported(store: RecordStore) -> None:
    store.record_claim(_claim("a", "supported"))
    assert "Every required claim is supported." in render_summary(store, "r")


def test_reports_are_written_and_only_the_newest_kept(store: RecordStore, tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    for n in range(4):
        store.ensure_run(
            RunState(run_id=f"run{n}", harness="h", adapter_version="1", capability="gate")
        )
        path = write_report(store, f"run{n}", reports, keep=3)
        import os

        os.utime(path, (1000 + n, 1000 + n))  # run0 is the oldest
    assert path.read_text() == render_report(store, "run3")
    assert sorted(f.name for f in reports.glob("*.md")) == ["run1.md", "run2.md", "run3.md"]


def test_accept_records_the_claim_and_the_report_says_so(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = RecordStore(paths.db_path(project))
    store.ensure_run(RunState(run_id="r", harness="h", adapter_version="1", capability="gate"))
    _fixture_run(store)
    store.close()
    base = ["--project", str(project)]

    assert main(["accept", "9", "--run", "r", *base]) == 1
    assert "no item '9'" in capsys.readouterr().out
    assert main(["accept", "2", "--run", "r", *base]) == 0
    assert "Accepted as a trade-off: claim capped" in capsys.readouterr().out

    report = (project / ".adr" / "reports" / "r.md").read_text()
    assert "- 2. claim capped (accepted by you)" in report
    assert main(["report", "r", "--summary", *base]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Full report: .adr/reports/r.md") and "## Summary" in out
    assert "## Run" not in out  # the summary only, not the whole report


def test_ask_the_user_gives_one_question_with_fixed_options() -> None:
    text = ask_the_user("Claim: x\nGap: y\nDo: z", _claim("c", "uncertain"), 2)
    assert text.startswith("Claim: x\nGap: y\nDo: z\n")
    assert text.count("Ask the user exactly one question") == 1
    options = [ln for ln in text.splitlines() if ln[:2] in ("1.", "2.", "3.")]
    assert [ln[:2] for ln in options] == ["1.", "2.", "3."]
    assert options[0].startswith("1. Proceed") and "/adr:accept 2" in options[0]
    assert "<n>" in ask_the_user("f", _claim("c", "uncertain"), None)


def _graph(store: RecordStore) -> str:
    return render_report(store, "r").split("## Audit graph")[1].split("## Run")[0]


def test_graph_links_claims_to_verdicts_and_marks_what_was_accepted(store: RecordStore) -> None:
    _fixture_run(store)
    store.record_acceptance("r", "capped")
    graph = _graph(store)
    assert 'c1["claim ok<br/>supported"]:::supported' in graph
    assert 'c3["claim capped<br/>uncertain, accepted by you"]:::unsettled' in graph
    assert 'c4["claim refuted<br/>refuted"]:::refuted' in graph
    assert "Verdict 1: advise (would have been block)" in graph and "c3 -.-> v1" in graph
    assert 'Gap: No test ran."/]:::unsettled' in graph


def test_graph_text_cannot_break_out_of_its_label(store: RecordStore) -> None:
    hostile = 'x"] --> evil["<img src=x onerror=alert(1)>\n```\n# Heading'
    store.record_claim(_claim("c", "open").model_copy(update={"text": hostile}))
    graph = _graph(store)
    [line] = [ln for ln in graph.splitlines() if ln.startswith("  c1[")]
    assert line.count('"') == 2 and "<img" not in line and "`" not in line
    assert graph.count("```") == 2 and "\n# Heading" not in graph


def test_a_large_graph_is_cut_and_says_so(store: RecordStore) -> None:
    store.record_claim(_claim("optional", "open").model_copy(update={"required": False}))
    for i in range(45):
        store.record_claim(_claim(f"q{i}", "uncertain"))
    for i in range(20):
        _cap(store, f"q{i}", "max_blocks_per_run")
    graph = _graph(store)
    assert graph.count("]:::") == 40 + 15 and "claim optional" not in graph
    assert "Not drawn: 6 more claims and 5 earlier verdicts." in graph


def test_a_large_graph_keeps_the_claims_its_verdicts_name(store: RecordStore) -> None:
    for i in range(45):
        store.record_claim(_claim(f"q{i}", "uncertain"))
    _cap(store, "q44", "max_blocks_per_run")
    graph = _graph(store)
    assert "claim q44" in graph and "c40 -.-> v1" in graph


def _event(
    event_id: str, checkpoint: str, tool: str | None = None, command: str = ""
) -> DecisionEvent:
    return DecisionEvent.model_validate(
        {
            "event_id": event_id,
            "run_id": "r",
            "harness": "h",
            "adapter_version": "1",
            "checkpoint": checkpoint,
            "capability": "gate",
            "deadline_ms": 1000,
            "action": {"tool": tool, "args": {"command": command}} if tool else None,
        }
    )


def test_a_stop_is_not_linked_to_claims_made_after_it(store: RecordStore) -> None:
    store.record_claim(_claim("before", "supported"))
    store.record_event(_event("stop", "pre_completion"))
    store.record_verdict(_event("stop", "pre_completion"), Verdict(decision="allow", record_id="v"))
    store.record_claim(_claim("after", "open"))
    graph = _graph(store)
    assert "c1 -.-> v1" in graph and "claim after" in graph and "c2 -.-> v1" not in graph


def test_evidence_seen_twice_names_its_first_call(store: RecordStore) -> None:
    ref = EvidenceRef(artifact_hash="a" * 64, kind="command_output", stance="supports")
    store.record_claim(_claim("c", "supported", evidence=[ref]))
    for event_id, tool in (("e1", "Bash"), ("e2", "Read")):
        store.record_event(_event(event_id, "post_action", tool))
        store.record_evidence("a" * 64, "r", "command_output", event_id)
    assert "post_action Bash (+1 with the same output)" in _graph(store)


def test_a_block_about_no_claim_is_still_drawn(store: RecordStore) -> None:
    store.record_claim(_claim("c", "supported"))
    event = _event("e", "pre_action", "Bash", "uv tool uninstall runtime-verdict")
    store.record_event(event)
    store.record_verdict(event, Verdict(decision="block", feedback="off limits", record_id="v"))
    graph = _graph(store)
    assert "request -.-> v1" in graph
    label = "Verdict 1: block<br/>pre_action Bash<br/>uv tool uninstall runtime-verdict"
    assert f'v1[/"{label}"/]:::refuted' in graph


def test_a_run_without_claims_is_not_called_supported(store: RecordStore) -> None:
    assert "No required claims were made." in render_summary(store, "r")
