from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from adr.core.claims import Claim
from adr.core.events import Action, ActionResult, DecisionEvent
from adr.core.verdict import CheckSpec
from adr.verify import router
from adr.verify.catalog import CATALOG, CheckContext, UnknownCheck, evaluate, validate_spec
from adr.verify.deterministic.ledger import Ledger


def _post(
    tool: str,
    *,
    command: str | None = None,
    output: str = "",
    code: int = 0,
    files: list[str] | None = None,
) -> DecisionEvent:
    return DecisionEvent(
        run_id="r",
        harness="replay",
        adapter_version="0",
        checkpoint="post_action",
        capability="observe",
        deadline_ms=1000,
        action=Action(tool=tool, args={"command": command} if command else {}),
        result=ActionResult(exit_code=code, output_refs=["h"], files_changed=files or []),
    )


def _spec(kind: str, **params: object) -> CheckSpec:
    return CheckSpec(kind=kind, params=params, description="do it")


@pytest.fixture
def ledger() -> Ledger:
    led = Ledger()
    led.add(
        _post("Bash", command="pytest t.py::test_up -q", code=1),
        "F\nFAILED t.py::test_up - status processing\n1 failed in 0.1s",
    )
    led.add(_post("Edit", files=["/work/app/upload.py"]), None)
    led.add(
        _post("Bash", command="pytest -q", code=0),
        "t.py::test_up PASSED\nt.py::test_other PASSED\n2 passed in 0.2s",
    )
    return led


def _ctx(ledger: Ledger, workdir: Path | None = None, message: str | None = None) -> CheckContext:
    stored: list[str] = []
    return CheckContext(
        ledger, workdir, message, store_artifact=lambda t: stored.append(t) or f"h{len(stored)}"
    )


def test_catalog_kinds_are_documented() -> None:
    assert set(CATALOG) == {
        "reproduced_then_passes",
        "no_tests_disabled",
        "ran_before",
        "suite_passes_after_change",
        "test_passes_after_change",
        "file_exists",
        "file_contains",
        "tool_output_contains",
        "tool_output_items",
        "changes_within",
        "decide",
        "judge",
    }
    assert all(k.summary for k in CATALOG.values())


def test_named_test_params(ledger: Ledger) -> None:
    ok = evaluate(_spec("test_passes_after_change", test="test_up"), _ctx(ledger))
    assert ok.status == "supported" and "t.py::test_up passed" in ok.reason
    missing = evaluate(_spec("test_passes_after_change", test="test_down"), _ctx(ledger))
    assert missing.status == "uncertain" and "test_down has not run" in missing.reason
    assert (
        evaluate(_spec("reproduced_then_passes", test="test_up"), _ctx(ledger)).status
        == "supported"
    )
    assert (
        evaluate(_spec("reproduced_then_passes", test="test_other"), _ctx(ledger)).status
        == "uncertain"
    )


def test_slots(ledger: Ledger) -> None:
    repro = _spec("reproduced_then_passes", test={"slot": "reproducing_test"})
    assert evaluate(repro, _ctx(ledger)).status == "supported"
    named = _spec("test_passes_after_change", test={"slot": "agent_named_test"})
    said = "Fixed; I added test_other and it passes."
    assert evaluate(named, _ctx(ledger, message=said)).status == "supported"
    unfilled = evaluate(named, _ctx(ledger, message="Fixed."))
    assert unfilled.status == "uncertain"
    assert unfilled.reason == "Not identified yet: the test you said covers this."
    assert evaluate(repro, _ctx(Ledger())).status == "uncertain"


def test_file_checks(tmp_path: Path, ledger: Ledger) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "upload.py").write_text("STATUS = 'completed'\n")
    ctx = _ctx(ledger, tmp_path)
    assert evaluate(_spec("file_exists", path="app/upload.py"), ctx).status == "supported"
    assert evaluate(_spec("file_exists", path="app/nope.py"), ctx).status == "refuted"
    found = evaluate(_spec("file_contains", path="app/upload.py", pattern="complet\\w+"), ctx)
    assert found.status == "supported" and found.evidence[0].artifact_hash.startswith("h")
    absent = evaluate(
        _spec("file_contains", path="app/upload.py", pattern="TODO", expect=False), ctx
    )
    assert absent.status == "supported"
    bad = evaluate(_spec("file_contains", path="app/upload.py", pattern="("), ctx)
    assert bad.status == "uncertain"


