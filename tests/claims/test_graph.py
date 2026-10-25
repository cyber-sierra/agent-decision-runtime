from __future__ import annotations

import itertools
import random

import pytest

from adr.claims.graph import ClaimGraph, combine_status
from adr.core.claims import Claim, ClaimStatus, VerifierInfo

T0 = VerifierInfo(method="ledger")
STATUSES: list[ClaimStatus] = ["open", "supported", "refuted", "uncertain", "waived"]


def _claim(
    cid: str, parents: list[str] | None = None, combine: str = "all", required: bool = True
) -> Claim:
    return Claim(
        id=cid,
        run_id="r",
        parents=parents or [],
        text=cid,
        kind="outcome",
        source="policy",
        required=required,
        risk="medium",
        combine=combine,  # type: ignore[arg-type]
        template_key="k",
    )


@pytest.mark.parametrize(
    ("combine", "children", "expected"),
    [
        ("all", ["supported", "supported"], "supported"),
        ("all", ["supported", "waived"], "supported"),
        ("all", ["supported", "refuted"], "refuted"),
        ("all", ["uncertain", "refuted"], "refuted"),
        ("all", ["supported", "uncertain"], "uncertain"),
        ("all", ["supported", "open"], "open"),
        ("any", ["refuted", "supported"], "supported"),
        ("any", ["refuted", "refuted"], "refuted"),
        ("any", ["refuted", "uncertain"], "uncertain"),
        ("any", ["open", "refuted"], "open"),
        ("all", [], "open"),
    ],
)
def test_combine_status(combine: str, children: list[ClaimStatus], expected: str) -> None:
    assert combine_status(combine, children) == expected


def test_settle_propagates_and_reports_changes() -> None:
    g = ClaimGraph([_claim("root"), _claim("a", ["root"]), _claim("b", ["root"])])
    changed = g.settle("a", "supported", [], T0)
    assert [c.id for c in changed] == ["a"]  # root still waits on b
    changed = g.settle("b", "supported", [], T0)
    assert [c.id for c in changed] == ["b", "root"]
    assert g.get("root").status == "supported"
    changed = g.settle("b", "refuted", [], T0)
    assert g.get("root").status == "refuted" and [c.id for c in changed] == ["b", "root"]


def test_optional_children_do_not_decide_the_parent() -> None:
    g = ClaimGraph([_claim("root"), _claim("a", ["root"]), _claim("opt", ["root"], required=False)])
    g.settle("opt", "refuted", [], T0)
    g.settle("a", "supported", [], T0)
    assert g.get("root").status == "supported"


def test_waive_counts_as_satisfied_and_is_sticky() -> None:
    g = ClaimGraph([_claim("root"), _claim("a", ["root"]), _claim("b", ["root"])])
    g.settle("a", "supported", [], T0)
    g.waive("b", by="alice")
    assert g.get("root").status == "supported"
    assert g.get("b").resolved_by == VerifierInfo(method="waiver", model="alice")
    assert g.settle("b", "refuted", [], T0) == []  # a waiver is not overridden by a check
    assert g.get("b").status == "waived"


def test_structure_errors() -> None:
    g = ClaimGraph([_claim("root"), _claim("a", ["root"])])
    with pytest.raises(ValueError, match="children"):
        g.settle("root", "supported", [], T0)
    with pytest.raises(ValueError, match="duplicate"):
        g.add(_claim("a"))
    with pytest.raises(ValueError, match="unknown parents"):
        g.add(_claim("x", ["nope"]))


def test_random_graphs_stay_consistent() -> None:
    """Property: after any sequence of leaf settlements, every inner claim's status
    equals the combine of its required children."""
    rng = random.Random(7)
    for _ in range(200):
        claims = [_claim("n0", combine=rng.choice(["all", "any"]))]
        for i in range(1, rng.randint(2, 12)):
            parent = rng.choice(claims[:i])
            claims.append(
                _claim(
                    f"n{i}",
                    [parent.id],
                    combine=rng.choice(["all", "any"]),
                    required=rng.random() > 0.2,
                )
            )
        g = ClaimGraph(claims)
        leaves = [c.id for c in g.leaves()]
        for leaf in itertools.islice(itertools.cycle(leaves), rng.randint(1, 20)):
            g.settle(leaf, rng.choice(STATUSES[:4]), [], T0)
        for c in g:
            if g.children(c.id):
                kids = g.deciding_children(c.id)
                assert c.status == combine_status(c.combine, [k.status for k in kids]), c.id


def test_parent_with_only_optional_children_is_decided_by_them() -> None:
    """Regression: with no required children the parent stayed "open" forever, so a
    required parent could never be satisfied."""
    g = ClaimGraph([_claim("root"), _claim("opt", ["root"], required=False)])
    g.settle("opt", "refuted", [], T0)
    assert g.get("root").status == "refuted"
    g.settle("opt", "supported", [], T0)
    assert g.get("root").status == "supported"
