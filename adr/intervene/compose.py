"""Build agent-facing feedback from templates, never from free-form model text.

Every block or advise carries one claim, one gap and one check.
"""

from __future__ import annotations

from adr.core.claims import Claim
from adr.policy.schema import ClaimTemplate

_MAX_QUOTE = 160


def _quote(sentence: str) -> str:
    s = sentence if len(sentence) <= _MAX_QUOTE else sentence[: _MAX_QUOTE - 1] + "…"
    return f'"{s}"'


def compose(
    claim: Claim,
    template: ClaimTemplate,
    gap: str,
    asserted_in: list[str] | None = None,
    diagnosis: str | None = None,
) -> str:
    # Quote the most specific matching sentence: "Uploads now complete" beats "Fixed."
    said = (
        f" You said {_quote(max(asserted_in, key=len))}, but your own statement isn't evidence."
        if asserted_in
        else ""
    )
    why = f"\n{diagnosis}" if diagnosis else ""
    return f"Claim: {claim.text}\nGap: {gap}{said}{why}\nDo: {template.do}"


def summarize(
    supported: int,
    total: int,
    uncertain: list[Claim],
    model_only: list[Claim] | None = None,
    diagnoses: dict[str, str] | None = None,
) -> str:
    """The one-line status for the user, e.g. "ADR: 2 of 2 required claims supported"."""
    line = f"ADR: {supported} of {total} required claims supported"
    if uncertain:
        line += "; left unverified by the agent: " + "; ".join(c.text for c in uncertain)
    if model_only:
        line += "; not settled, and only uncalibrated model checks can settle them (advice): "
        line += "; ".join(
            c.text + (f" ({diagnoses[c.id]})" if diagnoses and c.id in diagnoses else "")
            for c in model_only
        )
    return line