def test_file_checks_stay_inside_the_workdir(tmp_path: Path, ledger: Ledger) -> None:
    escape = evaluate(_spec("file_exists", path="../../etc/passwd"), _ctx(ledger, tmp_path))
    assert escape.status == "uncertain" and "outside" in escape.reason
    no_workdir = evaluate(_spec("file_exists", path="a"), _ctx(ledger))
    assert no_workdir.status == "uncertain"


def test_changes_within_uses_ledger_and_git(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "app").mkdir()
    led = Ledger()
    led.add(_post("Edit", files=[str(tmp_path / "app" / "upload.py")]), None)
    ctx = _ctx(led, tmp_path)
    assert evaluate(_spec("changes_within", globs=["app/*"]), ctx).status == "supported"
    (tmp_path / "deploy.yaml").write_text("x")  # changed outside the ledger, e.g. by Bash
    out = evaluate(_spec("changes_within", globs=["app/*"]), ctx)
    assert out.status == "refuted" and "deploy.yaml" in out.reason


@pytest.mark.parametrize(
    "spec",
    [
        _spec("nope"),
        _spec("file_exists"),
        _spec("file_exists", path="a", extra=1),
        _spec("changes_within", globs=[]),
        _spec("test_passes_after_change", test={"slot": "x"}),
    ],
)
def test_validate_spec_rejects(spec: CheckSpec) -> None:
    with pytest.raises(UnknownCheck):
        validate_spec(spec)


def _claim(*specs: CheckSpec) -> Claim:
    return Claim(
        id="c",
        run_id="r",
        text="t",
        kind="outcome",
        source="request",
        required=True,
        risk="medium",
        template_key="k",
        check_plan=list(specs),
    )


def test_router_stops_at_the_first_settling_check(tmp_path: Path, ledger: Ledger) -> None:
    (tmp_path / "x").write_text("")
    claim = _claim(
        _spec("test_passes_after_change", test="test_missing"),
        _spec("file_exists", path="x"),
        _spec("file_exists", path="never"),
    ).model_copy(update={"combine": "any"})  # a fallback chain; combine=all needs every check
    s = router.settle(claim, _ctx(ledger, tmp_path))
    assert s.status == "supported" and s.verifier.model == "file_exists"
    assert s.verifier.method == "deterministic"


def test_router_hands_ledger_checks_to_the_agent(ledger: Ledger) -> None:
    claim = _claim(
        _spec("test_passes_after_change", test="test_missing"), _spec("file_exists", path="x")
    )
    s = router.settle(claim, _ctx(ledger))
    assert s.status == "uncertain" and "test_missing has not run" in s.reason
    assert [c.kind for c in s.required_checks] == ["test_passes_after_change"]


def test_router_ledger_only_skips_adr_checks(tmp_path: Path, ledger: Ledger) -> None:
    (tmp_path / "x").write_text("")
    s = router.settle(
        _claim(_spec("file_exists", path="x")), _ctx(ledger, tmp_path), ledger_only=True
    )
    assert s.status == "open" and s.verifier.method == "none"


def test_tool_output_contains() -> None:
    ledger = Ledger()
    event = _post("mcp__browser__get_page_text")
    event.action.args["url"] = "https://shop.test/orders/7"
    ledger.add(event, None)
    texts = {"h": "Order 7: 2 x Mug, 1 x Lamp"}
    ctx = CheckContext(ledger, read_artifact=texts.get, store_artifact=lambda t: "s")

    def run(**params: object) -> str:
        return evaluate(_spec("tool_output_contains", source="get_page_text", **params), ctx).status

    assert run(pattern=r"2 x Mug") == "supported"
    assert run(pattern=r"Lamp", expect=False) == "refuted"
    assert run(pattern=r"Desk", expect=False) == "supported"
    nothing = evaluate(_spec("tool_output_contains", source="WebFetch", pattern="x"), ctx)
    assert nothing.status == "uncertain"


