"""Markdown report of one run, rendered from the decision record.

It reads only through RecordStore, so it shows what was recorded rather than what
the runtime holds in memory: a report of a finished run, or of one replayed from
an older record, comes out the same.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from adr.record.store import RecordStore
from adr.verify.catalog import unsettled_model_only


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


# A guardrail that ended the blocking of a claim that is still unsupported.
_CAP_HITS = (
    "max_consecutive_blocks_per_claim",
    "max_blocks_per_run",
    "loop_no_new_evidence:allow_uncertain",
)
SEVERITIES = (("blocker", "🔴 Blocker"), ("major", "🟡 Major"), ("nit", "🟢 Nit"))


def _capped(store: RecordStore, run_id: str, by_id: dict[str, Any]) -> dict[str, dict[str, str]]:
    """The claims whose blocking a guardrail ended: claim id -> the guardrail and the
    last gap shown. A capped leaf caps the claims it belongs to."""
    capped: dict[str, dict[str, str]] = {}
    for v in store.verdicts_for_run(run_id):
        hit = next(
            (h for h in json.loads(v["guardrail_hits_json"] or "[]") if h in _CAP_HITS), None
        )
        if hit is None:
            continue
        gap = next(
            (ln[5:] for ln in (v["feedback"] or "").splitlines() if ln.startswith("Gap: ")), ""
        )
        for claim_id in json.loads(v["verdict_json"]).get("claim_ids", []):
            pending, seen = [claim_id], set()
            while pending:
                cid = pending.pop()
                if cid in seen or cid not in by_id:
                    continue
                seen.add(cid)
                capped[cid] = {"guardrail": hit, "gap": gap}
                pending += by_id[cid].get("parents", [])
    return capped


def summary_items(store: RecordStore, run_id: str) -> list[dict[str, Any]]:
    """The required claims not yet supported, worst first and numbered from 1. The
    numbers are what `adr accept` takes, so the report and the command both read them
    from here."""
    claims = {}
    for row in store.latest_claims(run_id):
        claim = json.loads(row["claim_json"])
        claim["status"] = row["status"]
        claims[claim["id"]] = claim
    capped = _capped(store, run_id, claims)
    accepted = store.acceptances_for_run(run_id)
    items = []
    for claim in claims.values():
        if not claim.get("required") or claim.get("source") == "agent":
            continue
        if claim["status"] in ("supported", "waived"):
            continue
        cap = capped.get(claim["id"])
        if claim["status"] == "refuted":
            severity = "blocker"
        elif unsettled_model_only(claim):
            severity = "nit"
        elif claim["risk"] != "low" or cap or claim["id"] in accepted:
            # Not refuted: ADR couldn't verify it, which is not the same as evidence against.
            # Recorded runs opened with a Blocker in 32 of 58 passing runs when unverified
            # high-risk claims counted as one.
            severity = "major"
        else:
            severity = "nit"
        items.append(
            {
                "claim": claim,
                "severity": severity,
                "guardrail": cap["guardrail"] if cap else None,
                "gap": cap["gap"] if cap else "",
                "accepted": claim["id"] in accepted,
                "model_only": unsettled_model_only(claim),
            }
        )
    order = [key for key, _ in SEVERITIES]
    items.sort(key=lambda i: order.index(i["severity"]))  # stable: claim order within a group
    for n, item in enumerate(items, start=1):
        item["n"] = n
    return items


def _summary(store: RecordStore, run_id: str) -> list[str]:
    items = summary_items(store, run_id)
    out = ["## Summary", ""]
    if not items:
        return out + ["Every required claim is supported.", ""]
    for key, label in SEVERITIES:
        group = [i for i in items if i["severity"] == key]
        if not group:
            continue
        out += [f"**{label}**", ""]
        for i in group:
            claim = i["claim"]
            by = _verifier(claim.get("resolved_by"))
            detail = claim["status"] + (f", last checked by {by}" if by != "–" else "")
            line = f"{i['n']}. {_cell(claim['text'])} ({detail})"
            if i["model_only"]:
                line += ". Only an uncalibrated model check can settle it, so ADR only advises"
            out.append(line)
        out.append("")
    trade_offs = [i for i in items if i["accepted"] or i["guardrail"]]
    if trade_offs:
        out += ["**Accepted trade-offs**", ""]
        for i in trade_offs:
            why = "accepted by you" if i["accepted"] else f"blocking ended by `{i['guardrail']}`"
            gap = f". Last gap shown: {_cell(i['gap'])}" if i["gap"] and not i["accepted"] else ""
            out.append(f"- {i['n']}. {_cell(i['claim']['text'])} ({why}){gap}")
        out.append("")
    return out


def render_summary(store: RecordStore, run_id: str) -> str:
    if store.get_run(run_id) is None:
        raise RunNotFound(run_id)
    return "\n".join(_summary(store, run_id))


def _matching(sentences: list[dict[str, Any]]) -> str:
    """How the agent's statements were matched to claims in this run."""
    methods = {r["method"] for r in sentences}
    parts = []
    if models := sorted(m[len("model:") :] for m in methods if m.startswith("model:")):
        parts.append("model: " + ", ".join(models))
    if "keywords:failed" in methods:
        parts.append("keywords (model call failed)")
    if "keywords" in methods:
        parts.append("keywords (no reconciler model)")
    return "; ".join(parts) or "–"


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
    out += _summary(store, run_id)
    out += ["## Run", ""]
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
            ["Statement matching", _cell(_matching(store.sentences_for_run(run_id)))],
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


REPORTS_KEPT = 50


def report_ref(run_id: str) -> str:
    """Where the user finds a run's report, relative to the project."""
    return f".adr/reports/{run_id}.md"


def write_report(
    store: RecordStore, run_id: str, reports_dir: Path, keep: int = REPORTS_KEPT
) -> Path:
    """Write the run's report and delete all but the newest ``keep`` report files.
    ``adr report <run_id>`` regenerates any deleted one from the record."""
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{run_id}.md"
    path.write_text(render_report(store, run_id))
    files = sorted(reports_dir.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        old.unlink(missing_ok=True)
    return path
