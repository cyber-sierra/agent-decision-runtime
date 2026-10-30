"""Keep or reject (build plan 5.5): a person's decision on a tried candidate.

``keep`` writes the candidate over the current policy file (by default the
checkout's ``adr/policy/default.yaml``), so adoption is an ordinary diff to
review and commit, and rollback is reverting it. It also records the version in
the decision record's ``policy_versions`` table with its parent and evidence: the
pattern it targeted, the model's rationale, the trial's paired deltas and run
IDs. The next cycle's parent is that file, so the loop moves on by itself.

``reject`` adds the candidate's fingerprint to ``rejected.txt``, so the proposer
never offers that change again. Both append to ``decisions.jsonl``.

Keep refuses a candidate without an "adopt" trial report, or one tried against a
policy other than the current one, unless forced; a forced keep is logged as such.
"""

from __future__ import annotations

import difflib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from adr.policy.learner import propose
from adr.policy.store import LoadedPolicy, load_policy
from adr.record.store import RecordStore


class KeepError(Exception):
    pass


def _label(policy: LoadedPolicy) -> str:
    return f"{policy.policy.version}@{policy.hash[:12]}"


def trial_report(learn_dir: Path, candidate: LoadedPolicy) -> dict[str, Any] | None:
    path = learn_dir / "trials" / candidate.hash[:16] / "report.json"
    return json.loads(path.read_text()) if path.exists() else None


def evidence(candidate_path: Path, learn_dir: Path) -> dict[str, Any]:
    """What a decision rests on: the proposal's provenance and the trial report."""
    meta = candidate_path.with_suffix(".json")
    return {
        "proposal": json.loads(meta.read_text()) if meta.exists() else None,
        "trial": trial_report(learn_dir, load_policy(candidate_path)),
    }


def _log(learn_dir: Path, entry: dict[str, Any]) -> None:
    learn_dir.mkdir(parents=True, exist_ok=True)
    with (learn_dir / "decisions.jsonl").open("a") as f:
        f.write(json.dumps({**entry, "at": datetime.now(UTC).isoformat()}) + "\n")


def decisions(learn_dir: Path) -> list[dict[str, Any]]:
    path = learn_dir / "decisions.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def keep(
    candidate_path: Path, target: Path, learn_dir: Path, store: RecordStore, force: bool = False
) -> str:
    """Adopt the candidate as the policy at ``target``; returns its version@hash."""
    candidate, current = load_policy(candidate_path), load_policy(target)
    fp = propose.fingerprint(candidate.policy)
    if fp in propose.rejected(learn_dir):
        raise KeepError("this change was rejected before")
    if candidate.hash == current.hash:
        raise KeepError("the candidate is already the current policy")
    found = evidence(candidate_path, learn_dir)
    report = found["trial"]
    if not force:
        if report is None:
            raise KeepError("no trial report: run `adr learn try` first, or pass --force")
        if report["decision"] != "adopt":
            raise KeepError(f"its trial rejected it: {'; '.join(report['reasons'])}")
        if report["parent"] != _label(current):
            raise KeepError(
                f"it was tried against {report['parent']}, but the current policy is"
                f" {_label(current)}: try it again"
            )
    old, new = target.read_text(), candidate_path.read_text()
    diff = "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True), str(target), str(target)
        )
    )
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(new)
    os.replace(tmp, target)  # a reader never sees half a policy
    store.record_policy_version(
        candidate.hash,
        candidate.policy.version,
        current.hash,
        diff,
        json.dumps({**found, "forced": force}),
    )
    _log(
        learn_dir,
        {
            "action": "keep",
            "candidate": _label(candidate),
            "parent": _label(current),
            "fingerprint": fp,
            "forced": force,
        },
    )
    return _label(candidate)


def reject(candidate_path: Path, learn_dir: Path, reason: str) -> str:
    candidate = load_policy(candidate_path)
    fp = propose.fingerprint(candidate.policy)
    propose.reject(learn_dir, fp)
    report = trial_report(learn_dir, candidate)
    _log(
        learn_dir,
        {
            "action": "reject",
            "candidate": _label(candidate),
            "fingerprint": fp,
            "reason": reason,
            "trial": None if report is None else report["decision"],
        },
    )
    return _label(candidate)


def status(learn_dir: Path, target: Path) -> str:
    """The current policy, then every proposal with its trial and decision."""
    current = load_policy(target)
    decided = {d["fingerprint"]: d["action"] for d in decisions(learn_dir)}
    lines = [
        f"Current policy: {_label(current)} ({target})",
        "",
        "| Proposal | Version | Pattern | Trial | Decision |",
        "|---|---|---|---|---|",
    ]
    proposals = sorted((learn_dir / "proposals").glob("*.yaml"))
    for path in proposals:
        try:
            candidate = load_policy(path)
        except (OSError, ValueError) as exc:
            lines.append(f"| {path.name} | – | unreadable: {exc} | – | – |")
            continue
        meta = evidence(path, learn_dir)
        pattern = (meta["proposal"] or {}).get("pattern") or {}
        report = meta["trial"]
        fp = propose.fingerprint(candidate.policy)
        lines.append(
            f"| {path.stem} | {candidate.policy.version} |"
            f" {pattern.get('kind', '?')} `{pattern.get('key', '?')}` |"
            f" {report['decision'] if report else 'untried'} | {decided.get(fp, 'pending')} |"
        )
    if not proposals:
        lines.append("| – | – | no proposals yet | – | – |")
    return "\n".join(lines)
