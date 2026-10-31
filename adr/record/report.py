"""Markdown report of one run, rendered from the decision record.

It reads only through RecordStore, so it shows what was recorded rather than what
the runtime holds in memory: a report of a finished run, or of one replayed from
an older record, comes out the same.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from adr.record.store import RecordStore


class RunNotFound(LookupError):
    pass


def _cell(value: Any) -> str:
    """One Markdown table cell: never empty, no line breaks, pipes escaped."""
    if value is None or value == "":
        return "–"
    text = " ".join(str(value).split())
    return text.replace("|", "\\|")


def _code(value: Any) -> str:
    return "–" if value is None or value == "" else f"`{value}`"


def _usd(value: float | None) -> str:
    return "–" if value is None else f"${value:.4f}"


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(row) + " |" for row in rows]
    return out


def _verifier(resolved_by: dict[str, Any] | None) -> str:
    if not resolved_by:
        return "–"
    text = str(resolved_by.get("method"))
    if resolved_by.get("model"):
        text += f": {resolved_by['model']}"
    if resolved_by.get("version"):
        text += f" ({resolved_by['version']})"
    return _cell(text)


def _quote(text: str) -> list[str]:
    return ["> " + line if line else ">" for line in text.splitlines()]


def _event_label(event: dict[str, Any]) -> str:
    action = json.loads(event["payload_json"]).get("action") or {}
    tool = action.get("tool")
    return f"{event['checkpoint']} {tool}" if tool else str(event["checkpoint"])


def render_report(store: RecordStore, run_id: str) -> str:
    run = store.get_run(run_id)
    if run is None:
        raise RunNotFound(run_id)
    events = store.events_for_run(run_id)
    checkpoint_of = {e["event_id"]: _event_label(e) for e in events}
    claims = [(row, json.loads(row["claim_json"])) for row in store.latest_claims(run_id)]
    evidence = store.evidence_for_run(run_id)
    checks = store.checks_for_run(run_id)
    verdicts = store.verdicts_for_run(run_id)
    unchecked = store.unchecked_for_run(run_id)

    def where(event_id: str | None) -> str:
        if event_id is None:
            return "–"
        return f"{checkpoint_of.get(event_id, '?')} `{event_id[:8]}`"

    # Check costs are the spend the cap is held against; runs.cost_usd is only set
    # when a run is finished, so take whichever is larger.
    spent = max(sum(c["cost_usd"] or 0.0 for c in checks), run.get("cost_usd") or 0.0)
    cap = run.get("cost_cap_usd")
    would = Counter(v["downgraded_from"] for v in verdicts if v["downgraded_from"])
    decisions = Counter(v["decision"] for v in verdicts)

    out = [f"# ADR run `{run_id}`", ""]
    out += _table(
        ["Run", ""],
        [
            ["Harness", f"{_cell(run['harness'])} (adapter {_cell(run['adapter_version'])})"],
            ["Effective capability", _cell(run["capability"])],
            ["Policy version", _code(run["policy_version"])],
            ["Started", _cell(run["started_at"])],
            ["Outcome", _cell(run["outcome"] or "in progress")],
            [
                "Cost",
                f"{_usd(spent)} of {_usd(cap)} cap"
                if cap is not None
                else f"{_usd(spent)} (no cap)",
            ],
            ["Events", f"{len(events)} ({len(unchecked)} unchecked)"],
            ["Decisions", _cell(", ".join(f"{k} {n}" for k, n in sorted(decisions.items())))],
            [
                "Downgraded",
                _cell(", ".join(f"{k} {n}" for k, n in sorted(would.items())) or "none"),
            ],
        ],
    )

    required = [(r, c) for r, c in claims if c.get("required")]
    agent = [(r, c) for r, c in claims if c.get("source") == "agent"]
    other = [(r, c) for r, c in claims if not c.get("required") and c.get("source") != "agent"]

    def claim_rows(items: list[tuple[dict[str, Any], dict[str, Any]]]) -> list[list[str]]:
        return [
            [
                _cell(c["text"]),
                _cell(c.get("kind")),
                _cell(c.get("risk")),
                f"**{row['status']}**",
                _verifier(c.get("resolved_by")),
                _cell(
                    ", ".join(f"{e['stance']} `{e['artifact_hash'][:12]}`" for e in c["evidence"])
                    if c.get("evidence")
                    else None
                ),
            ]
            for row, c in items
        ]

    claim_headers = ["Claim", "Kind", "Risk", "Status", "Settled by", "Evidence"]
    out += ["", f"## Required claims ({len(required)})", ""]
    out += _table(claim_headers, claim_rows(required)) if required else ["None."]
    if other:
        out += ["", f"## Optional claims ({len(other)})", ""]
        out += _table(claim_headers, claim_rows(other))

    # Agent claims are what the agent said, kept beside the required claim each
    # was matched to; they never settle anything themselves.
    text_of = {c["id"]: c["text"] for _, c in claims}
    out += ["", f"## Agent claims ({len(agent)})", ""]
    if agent:
        out += _table(
            ["Agent said", "About", "Status"],
            [
                [
                    _cell(c["text"]),
                    _cell(text_of.get(c["id"].split("/agent/")[0])),
                    _cell(row["status"]),
                ]
                for row, c in agent
            ],
        )
    else:
        out += ["None."]

    # R8: what the agent said between hooks. Shown only when the harness gave a
    # transcript; the claims a turn asserted carry their status at that moment.
    turns = store.turns_for_run(run_id)
    if turns:
        early = [
            (t, a)
            for t in turns
            for a in json.loads(t["asserted_json"])
            if not a["hedged"] and a["status"] not in ("supported", "waived")
        ]
        out += ["", f"## Turns ({len(turns)})", ""]
        out += [f"Claims asserted before they were shown: {len(early)}.", ""]
        if early:
            out += _table(
                ["Turn", "Agent said", "About", "Status then"],
                [
                    [str(t["seq"]), _cell(t["text"]), _cell(text_of.get(a["claim"])), a["status"]]
                    for t, a in early
                ],
            )

    out += ["", f"## Evidence ({len(evidence)})", ""]
    out += (
        _table(
            ["Artifact", "Kind", "From"],
            [
                [_code(e["artifact_hash"]), _cell(e["kind"]), where(e["source_event_id"])]
                for e in evidence
            ],
        )
        if evidence
        else ["None."]
    )

    def claim_label(claim_id: str) -> str:
        # The risk gate checks the run's required claims together, as claim "*".
        if claim_id == "*":
            return "all required"
        return _cell(text_of[claim_id]) if claim_id in text_of else _code(claim_id)

    out += ["", f"## Checks ({len(checks)})", ""]
    if checks:
        out += _table(
            ["#", "Claim", "Tier", "Method", "Model", "Latency", "Cost", "Result"],
            [
                [
                    str(i),
                    claim_label(c["claim_id"]),
                    _cell(c["tier"]),
                    _cell(c["method"]),
                    _cell(" ".join(x for x in (c["model"], c["model_version"]) if x)),
                    "–" if c["latency_ms"] is None else f"{c['latency_ms']} ms",
                    _usd(c["cost_usd"]),
                    _cell(c["result"]),
                ]
                for i, c in enumerate(checks, start=1)
            ],
        )
    else:
        out += ["None."]

    out += ["", f"## Verdicts ({len(verdicts)})", ""]
    if verdicts:
        out += _table(
            ["#", "Event", "Decision", "Downgraded from", "Guardrail hits"],
            [
                [
                    str(i),
                    where(v["event_id"]),
                    f"**{v['decision']}**",
                    _cell(v["downgraded_from"]),
                    _cell(", ".join(json.loads(v["guardrail_hits_json"] or "[]"))),
                ]
                for i, v in enumerate(verdicts, start=1)
            ],
        )
        with_feedback = [(i, v) for i, v in enumerate(verdicts, start=1) if v["feedback"]]
        if with_feedback:
            out += ["", "### Feedback"]
            for i, v in with_feedback:
                out += ["", f"**#{i}** ({v['downgraded_from'] or v['decision']})", ""]
                out += _quote(v["feedback"])
    else:
        out += ["None."]

    out += ["", f"## Unchecked events ({len(unchecked)})", ""]
    out += (
        _table(
            ["Event", "Reason", "Recorded"],
            [
                [where(u["event_id"]), _cell(u["reason"]), _cell(u["recorded_at"])]
                for u in unchecked
            ],
        )
        if unchecked
        else ["None: every event was checked."]
    )
    return "\n".join(out) + "\n"
