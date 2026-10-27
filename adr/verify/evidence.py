"""Evidence packets: what a model sees when it checks one claim.

A packet holds the claim, its kind and the question, then selected artifacts as
quoted, typed fields, each with its hash. Selectors name what to include; the
policy picks them per check, e.g. "the test the ledger saw fail, its source, and
the diff". Each item and the whole packet have a size cap, and truncation is
marked, never silent. Everything is redacted before it leaves the machine.

Evidence is data: the packet goes in the user turn as JSON, never in the system
prompt, and models answer only through structured output.
"""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from adr.record.redact import default_redactor
from adr.verify.deterministic.ledger import Ledger, LedgerEntry
from adr.verify.deterministic.runner import NotAllowed, run_read_only

ITEM_CAP = 6_000  # characters per item
PACKET_CAP = 24_000  # characters across all items

SELECTORS = (
    "request",
    "agent_message",
    "reproducing_test_source",
    "reproducing_test_output",
    "last_test_output",
    "diff",
)  # plus "file:<path>"


@dataclass
class EvidenceItem:
    kind: str  # the selector that produced it
    label: str  # what it is, e.g. the test name or file path
    text: str
    hash: str  # sha256 of the text as sent
    truncated: bool = False


@dataclass
class Packet:
    claim: str
    claim_kind: str
    question: str
    items: list[EvidenceItem] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # selectors that found nothing

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> Packet:
        data = json.loads(text)
        data["items"] = [EvidenceItem(**i) for i in data.get("items", [])]
        return cls(**data)

    @property
    def hash(self) -> str:
        return hashlib.sha256(self.to_json().encode()).hexdigest()

    def hashes(self) -> set[str]:
        return {item.hash for item in self.items}


@dataclass
class EvidenceSource:
    """Where a packet's evidence comes from in one run."""

    ledger: Ledger
    workdir: Path | None = None
    request: str | None = None
    agent_message: str | None = None
    read_artifact: Callable[[str], str] | None = None


def evidence_item(kind: str, label: str, text: str, cap: int) -> EvidenceItem:
    label, text = default_redactor(label), default_redactor(text)
    truncated = len(text) > cap
    if truncated:
        text = text[:cap] + f"\n[truncated: {len(text) - cap} more characters]"
    return EvidenceItem(kind, label, text, hashlib.sha256(text.encode()).hexdigest(), truncated)


def _first_failure(ledger: Ledger) -> tuple[str, LedgerEntry] | None:
    for entry in ledger.test_runs():
        if entry.test_run and entry.test_run.failing():
            return entry.test_run.failing()[0], entry
    return None


def _artifact(source: EvidenceSource, entry: LedgerEntry) -> str | None:
    if source.read_artifact is None or not entry.artifact_hash:
        return None
    try:
        return source.read_artifact(entry.artifact_hash)
    except (OSError, KeyError, ValueError):
        return None


def _inside(source: EvidenceSource, path: str) -> Path | None:
    if source.workdir is None:
        return None
    root = source.workdir.resolve()
    target = (root / path).resolve()
    return target if target.is_relative_to(root) and target.is_file() else None


def source_of_test(source: EvidenceSource, test: str) -> tuple[str, str] | None:
    """The source of a test named like ``tests/x.py::test_a`` (or with a class),
    read from the workdir: the function itself when the file parses, else the file."""
    path, _, name = test.partition("::")
    target = _inside(source, path)
    if target is None:
        return None
    text = target.read_text(errors="replace")
    wanted = name.split("::")[-1].split("[")[0]
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return path, text
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == wanted:
            return test, ast.get_source_segment(text, node) or text
    return path, text


def _diff(source: EvidenceSource) -> str | None:
    if source.workdir is None or not source.workdir.is_dir():
        return None
    try:
        res = run_read_only(["git", "diff"], source.workdir.resolve())
    except (NotAllowed, OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.exit_code == 0 and res.stdout.strip() else None


def _select(source: EvidenceSource, selector: str) -> tuple[str, str] | None:
    """(label, text) for one selector, or None when the run has nothing for it."""
    if selector == "request":
        return ("the task request", source.request) if source.request else None
    if selector == "agent_message":
        return ("the agent's final message", source.agent_message) if source.agent_message else None
    if selector == "reproducing_test_source":
        failure = _first_failure(source.ledger)
        return source_of_test(source, failure[0]) if failure else None
    if selector == "reproducing_test_output":
        failure = _first_failure(source.ledger)
        text = _artifact(source, failure[1]) if failure else None
        return (f"output of the run where {failure[0]} failed", text) if failure and text else None
    if selector == "last_test_output":
        runs = source.ledger.test_runs()
        text = _artifact(source, runs[-1]) if runs else None
        return ("output of the last test run", text) if text else None
    if selector == "diff":
        diff = _diff(source)
        return ("git diff of the working tree", diff) if diff else None
    if selector.startswith("file:"):
        path = selector[len("file:") :]
        target = _inside(source, path)
        return (path, target.read_text(errors="replace")) if target else None
    raise ValueError(f"unknown evidence selector {selector!r}")


def validate_selector(selector: str) -> None:
    if selector not in SELECTORS and not (selector.startswith("file:") and len(selector) > 5):
        raise ValueError(f"unknown evidence selector {selector!r}")


def build_packet(
    claim: str, claim_kind: str, question: str, selectors: list[str], source: EvidenceSource
) -> Packet:
    # Claim text can copy the request, so it is redacted like the evidence.
    packet = Packet(
        claim=default_redactor(claim), claim_kind=claim_kind, question=default_redactor(question)
    )
    budget = PACKET_CAP
    for selector in selectors:
        found = _select(source, selector)
        if found is None:
            packet.missing.append(selector)
            continue
        if budget <= 0:
            packet.missing.append(f"{selector} (packet size cap reached)")
            continue
        item = evidence_item(selector, found[0], found[1], min(ITEM_CAP, budget))
        packet.items.append(item)
        budget -= len(item.text)
    return packet