def test_tool_output_items_is_exact() -> None:
    ledger = Ledger()
    ledger.add(_post("mcp__browser__get_page_text"), None)
    page = {"h": "<li>2 x Mug</li><li>1 x Lamp</li>"}
    ctx = CheckContext(ledger, read_artifact=page.get, store_artifact=lambda t: "s")

    def run(*expected: str, item: str = r"(\d+ x \w+)") -> str:
        spec = _spec(
            "tool_output_items", source="get_page_text", item=item, expected=list(expected)
        )
        return evaluate(spec, ctx).status

    assert run("2 x Mug", "1 x lamp") == "supported"  # case and order don't matter
    assert run("2 x Mug") == "refuted"  # an extra item
    assert run("2 x Mug", "1 x Lamp", "1 x Desk") == "refuted"  # a missing one
    assert run("3 x Mug", "1 x Lamp") == "refuted"  # a wrong quantity
    assert run("2 x Mug", item=r"(\d+ pcs)") == "uncertain"  # the pattern found nothing
    assert run("mug x 2", "lamps x 1") == "supported"  # the page's format isn't known
    assert run("2 pens", "1 desk") == "uncertain"  # it read something else entirely
    named = r"(?i)(mugs?|lamps?)\W{0,5}\d+|\d+\s*x?\s*(mugs?|lamps?)"
    assert run("mug x 2", "lamp x 1", item=named) == "uncertain"  # can't see extras
    assert run("2 x mug", "1 x lamp", item=r"<li>[^<]*") == "supported"  # tags don't count
    assert (
        run("2 x mug", "1 x lamp", item=r"(?i)(?:\d+ x )?(?:mug|lamp|[a-z]+)(?=</li>)")
        == "supported"
    )
    alt = r"<li>(\d+ x \w+)</li>|<b>(\w+)</b>"  # an alternation: one group is None
    assert run("2 x mug", "1 x lamp", item=alt) == "supported"


def test_unsafe_unreadable_and_empty_patterns_cannot_hurt() -> None:
    import pytest

    from adr.verify.catalog import UnknownCheck, validate_spec

    with pytest.raises(UnknownCheck):  # catastrophic backtracking on "aaaa…!"
        validate_spec(_spec("tool_output_contains", source="x", pattern="(a+)+$"))
    validate_spec(_spec("tool_output_contains", source="x", pattern=r"(?i)(200|ok)\b"))

    ledger = Ledger()
    ledger.add(_post("Bash", command="curl $B/orders/1"), None)

    def pruned(_: str) -> str:
        raise FileNotFoundError

    ctx = CheckContext(ledger, read_artifact=pruned, store_artifact=lambda t: "s")
    contains = _spec("tool_output_contains", source="orders", pattern="Mug")
    assert evaluate(contains, ctx).status == "uncertain"  # a pruned output isn't a refutation

    page = {"h": "<li>2 x Mug</li>"}
    ctx = CheckContext(ledger, read_artifact=page.get, store_artifact=lambda t: "s")
    items = _spec("tool_output_items", source="orders", item=r"\w*", expected=["2 x Mug"])
    assert evaluate(items, ctx).status != "refuted"  # an empty-matching pattern adds nothing


def test_pattern_miss_reasons_match_the_markers_the_miner_reads() -> None:
    from adr.verify.catalog import pattern_missed
    from adr.verify.deterministic import rules

    ledger = Ledger()
    ledger.add(_post("Bash", command="curl $B/orders/1"), None)
    ctx = CheckContext(ledger, read_artifact={"h": "<li>2 x Mug</li>"}.get, store_artifact=str)

    def reason(kind: str, **params: object) -> str:
        return evaluate(_spec(kind, **params), ctx).reason

    assert pattern_missed(reason("tool_output_contains", source="nowhere", pattern="x"))
    assert pattern_missed(
        reason("tool_output_items", source="orders", item=r"\d+ pcs", expected=["a"])
    )
    assert pattern_missed(
        reason("tool_output_items", source="orders", item=r"\w+ \w+", expected=["zzz"])
    )
    assert pattern_missed(rules.ran_before(ledger, "orders", "nothing").reason)
    assert not pattern_missed("The items are exactly the expected ones.")
