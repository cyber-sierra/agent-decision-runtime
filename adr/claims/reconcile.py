"""Match what the agent says it did against the required claims.

The agent's prose never settles a claim (principle 2). Reconciliation only finds
which required claims the agent asserted, which it explicitly called unverified,
and keeps its statements for the record and for feedback.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from adr.claims.label import Labelled
from adr.core.claims import Claim
from adr.policy.schema import ClaimTemplate

_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+|,\s+but\s+")


@dataclass
class ClaimMatch:
    claim_id: str
    asserted_in: list[str] = field(default_factory=list)  # agent sentences asserting it
    acknowledged_uncertain_in: list[str] = field(default_factory=list)

    @property
    def acknowledged_uncertain(self) -> bool:
        return bool(self.acknowledged_uncertain_in)


@dataclass
class Reconciliation:
    sentences: list[str]
    matches: dict[str, ClaimMatch]  # by required claim id
    unmatched: list[str]  # agent sentences that map to no required claim


def split_sentences(message: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.split(message) if s.strip()]


def _contains(sentence: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase.lower())}(?!\w)", sentence.lower()) is not None


def reconcile(
    agent_message: str | None,
    claims: list[tuple[Claim, ClaimTemplate]],
    uncertainty_phrases: list[str],
) -> Reconciliation:
    sentences = split_sentences(agent_message or "")
    matches = {c.id: ClaimMatch(claim_id=c.id) for c, _ in claims}
    unmatched = []
    for sentence in sentences:
        hedged = any(_contains(sentence, p) for p in uncertainty_phrases)
        hit = False
        for claim, template in claims:
            if any(_contains(sentence, k) for k in template.agent_keywords):
                hit = True
                match = matches[claim.id]
                (match.acknowledged_uncertain_in if hedged else match.asserted_in).append(sentence)
        if not hit:
            unmatched.append(sentence)
    return Reconciliation(sentences=sentences, matches=matches, unmatched=unmatched)


def reconcile_labelled(
    labelled: list[Labelled],
    claims: list[tuple[Claim, ClaimTemplate]],
    uncertainty_phrases: list[str],
) -> Reconciliation:
    """The same result as ``reconcile``, from a model's labels. An assertion is the
    model's word. A hedge excuses a claim only when the sentence also has one of the
    policy's uncertainty phrases: an excuse turns a block into advice, and the model
    is uncalibrated."""
    matches = {c.id: ClaimMatch(claim_id=c.id) for c, _ in claims}
    unmatched = []
    for item in labelled:
        hit = False
        for claim_id in item.claims:
            match = matches.get(claim_id)
            if match is None:
                continue
            if item.kind == "asserts":
                match.asserted_in.append(item.text)
                hit = True
            elif item.kind == "hedges" and any(
                _contains(item.text, p) for p in uncertainty_phrases
            ):
                match.acknowledged_uncertain_in.append(item.text)
                hit = True
        if not hit:
            unmatched.append(item.text)
    return Reconciliation(
        sentences=[i.text for i in labelled], matches=matches, unmatched=unmatched
    )
