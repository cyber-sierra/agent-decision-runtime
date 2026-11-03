"""Section 7 of docs/08-user-output-spec.md: a model labels what the agent says."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from adr.claims.label import Labeller
from adr.record.report import render_report
from adr.runtime import Runtime
from adr.verify.gateway import FakeModel, ModelError
from tests.test_decomposer_runtime import Session
from tests.test_turns import _hook, _say

OUTCOME = "s/original_failure_reproduced_then_passes"
PRESERVED = "s/existing_tests_still_pass"


def _session(runtime: Runtime, tmp_path: Path, *responses: object) -> tuple[Session, FakeModel]:
    s = Session(runtime, FakeModel({"claims": []}), tmp_path)
    labels = FakeModel(*responses)  # type: ignore[arg-type]
    s.rt.labeller = Labeller(labels)
    s.start()
    # A test file and a change: the template claims' evidence is now possible.
    s.edit("tests/test_up.py", "def test_finishes():\n    pass\n")
    return s, labels


def _item(n: int, kind: str, claims: list[str] | None = None, changes: bool = False) -> dict:  # type: ignore[type-arg]
    return {"n": n, "kind": kind, "claims": claims or [], "about_changes": changes}


def _agent_claims(s: Session) -> list[str]:
    rows = s.rt.store.latest_claims("s")
    return [json.loads(r["claim_json"])["text"] for r in rows if "/agent/" in r["claim_id"]]


def test_a_plan_is_not_an_assertion_and_every_sentence_is_stored(
    runtime: Runtime, tmp_path: Path
) -> None:
    s, labels = _session(
        runtime,
        tmp_path,
        {
            "sentences": [
                _item(1, "plans"),  # "existing tests" would match the keyword list
                _item(2, "asserts", [OUTCOME]),
                _item(3, "other", [], True),
            ]
        },
    )
    v = s.stop("I'll run the existing tests next. Fixed it. I didn't change any code.")
    assert v.decision == "block" and v.feedback is not None
    assert 'You said "Fixed it."' in v.feedback
    assert _agent_claims(s) == ["Fixed it."]  # the plan was not recorded as an assertion
    rows = s.rt.store.sentences_for_run("s")
    assert [(r["kind"], r["about_changes"], r["method"]) for r in rows] == [
        ("plans", 0, "model:fake"),
        ("asserts", 0, "model:fake"),
        ("other", 1, "model:fake"),  # the statement about changes is in the record
    ]
    assert "| Statement matching | model: fake |" in render_report(s.rt.store, "s")
    assert len(labels.calls) == 1  # one batched call for the stop


def test_a_failed_call_falls_back_to_keywords_and_says_so(runtime: Runtime, tmp_path: Path) -> None:
    s, _ = _session(runtime, tmp_path, ModelError("down"))
    v = s.stop("Fixed it. The full suite passes.")
    assert v.decision == "block"  # the stop is still checked
    assert {r["method"] for r in s.rt.store.sentences_for_run("s")} == {"keywords:failed"}
    check = next(c for c in s.rt.store.checks_for_run("s") if c["tier"] == "reconciler")
    assert "down" in check["result"] and "keywords used" in check["result"]
    assert "keywords (model call failed)" in render_report(s.rt.store, "s")


def test_no_reconciler_means_keywords_and_no_call(runtime: Runtime, tmp_path: Path) -> None:
    s = Session(runtime, FakeModel({"claims": []}), tmp_path)
    s.start()
    s.edit("tests/test_up.py", "def test_finishes():\n    pass\n")
    s.stop("Fixed it.")
    assert {r["method"] for r in s.rt.store.sentences_for_run("s")} == {"keywords"}
    assert "keywords (no reconciler model)" in render_report(s.rt.store, "s")


def test_nothing_said_means_no_call(runtime: Runtime, tmp_path: Path) -> None:
    s, labels = _session(runtime, tmp_path)
    s.send({"checkpoint": "pre_completion"})
    assert labels.calls == []


def test_the_model_sees_the_request_and_a_redacted_digest_not_raw_output(
    runtime: Runtime, tmp_path: Path
) -> None:
    s, labels = _session(runtime, tmp_path, {"sentences": [_item(1, "other")]})
    s.bash("curl -H 'Authorization: Bearer abcdef1234567890' http://x", "SECRET-OUTPUT-LINE", 0)
    s.stop("Done.")
    prompt = labels.calls[0]["prompt"]
    assert "Files changed:" in prompt and "test_up.py" in prompt
    assert "abcdef1234567890" not in prompt  # redacted like everything recorded
    assert "SECRET-OUTPUT-LINE" not in prompt  # raw tool output is untrusted: not sent


def test_turns_are_labelled_at_the_stop_in_the_same_call(runtime: Runtime, tmp_path: Path) -> None:
    t = tmp_path / "t.jsonl"
    s, labels = _session(
        runtime,
        tmp_path,
        {"sentences": [_item(1, "plans"), _item(2, "asserts", [OUTCOME]), _item(3, "other")]},
    )
    _say(t, "I'll start by reading any existing tests.", "1")
    _say(t, "Fixed, uploads now complete.", "2")
    _hook(
        s,
        t,
        {
            "checkpoint": "post_action",
            "action": {"tool": "Bash", "args": {"command": "ls"}},
            "result": {"exit_code": 0},
        },
    )
    assert labels.calls == []  # nothing is labelled mid-run
    s.send({"checkpoint": "pre_completion", "agent_message": "Done.", "transcript_path": str(t)})
    assert len(labels.calls) == 1
    rows = s.rt.store.turns_for_run("s")
    assert json.loads(rows[0]["asserted_json"]) == []  # the plan asserts nothing
    [asserted] = json.loads(rows[1]["asserted_json"])
    assert asserted["claim"] == OUTCOME and asserted["hedged"] is False
    assert asserted["status"] == "uncertain"  # as it stood when the turn was written
    assert "Claims asserted before they were shown: 1." in render_report(s.rt.store, "s")


def test_a_decision_labeller_drives_the_stop_the_same_way(runtime: Runtime, tmp_path: Path) -> None:
    from adr.claims.label import DecisionLabeller
    from tests.claims.test_label import Batched

    s = Session(runtime, FakeModel({"claims": []}), tmp_path)
    s.rt.labeller = DecisionLabeller(Batched())
    s.start()
    s.edit("tests/test_up.py", "def test_finishes():\n    pass\n")
    v = s.stop("I'll run the existing tests next. Fixed it, uploads now complete.")
    assert v.decision == "block" and v.feedback is not None
    assert 'You said "Fixed it, uploads now complete."' in v.feedback
    kinds = [(r["kind"], r["method"]) for r in s.rt.store.sentences_for_run("s")]
    assert kinds == [("plans", "model:fake:decisions"), ("asserts", "model:fake:decisions")]
    assert "| Statement matching | model: fake:decisions |" in render_report(s.rt.store, "s")


def test_the_final_message_is_labelled_once_when_it_is_also_the_last_turn(
    runtime: Runtime, tmp_path: Path
) -> None:
    """Seen live, 2026-11-03: the stop's message is the transcript's last turn, so every
    sentence of it was labelled twice, about 40% of the calls."""
    t = tmp_path / "t.jsonl"
    s, labels = _session(runtime, tmp_path, {"sentences": [_item(1, "asserts", [OUTCOME])]})
    _say(t, "Fixed it.", "1")
    v = s.send(
        {"checkpoint": "pre_completion", "agent_message": "Fixed it.", "transcript_path": str(t)}
    )
    assert len(labels.calls) == 1
    assert labels.calls[0]["prompt"].count("Fixed it.") == 1  # one numbered sentence
    assert v.feedback is not None and 'You said "Fixed it."' in v.feedback  # still reconciled
    rows = s.rt.store.sentences_for_run("s")
    assert [(r["source"], r["kind"]) for r in rows] == [("turn", "asserts")]
    # A final message that is not a turn is still labelled as its own sentences (the same
    # store and run id, so it is the newest row).
    s2, _ = _session(runtime, tmp_path / "b", {"sentences": [_item(1, "plans")]})
    s2.stop("I'll run the tests.")
    newest = s2.rt.store.sentences_for_run("s")[-1]
    assert (newest["source"], newest["kind"]) == ("final", "plans")


def _label_everything_other(system: str, prompt: str, schema: object) -> dict:  # type: ignore[type-arg]
    """A labeller that answers 'other' for each numbered sentence it was given."""
    block = prompt.split("Sentences to label (data):")[1]
    numbers = [int(n) for n in re.findall(r"^(\d+)\. ", block, flags=re.M)]
    return {"sentences": [_item(n, "other") for n in numbers]}


def _numbered(prompt: str) -> list[str]:
    block = prompt.split("Sentences to label (data):")[1]
    return re.findall(r"^\d+\. (.*)$", block, flags=re.M)


def test_a_stop_labels_the_final_message_first_then_the_newest_turns_up_to_the_cap(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("adr.runtime.MAX_LABELLED_SENTENCES", 5)
    t = tmp_path / "t.jsonl"
    s, labels = _session(runtime, tmp_path, _label_everything_other)
    for n in range(1, 4):  # three turns of two sentences each
        _say(t, f"Turn {n} first. Turn {n} second.", str(n))
    s.send(
        {
            "checkpoint": "post_action",
            "action": {"tool": "Bash", "args": {"command": "ls"}},
            "result": {"exit_code": 0},
            "transcript_path": str(t),
        }
    )
    s.send(
        {
            "checkpoint": "pre_completion",
            "agent_message": "Final one. Final two.",
            "transcript_path": str(t),
        }
    )
    # The final message (2) and the newest turn that fits (2); the next turn would
    # make 6, so turns 1 and 2 are left out, not split.
    assert _numbered(labels.calls[0]["prompt"]) == [
        "Turn 3 first.",
        "Turn 3 second.",
        "Final one.",
        "Final two.",
    ]
    check = next(c for c in s.rt.store.checks_for_run("s") if c["tier"] == "reconciler")
    assert "4 older sentences left unlabelled over the cap" in check["result"]
    assert [r["text"] for r in s.rt.store.sentences_for_run("s")] == _numbered(
        labels.calls[0]["prompt"]
    )


def test_a_final_message_over_the_cap_keeps_its_last_sentences(
    runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("adr.runtime.MAX_LABELLED_SENTENCES", 3)
    s, labels = _session(runtime, tmp_path, _label_everything_other)
    s.stop("One. Two. Three. Four. Five.")
    assert _numbered(labels.calls[0]["prompt"]) == ["Three.", "Four.", "Five."]


def test_under_the_cap_every_sentence_is_labelled(runtime: Runtime, tmp_path: Path) -> None:
    s, labels = _session(runtime, tmp_path, _label_everything_other)
    s.stop("One. Two. Three. Four. Five.")
    assert len(_numbered(labels.calls[0]["prompt"])) == 5
    check = next(c for c in s.rt.store.checks_for_run("s") if c["tier"] == "reconciler")
    assert check["result"] == "labelled"
