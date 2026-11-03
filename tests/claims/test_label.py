from __future__ import annotations

import pytest

from adr.claims.decompose import required_claims
from adr.claims.label import Labelled, Labeller, label_schema
from adr.claims.reconcile import reconcile_labelled
from adr.policy.store import load_policy
from adr.verify.gateway import FakeModel, ModelError

POLICY = load_policy()
PHRASES = POLICY.policy.reconcile.uncertainty_phrases
CLAIMS = required_claims(POLICY, "bugfix", "r")
OUTCOME, PRESERVED = CLAIMS[0].id, CLAIMS[1].id


def _labels(*items: dict[str, object]) -> dict[str, object]:
    return {"sentences": list(items)}


def _item(n: int, kind: str, claims: list[str] | None = None, changes: bool = False) -> dict:  # type: ignore[type-arg]
    return {"n": n, "kind": kind, "claims": claims or [], "about_changes": changes}


def test_a_plan_that_names_existing_tests_matches_no_claim() -> None:
    model = FakeModel(
        _labels(
            _item(1, "plans", [PRESERVED]),  # a model that names a claim on a plan is ignored
            _item(2, "asserts", [PRESERVED]),
            _item(3, "other", [], True),
        )
    )
    out = Labeller(model).label(
        "Fix it",
        CLAIMS,
        ["I'll read the existing tests.", "The full suite passes.", "I changed nothing."],
        "",
    )
    assert out.error is None
    assert [(s.kind, s.claims, s.about_changes) for s in out.sentences] == [
        ("plans", [], False),
        ("asserts", [PRESERVED], False),
        ("other", [], True),
    ]


def test_claims_resolve_from_the_id_in_brackets_or_the_text() -> None:
    model = FakeModel(
        _labels(_item(1, "asserts", [f"[{OUTCOME}]"]), _item(2, "hedges", [CLAIMS[1].text.upper()]))
    )
    out = Labeller(model).label("Fix it", CLAIMS, ["Fixed.", "Not sure about the rest."], "")
    assert [s.claims for s in out.sentences] == [[OUTCOME], [PRESERVED]]


def test_a_skipped_sentence_or_invented_kind_matches_nothing() -> None:
    model = FakeModel(_labels(_item(1, "shouting", [OUTCOME])))
    out = Labeller(model).label("Fix it", CLAIMS, ["Fixed.", "Done."], "")
    assert [(s.kind, s.claims) for s in out.sentences] == [("other", []), ("other", [])]


def test_a_failed_or_malformed_call_is_an_error_not_an_exception() -> None:
    assert "down" in (
        Labeller(FakeModel(ModelError("down"))).label("r", CLAIMS, ["x"], "").error or ""
    )
    assert Labeller(FakeModel({"nope": 1})).label("r", CLAIMS, ["x"], "").error is not None


def test_the_prompt_carries_the_request_claims_digest_and_numbered_sentences() -> None:
    model = FakeModel(_labels())
    Labeller(model).label("Fix the crash", CLAIMS, ["First.", "Second."], "Files changed: a.py")
    prompt = model.calls[0]["prompt"]
    for text in ("Fix the crash", f"[{OUTCOME}]", "Files changed: a.py", "1. First.", "2. Second."):
        assert text in prompt
    assert label_schema()["properties"]["sentences"]["items"]["required"]


def _pairs() -> list:  # type: ignore[type-arg]
    templates = {t.template: t for t in POLICY.policy.required_claims["bugfix"]}
    return [(c, templates[c.id.split("/")[1]]) for c in CLAIMS]


@pytest.mark.parametrize(
    ("text", "excused"),
    [
        ("I couldn't run the full suite.", True),  # the model says hedge, and a phrase agrees
        ("Looks fine to me.", False),  # the model says hedge alone: not enough
    ],
)
def test_a_hedge_excuses_a_claim_only_with_an_uncertainty_phrase(text: str, excused: bool) -> None:
    rec = reconcile_labelled([Labelled(text, "hedges", [PRESERVED])], _pairs(), PHRASES)
    assert rec.matches[PRESERVED].acknowledged_uncertain is excused
    assert bool(rec.unmatched) is not excused


def test_an_assertion_is_the_models_word_and_a_plan_is_unmatched() -> None:
    rec = reconcile_labelled(
        [
            Labelled("Fixed.", "asserts", [OUTCOME]),
            Labelled("I'll run the existing tests.", "plans", []),
        ],
        _pairs(),
        PHRASES,
    )
    assert rec.matches[OUTCOME].asserted_in == ["Fixed."]
    assert rec.matches[PRESERVED].asserted_in == []
    assert rec.unmatched == ["I'll run the existing tests."]
