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


# --- the same labels from a decision model's yes/no answers -------------------------

from adr.claims.label import DecisionLabeller  # noqa: E402
from adr.verify.decision_models.base import Decision, choice_from  # noqa: E402


def _answer(sentence: str, question: str) -> float:
    """What a sensible yes/no model says to the question asked of the sentence."""
    if "already done or true" in question:
        return 0.95 if "uploads now complete" in sentence.lower() else 0.05
    if "unverified" in question:
        return 0.9 if "couldn't confirm" in sentence else 0.05
    if "only say what the agent will do next" in question:
        return 0.95 if sentence.startswith("I'll") else 0.05
    if "question to the user" in question:
        return 0.05
    if "did or did not change" in question:
        return 0.9 if "changed" in sentence else 0.05
    return 0.5


def _decision(p: float) -> Decision:
    return Decision(choice_from(p, 0.1), p, 3, 0.001, "fake")


class OneAtATime:
    name = "fake:decisions"
    prompt_version = "test"

    def __init__(self) -> None:
        self.calls = 0

    def decide(self, packet, timeout_s):  # type: ignore[no-untyped-def]
        self.calls += 1
        return _decision(_answer(packet.items[0].text, packet.question))


class Batched(OneAtATime):
    def __init__(self) -> None:
        super().__init__()
        self.batches: list[tuple[str, list[str]]] = []

    def decide_many(self, packet, questions, timeout_s):  # type: ignore[no-untyped-def]
        self.batches.append((packet.items[0].text, list(questions)))
        return {n: _decision(_answer(packet.items[0].text, q)) for n, q in questions.items()}


ALL_IDS = [c.id for c in CLAIMS]
SENTENCES = [
    "Fixed it, uploads now complete.",
    "I'll run the existing tests next.",
    "I couldn't confirm the full suite.",
    "I changed one line.",
]


def _expected(out) -> list:  # type: ignore[no-untyped-def]
    return [(s.kind, s.claims, s.about_changes) for s in out.sentences]


def test_a_decision_model_labels_sentences_one_question_at_a_time() -> None:
    model = OneAtATime()
    out = DecisionLabeller(model).label("Fix it", CLAIMS, SENTENCES, "Files changed: a.py")
    assert out.error is None and out.model == "fake:decisions"
    assert _expected(out) == [
        ("asserts", ALL_IDS, False),  # the fake says yes to every claim
        ("plans", [], False),
        ("hedges", ALL_IDS, False),
        ("other", [], True),
    ]
    assert model.calls == len(SENTENCES) * (3 + 2 * len(CLAIMS))  # one call per question
    assert out.cost_usd == pytest.approx(0.001 * model.calls)


def test_a_backend_that_batches_gets_one_request_per_sentence() -> None:
    model = Batched()
    out = DecisionLabeller(model).label("Fix it", CLAIMS, SENTENCES, "")
    assert sorted(s for s, _ in model.batches) == sorted(SENTENCES)
    assert model.calls == 0  # decide() is never used
    assert all(len(names) == 3 + 2 * len(CLAIMS) for _, names in model.batches)
    assert [s.kind for s in out.sentences] == ["asserts", "plans", "hedges", "other"]


def test_an_abstention_counts_as_no() -> None:
    class Unsure(OneAtATime):
        def decide(self, packet, timeout_s):  # type: ignore[no-untyped-def]
            return _decision(0.5)

    out = DecisionLabeller(Unsure()).label("Fix it", CLAIMS, SENTENCES[:1], "")
    assert _expected(out) == [("other", [], False)]


def test_a_failed_decision_call_is_an_error_not_an_exception() -> None:
    class Down(OneAtATime):
        def decide(self, packet, timeout_s):  # type: ignore[no-untyped-def]
            raise ModelError("jev down")

    assert "jev down" in (DecisionLabeller(Down()).label("r", CLAIMS, ["x"], "").error or "")


def test_the_packet_carries_the_sentence_request_and_digest() -> None:
    seen = []

    class Spy(OneAtATime):
        def decide(self, packet, timeout_s):  # type: ignore[no-untyped-def]
            seen.append(packet)
            return _decision(0.5)

    DecisionLabeller(Spy()).label("Fix the crash", CLAIMS[:1], ["Done."], "Files changed: a.py")
    kinds = {i.kind: i.text for i in seen[0].items}
    assert kinds == {
        "agent_message": "Done.",
        "request": "Fix the crash",
        "digest": "Files changed: a.py",
    }


def test_template_keywords_reach_the_question_as_hints_not_match_rules() -> None:
    seen: list[str] = []

    class Spy(OneAtATime):
        def decide(self, packet, timeout_s):  # type: ignore[no-untyped-def]
            seen.append(packet.question)
            return _decision(0.5)

    hints = {PRESERVED: ["full suite", "all tests"]}
    DecisionLabeller(Spy()).label("Fix it", CLAIMS, ["Done."], "", hints)
    asked = [q for q in seen if f'"{CLAIMS[1].text}"' in q]
    assert asked and all("(statements about full suite, all tests are about" in q for q in asked)
    other = [q for q in seen if f'"{CLAIMS[0].text}"' in q]
    assert other and not any("statements about" in q for q in other)
    assert all("subject of the sentence" in q for q in asked + other)
    # The structured labeller lists them beside the claim.
    model = FakeModel(_labels())
    Labeller(model).label("Fix it", CLAIMS, ["Done."], "", hints)
    assert (
        f"[{PRESERVED}] {CLAIMS[1].text} (about: full suite, all tests)" in model.calls[0]["prompt"]
    )
