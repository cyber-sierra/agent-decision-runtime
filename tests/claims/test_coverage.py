from adr.claims.coverage import coverage_claims, covered_part_ids, uncovered
from adr.core.claims import Claim, RequestPart


def _claim(cid: str, covers: list[str]) -> Claim:
    return Claim(
        id=cid,
        run_id="r1",
        text=cid,
        kind="outcome",
        source="request",
        required=True,
        risk="medium",
        template_key="t",
        covers=covers,
    )


def test_covered_part_ids_unions_every_claims_covers() -> None:
    claims = [_claim("c1", ["p1", "p2"]), _claim("c2", ["p2"])]
    assert covered_part_ids(claims) == {"p1", "p2"}


def test_uncovered_returns_parts_no_claim_covers() -> None:
    parts = [
        RequestPart(id="p1", text="fix the upload bug"),
        RequestPart(id="p2", text="log failures"),
    ]
    assert [p.id for p in uncovered(parts, [_claim("c1", ["p1"])])] == ["p2"]


def test_all_parts_covered_gives_nothing() -> None:
    parts = [RequestPart(id="p1", text="a")]
    claims = [_claim("c1", ["p1"]), _claim("c2", ["p1"])]
    assert uncovered(parts, claims) == []
    assert coverage_claims("r1", "bugfix", parts, claims) == []


def test_a_claim_covering_nothing_leaves_its_part_uncovered() -> None:
    parts = [RequestPart(id="p1", text="a")]
    assert [p.id for p in uncovered(parts, [_claim("c1", [])])] == ["p1"]


def test_coverage_claims_synthesises_one_per_uncovered_part() -> None:
    parts = [
        RequestPart(id="p1", text="fix the upload bug"),
        RequestPart(id="p2", text="log the failures"),
    ]
    made = coverage_claims("r1", "bugfix", parts, [_claim("c1", ["p1"])])
    assert len(made) == 1
    m = made[0]
    assert m.id == "r1/uncovered/p2"
    assert m.covers == ["p2"]
    # Its own kind, so its calibration and threshold are its own.
    assert m.kind == "coverage" and m.source == "request" and m.required
    assert m.template_key == "bugfix/coverage/uncovered"
    assert "log the failures" in m.text
    assert [c.kind for c in m.check_plan] == ["decide"]
    assert m.check_plan[0].params["evidence"] == ["request", "agent_message", "diff"]


def test_each_coverage_claim_gets_its_own_evidence_list() -> None:
    parts = [RequestPart(id="p1", text="a"), RequestPart(id="p2", text="b")]
    first, second = coverage_claims("r1", "bugfix", parts, [])
    first.check_plan[0].params["evidence"].append("file:x")
    assert second.check_plan[0].params["evidence"] == ["request", "agent_message", "diff"]


def test_coverage_claims_can_be_made_advisory() -> None:
    parts = [RequestPart(id="p1", text="a")]
    made = coverage_claims("r1", "bugfix", parts, [], required=False)
    assert made and not made[0].required
