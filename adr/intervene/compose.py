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
    report: str | None = None,
    reasons: list[tuple[str, str]] | None = None,
) -> str:
    """The status line for the user, e.g. "ADR: 2 of 4 required claims supported.
    Details: .adr/reports/<run>.md". Which claims are unsupported is in the report;
    ``reasons`` are evidence-backed diagnoses (claim text, why), which exist nowhere
    else."""
    line = f"ADR: {supported} of {total} required claims supported"
    if report and supported < total:
        line += f". Details: {report}"
    for text, why in reasons or []:
        line += f". {text}: {why}"
    return line


def ask_the_user(feedback: str, claim: Claim, n: int | None) -> str:
    """Tell the agent to put one question to the user, with fixed options, the first
    the default. ADR can't see the answer; option 1 is recorded when the user runs
    `/runtime-verdict:accept`."""
    accept = (
        f"/runtime-verdict:accept {n}"
        if n
        else "/runtime-verdict:accept <n>, n being the claim's number in the report's Summary"
    )
    return (
        f"{feedback}\n"
        "Ask the user exactly one question and wait for the answer: "
        f'"{claim.text} is not supported. How should this go?"'
        " Offer these options, in this order:\n"
        f"1. Proceed: accept it as a trade-off. If they choose this, tell them to run {accept}.\n"
        "2. I will fix it first.\n"
        "3. Pause."
    )
