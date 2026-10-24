from __future__ import annotations

import pytest

from adr.core.capability import downgrade, effective_level
from adr.core.verdict import Verdict


@pytest.mark.parametrize(
    ("harness", "user", "expected"),
    [
        ("gate", "advise", "advise"),
        ("advise", "gate", "advise"),
        ("ask_human", "gate", "gate"),
        ("observe", "ask_human", "observe"),
        ("gate", "gate", "gate"),
    ],
)
def test_effective_level_is_the_lower(harness: str, user: str, expected: str) -> None:
    assert effective_level(harness, user) == expected  # type: ignore[arg-type]


# (level, decision) -> delivered decision
MATRIX = {
    "observe": {"allow": "allow", "advise": "allow", "block": "allow", "ask_human": "allow"},
    "advise": {"allow": "allow", "advise": "advise", "block": "advise", "ask_human": "advise"},
    "gate": {"allow": "allow", "advise": "advise", "block": "block", "ask_human": "block"},
    "ask_human": {"allow": "allow", "advise": "advise", "block": "block", "ask_human": "ask_human"},
}


@pytest.mark.parametrize(
    ("level", "decision"), [(lvl, d) for lvl, row in MATRIX.items() for d in row]
)
def test_downgrade_matrix(level: str, decision: str) -> None:
    v = Verdict(decision=decision, feedback="fb", record_id="r")  # type: ignore[arg-type]
    out = downgrade(v, level)  # type: ignore[arg-type]
    expected = MATRIX[level][decision]
    assert out.decision == expected
    assert out.downgraded_from == (None if expected == decision else decision)


def test_observe_records_would_have_blocked_with_its_feedback() -> None:
    out = downgrade(Verdict(decision="block", feedback="fb", record_id="r"), "observe")
    assert out.decision == "allow"
    assert out.downgraded_from == "block"
    assert out.feedback == "fb"  # kept for the record; allow delivers nothing


def test_advise_keeps_feedback() -> None:
    out = downgrade(Verdict(decision="block", feedback="fb", record_id="r"), "advise")
    assert (out.decision, out.feedback) == ("advise", "fb")


def test_downgrade_twice_keeps_original() -> None:
    once = downgrade(Verdict(decision="ask_human", feedback="fb", record_id="r"), "gate")
    twice = downgrade(once, "advise")
    assert twice.downgraded_from == "ask_human"
