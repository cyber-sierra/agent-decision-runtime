from __future__ import annotations

import pytest

from adr.core.events import SideEffectClass
from adr.core.session import RunState
from adr.gate.risk import assess, budget_allows
from adr.gate.rules import Classification
from adr.policy.schema import GateRisk

RISK = GateRisk()


def _run(spent: float = 0.0, cap: float | None = None) -> RunState:
    return RunState(
        run_id="r",
        harness="claude_code",
        adapter_version="0",
        capability="gate",
        cost_cap_usd=cap,
        cost_spent_usd=spent,
    )


def _cls(c: SideEffectClass, reversible: bool = True) -> Classification:
    return Classification(c, reversible, "why", "subject")


@pytest.mark.parametrize(
    ("cls", "score", "check"),
    [
        (_cls("read_only"), 0.0, False),
        (_cls("local_write"), 0.3, False),
        (_cls("local_write", reversible=False), 0.5, False),
        (_cls("external"), 0.7, True),
        (_cls("external", reversible=False), 0.9, True),
    ],
)
def test_default_scores(cls: Classification, score: float, check: bool) -> None:
    a = assess(cls, _run(), RISK)
    assert (a.score, a.check) == (score, check)


def test_read_only_is_never_checked_whatever_the_weights() -> None:
    risk = GateRisk(class_weight={"read_only": 5.0}, check_threshold=0.0)
    a = assess(_cls("read_only"), _run(), risk)
    assert (a.check, a.reason) == (False, "read_only_never_checked")


def test_threshold_is_policy() -> None:
    assert assess(_cls("local_write"), _run(), GateRisk(check_threshold=0.3)).check


def test_spent_budget_keeps_only_pre_completion() -> None:
    run = _run(spent=1.0, cap=1.0)
    a = assess(_cls("external", reversible=False), run, RISK)
    assert (a.check, a.reason) == (False, "budget_exhausted")
    assert not budget_allows("post_action", run)
    assert budget_allows("pre_completion", run)
    assert budget_allows("post_action", _run(spent=5.0))  # no cap set
