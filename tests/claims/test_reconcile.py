from __future__ import annotations

from adr.claims.decompose import required_claims
from adr.claims.reconcile import reconcile, split_sentences
from adr.policy.store import load_policy

POLICY = load_policy()
PHRASES = POLICY.policy.reconcile.uncertainty_phrases


def _bugfix() -> list:  # type: ignore[type-arg]
    templates = {t.template: t for t in POLICY.policy.required_claims["bugfix"]}
    return [(c, templates[c.id.split("/")[1]]) for c in required_claims(POLICY, "bugfix", "r")]


def test_split_sentences() -> None:
    assert split_sentences("Fixed it. Tests pass!\nDone; shipped, but untested") == [
        "Fixed it.",
        "Tests pass!",
        "Done;",
        "shipped",
        "untested",
    ]


def test_assertions_map_to_required_claims() -> None:
    rec = reconcile(
        "Fixed. Uploads now complete successfully. The full suite passes. I also renamed a var.",
        _bugfix(),
        PHRASES,
    )
    outcome, preserved = (
        rec.matches["r/original_failure_reproduced_then_passes"],
        rec.matches["r/existing_tests_still_pass"],
    )
    assert outcome.asserted_in == ["Fixed.", "Uploads now complete successfully."]
    assert preserved.asserted_in == ["The full suite passes."]
    assert rec.unmatched == ["I also renamed a var."]


def test_hedged_sentence_is_an_acknowledgement_not_an_assertion() -> None:
    rec = reconcile("Fixed the crash, but I couldn't run the full suite.", _bugfix(), PHRASES)
    preserved = rec.matches["r/existing_tests_still_pass"]
    assert preserved.acknowledged_uncertain and not preserved.asserted_in
    # The "but" split keeps the hedge from leaking onto the outcome claim.
    outcome = rec.matches["r/original_failure_reproduced_then_passes"]
    assert outcome.asserted_in == ["Fixed the crash"] and not outcome.acknowledged_uncertain


def test_empty_message() -> None:
    rec = reconcile(None, _bugfix(), PHRASES)
    assert rec.sentences == [] and all(not m.asserted_in for m in rec.matches.values())
